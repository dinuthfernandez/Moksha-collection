import asyncio
import logging
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import quote, urlencode

from ..config import get_settings
from ..database import get_supabase
from .cache import invalidate_catalog
from .creator_vendor_products import prepare_creator_vendor_product, write_creator_website_product_id
from .vendor_creator_stock import CreatorStockError, _base_url, _request, _request_with_cursor
from .vendor_management_schema import vendor_management_ready

logger = logging.getLogger(__name__)

FIELDS = (
    "Vendor_ID", "Vendor_Name", "Product_Request_ID", "Product_Name", "Description",
    "Category", "Material", "Colour", "Size", "SKU", "Cost_Price", "Selling_Price",
    "Stock_Quantity", "Product_Image", "Stock_Status", "Website_Product_ID", "Stock_Sync_Key",
)
HOURLY_RECONCILIATION_SECONDS = 3600
MISSING_PRODUCT_RECHECK_SECONDS = 60


def fetch_creator_record(record_id: str) -> dict:
    if not record_id.isascii() or not record_id.isdigit() or len(record_id) > 30:
        raise CreatorStockError("Invalid Creator record ID")
    query = urlencode({"field_config": "custom", "fields": ",".join(FIELDS)})
    result = _request(f"{_base_url()}/report/Vendor_stock_Report/{quote(record_id, safe='')}?{query}")
    record = result.get("data")
    if not isinstance(record, dict) or str(record.get("ID")) != record_id:
        raise CreatorStockError("Creator returned an invalid stock record")
    missing = [field for field in FIELDS if field not in record]
    if missing:
        raise CreatorStockError("Creator report did not return fields: " + ", ".join(missing))
    return record


def process_creator_vendor_event() -> bool:
    db = get_supabase()
    rows = db.rpc("claim_creator_vendor_snapshot").execute().data or []
    if not rows:
        return False
    job = rows[0]
    record_id = job["creator_record_id"]
    token = job["lease_token"]
    snapshot_committed = False
    postprocessing_started = False
    try:
        if vendor_management_ready(db):
            postprocessing_started = db.rpc("start_creator_vendor_postprocessing", {
                "p_record_id": record_id, "p_token": token,
            }).execute().data is True
            if not postprocessing_started:
                raise CreatorStockError("Snapshot is unavailable or its vendor is being deleted")
        record = fetch_creator_record(record_id)
        product = prepare_creator_vendor_product(db, record) if get_settings().creator_vendor_product_sync_enabled else None
        rpc_name = "complete_creator_vendor_product_snapshot" if product is not None else "complete_creator_vendor_snapshot"
        arguments = {
            "p_record_id": record_id, "p_lease_token": token,
            "p_generation": job["generation"], "p_record": record,
        }
        if product is not None:
            arguments["p_product"] = product
        finished = db.rpc(rpc_name, arguments).execute()
        if finished.data is not True:
            raise CreatorStockError("Snapshot lease expired before completion")
        snapshot_committed = True
        if product is not None:
            invalidate_catalog()
            rows = db.table("products").select("id").eq("creator_record_id", record_id).limit(1).execute().data or []
            if len(rows) != 1 or not rows[0].get("id"):
                raise CreatorStockError("Synced product could not be found")
            product_id = str(rows[0]["id"])
            if write_creator_website_product_id(record, product_id):
                if fetch_creator_record(record_id).get("Website_Product_ID") != product_id:
                    raise CreatorStockError("Creator website product link could not be verified")
            if get_settings().creator_vendor_stock_operations_enabled:
                published = db.rpc("publish_creator_vendor_product", {
                    "p_record_id": record_id, "p_product_id": product_id, "p_generation": job["generation"],
                }).execute().data
                if published is True:
                    invalidate_catalog()
    except Exception as exc:
        logger.exception("Creator vendor snapshot failed for record %s", record_id)
        message = str(exc) if isinstance(exc, CreatorStockError) else f"Unexpected {type(exc).__name__}; check logs"
        delay = min(3600, 30 * (2 ** min(job["attempts"], 7)))
        if snapshot_committed:
            db.rpc("enqueue_creator_vendor_snapshot", {"p_record_id": record_id}).execute()
        query = db.table("creator_vendor_snapshots").update({
            "lease_token": None, "lease_expires_at": None, "last_error": message[:500],
            "next_attempt_at": (datetime.now(timezone.utc) + timedelta(seconds=delay)).isoformat(),
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }).eq("creator_record_id", record_id)
        query = query.is_("lease_token", "null") if snapshot_committed else query.eq("lease_token", token)
        result = query.execute()
        if not result.data:
            logger.error("Could not record Creator snapshot failure for record %s; lease may have expired", record_id)
    finally:
        if postprocessing_started and db.rpc("finish_creator_vendor_postprocessing", {
            "p_record_id": record_id, "p_token": token,
        }).execute().data is not True:
            logger.error("Could not release Creator postprocessing lease for record %s", record_id)
    return True


def enqueue_missing_creator_vendor_products() -> int:
    if not get_settings().creator_vendor_product_sync_enabled:
        return 0
    db = get_supabase()
    offset = 0
    queued = 0
    while True:
        jobs = (
            db.table("vendor_creator_stock_jobs").select("creator_record_id")
            .eq("status", "completed").not_.is_("creator_record_id", "null")
            .order("request_id").order("variant_index").range(offset, offset + 99).execute().data or []
        )
        record_ids = list({str(job["creator_record_id"]) for job in jobs})
        if record_ids:
            products = db.table("products").select("creator_record_id").in_(
                "creator_record_id", record_ids
            ).execute().data or []
            existing = {str(product["creator_record_id"]) for product in products}
            snapshots = db.table("creator_vendor_snapshots").select(
                "creator_record_id,generation,completed_generation,lease_token,last_error"
            ).in_("creator_record_id", record_ids).execute().data or []
            by_id = {str(snapshot["creator_record_id"]): snapshot for snapshot in snapshots}
            for record_id in record_ids:
                snapshot = by_id.get(record_id)
                if record_id in existing or (snapshot and (
                    snapshot["generation"] != snapshot["completed_generation"]
                    or snapshot.get("lease_token") or snapshot.get("last_error")
                )):
                    continue
                db.rpc("enqueue_creator_vendor_snapshot", {"p_record_id": record_id}).execute()
                queued += 1
        if len(jobs) < 100:
            return queued
        offset += len(jobs)


async def creator_vendor_webhook_loop() -> None:
    next_missing_check = 0.0
    while True:
        try:
            if time.monotonic() >= next_missing_check:
                await asyncio.to_thread(enqueue_missing_creator_vendor_products)
                next_missing_check = time.monotonic() + MISSING_PRODUCT_RECHECK_SECONDS
            processed = await asyncio.to_thread(process_creator_vendor_event)
        except Exception:
            logger.exception("Creator vendor snapshot worker failed")
            processed = False
            next_missing_check = time.monotonic() + MISSING_PRODUCT_RECHECK_SECONDS
        if not processed:
            await asyncio.sleep(5)


def enqueue_creator_vendor_reconciliation() -> int:
    query = urlencode({"max_records": 1000, "field_config": "custom", "fields": "Stock_Sync_Key"})
    url = f"{_base_url()}/report/Vendor_stock_Report?{query}"
    cursor = None
    seen_cursors: set[str] = set()
    record_ids: set[str] = set()
    while True:
        result, next_cursor = _request_with_cursor(url, cursor=cursor)
        if result.get("code") == 9280:
            break
        records = result.get("data")
        if not isinstance(records, list):
            raise CreatorStockError("Creator returned an invalid stock report page")
        for record in records:
            if not isinstance(record, dict):
                raise CreatorStockError("Creator returned an invalid stock report record")
            record_id = str(record.get("ID") or "")
            if not record_id.isascii() or not record_id.isdigit() or len(record_id) > 30:
                raise CreatorStockError("Creator returned an invalid stock record ID")
            record_ids.add(record_id)
        if not next_cursor:
            break
        if next_cursor in seen_cursors:
            raise CreatorStockError("Creator returned a repeated stock report cursor")
        seen_cursors.add(next_cursor)
        cursor = next_cursor

    db = get_supabase()
    for record_id in sorted(record_ids):
        db.rpc("enqueue_creator_vendor_snapshot", {"p_record_id": record_id}).execute()
    if get_settings().creator_vendor_product_sync_enabled:
        reconciled = db.rpc("reconcile_creator_vendor_report", {"p_record_ids": sorted(record_ids)}).execute().data
        if reconciled is True:
            invalidate_catalog()
    return len(record_ids)


async def creator_vendor_reconciliation_loop() -> None:
    while True:
        try:
            count = await asyncio.to_thread(enqueue_creator_vendor_reconciliation)
            logger.info("Queued %d Creator stock records for reconciliation", count)
        except Exception:
            logger.exception("Creator vendor reconciliation failed")
        await asyncio.sleep(HOURLY_RECONCILIATION_SECONDS)
