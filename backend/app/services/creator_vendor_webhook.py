import asyncio
import logging
from datetime import datetime, timedelta, timezone
from urllib.parse import quote, urlencode

from ..database import get_supabase
from .vendor_creator_stock import CreatorStockError, _base_url, _request

logger = logging.getLogger(__name__)

FIELDS = (
    "Vendor_ID", "Vendor_Name", "Product_Request_ID", "Product_Name", "Description",
    "Category", "Material", "Colour", "Size", "SKU", "Cost_Price", "Selling_Price",
    "Stock_Quantity", "Product_Image", "Stock_Status", "Website_Product_ID", "Stock_Sync_Key",
)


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
    try:
        record = fetch_creator_record(record_id)
        finished = db.rpc("complete_creator_vendor_snapshot", {
            "p_record_id": record_id, "p_lease_token": token,
            "p_generation": job["generation"], "p_record": record,
        }).execute()
        if finished.data is not True:
            raise CreatorStockError("Snapshot lease expired before completion")
    except Exception as exc:
        logger.exception("Creator vendor snapshot failed for record %s", record_id)
        message = str(exc) if isinstance(exc, CreatorStockError) else f"Unexpected {type(exc).__name__}; check logs"
        delay = min(3600, 30 * (2 ** min(job["attempts"], 7)))
        result = db.table("creator_vendor_snapshots").update({
            "lease_token": None, "lease_expires_at": None, "last_error": message[:500],
            "next_attempt_at": (datetime.now(timezone.utc) + timedelta(seconds=delay)).isoformat(),
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }).eq("creator_record_id", record_id).eq("lease_token", token).execute()
        if not result.data:
            logger.error("Could not record Creator snapshot failure for record %s; lease may have expired", record_id)
    return True


async def creator_vendor_webhook_loop() -> None:
    while True:
        try:
            processed = await asyncio.to_thread(process_creator_vendor_event)
        except Exception:
            logger.exception("Creator vendor snapshot worker failed")
            processed = False
        if not processed:
            await asyncio.sleep(5)
