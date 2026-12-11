import asyncio
import json
import logging
import re
from datetime import datetime, timezone
from typing import Callable
from urllib.parse import unquote, urlencode, urlsplit
from uuid import UUID

from ..database import get_supabase
from .cache import invalidate_catalog
from .vendor_creator_stock import CreatorStockError, _base_url, _request, _request_with_cursor
from .vendor_management_schema import vendor_management_ready

logger = logging.getLogger(__name__)


def _creator_records(vendor_id: str, heartbeat: Callable[[], None] | None = None) -> set[str]:
    criteria = f'Vendor_ID == "{UUID(vendor_id)}"'
    query = urlencode({"criteria": criteria, "max_records": 1000, "field_config": "custom", "fields": "Vendor_ID"})
    url = f"{_base_url()}/report/Vendor_stock_Report?{query}"
    cursor = None
    seen_cursors: set[str] = set()
    ids: set[str] = set()
    while True:
        if heartbeat:
            heartbeat()
        result, next_cursor = _request_with_cursor(url, cursor=cursor)
        if result.get("code") == 9280:
            return ids
        records = result.get("data")
        if not isinstance(records, list):
            raise CreatorStockError("Creator returned an invalid vendor stock report")
        for record in records:
            if not isinstance(record, dict) or record.get("Vendor_ID") != vendor_id:
                raise CreatorStockError("Creator returned a stock record for another vendor")
            record_id = str(record.get("ID") or "")
            if not re.fullmatch(r"[0-9]{1,30}", record_id, flags=re.ASCII):
                raise CreatorStockError("Creator returned an invalid stock record ID")
            ids.add(record_id)
        if not next_cursor:
            return ids
        if next_cursor in seen_cursors:
            raise CreatorStockError("Creator returned a repeated report cursor")
        seen_cursors.add(next_cursor)
        cursor = next_cursor


def _refresh(db, vendor_id: str, token: str, ids: set[str] | None = None) -> None:
    if db.rpc("refresh_vendor_deletion", {
        "p_vendor_id": vendor_id, "p_token": token, "p_creator_ids": sorted(ids or set()),
    }).execute().data is not True:
        raise RuntimeError("The vendor deletion lease was lost")


def _delete_creator_records(db, vendor_id: str, token: str, known_ids: set[str]) -> set[str]:
    heartbeat = lambda: _refresh(db, vendor_id, token)
    remaining = _creator_records(vendor_id, heartbeat)
    for record_id in known_ids - remaining:
        heartbeat()
        query = urlencode({"criteria": f"ID == {record_id}", "field_config": "custom", "fields": "Vendor_ID"})
        result = _request(f"{_base_url()}/report/Vendor_stock_Report?{query}")
        if result.get("code") == 9280:
            continue
        records = result.get("data")
        if not isinstance(records, list) or len(records) != 1 or not isinstance(records[0], dict) or str(records[0].get("ID")) != record_id:
            raise CreatorStockError("Creator returned an invalid stock ownership result")
        if records[0].get("Vendor_ID") != vendor_id:
            raise CreatorStockError("A linked Creator stock record belongs to another vendor")
        raise CreatorStockError("Creator returned inconsistent vendor stock results")
    while remaining:
        known_ids.update(remaining)
        _refresh(db, vendor_id, token, known_ids)
        payload = json.dumps({
            "criteria": f'Vendor_ID == "{vendor_id}"',
            "skip_workflow": ["form_workflow"],
        }).encode()
        result = _request(
            f"{_base_url()}/report/Vendor_stock_Report?process_until_limit=true",
            data=payload, content_type="application/json", method="DELETE",
        )
        details = result.get("result")
        if isinstance(details, dict) and details.get("code") not in (None, 3000):
            raise CreatorStockError("Creator did not confirm stock deletion")
        after = _creator_records(vendor_id, heartbeat)
        if after and not remaining.difference(after):
            raise CreatorStockError("Creator stock deletion made no progress")
        remaining = after
    return known_ids


def _order_image_paths(db, vendor_id: str) -> set[str]:
    paths: set[str] = set()
    offset = 0
    marker = "/storage/v1/object/public/product-images/"
    while True:
        rows = db.table("order_items").select("id,product_image_url").eq("vendor_id", vendor_id).order(
            "id"
        ).range(offset, offset + 99).execute().data or []
        for row in rows:
            path = urlsplit(row.get("product_image_url") or "").path
            if marker in path:
                paths.add(unquote(path.split(marker, 1)[1]))
        if len(rows) < 100:
            return paths
        offset += len(rows)


def _clear_folder(db, bucket_name: str, prefix: str, vendor_id: str, token: str, protected: set[str]) -> None:
    bucket = db.storage.from_(bucket_name)
    entries = []
    offset = 0
    while True:
        _refresh(db, vendor_id, token)
        page = bucket.list(prefix, {
            "limit": 100, "offset": offset, "sortBy": {"column": "name", "order": "asc"},
        })
        entries.extend(page)
        if len(page) < 100:
            break
        offset += len(page)
    files: list[str] = []
    for entry in entries:
        name = entry.get("name")
        if not isinstance(name, str) or name in ("", ".", "..") or "/" in name or "\\" in name:
            raise RuntimeError("Storage returned an invalid vendor image path")
        path = f"{prefix}/{name}"
        if entry.get("id") is None:
            _clear_folder(db, bucket_name, path, vendor_id, token, protected)
        elif path not in protected:
            files.append(path)
    for offset in range(0, len(files), 100):
        _refresh(db, vendor_id, token)
        removed = bucket.remove(files[offset:offset + 100])
        if len(removed) != len(files[offset:offset + 100]):
            raise RuntimeError("Could not verify vendor image cleanup")


def delete_vendor(vendor_id: UUID) -> str:
    vendor = str(vendor_id)
    db = get_supabase()
    result = db.rpc("begin_vendor_deletion", {"p_vendor_id": vendor}).execute().data
    invalidate_catalog()
    if not isinstance(result, dict):
        raise RuntimeError("Could not start vendor deletion")
    if result.get("waiting") is True:
        return "waiting"
    token = result.get("token")
    creator_ids = result.get("creator_ids")
    if not isinstance(token, str) or not isinstance(creator_ids, list) or any(
        not isinstance(value, str) or not re.fullmatch(r"[0-9]{1,30}", value, flags=re.ASCII)
        for value in creator_ids
    ):
        raise RuntimeError("Invalid vendor deletion manifest")
    try:
        order_image_paths = _order_image_paths(db, vendor)
        ids = _delete_creator_records(db, vendor, token, set(creator_ids))
        _clear_folder(db, "vendor-logos", vendor, vendor, token, set())
        _clear_folder(db, "vendor-requests", vendor, vendor, token, set())
        for record_id in sorted(ids):
            _clear_folder(db, "product-images", f"creator-{record_id}", vendor, token, order_image_paths)
        _refresh(db, vendor, token)
        finished = db.rpc("finish_vendor_deletion", {
            "p_vendor_id": vendor, "p_token": token, "p_error": None,
        }).execute().data
        if finished is not True:
            raise RuntimeError("Could not finalize vendor deletion")
    except Exception as exc:
        logger.exception("Vendor deletion failed for %s", vendor)
        released = db.rpc("finish_vendor_deletion", {
            "p_vendor_id": vendor, "p_token": token,
            "p_error": f"Deletion failed ({type(exc).__name__}); check server logs",
        }).execute().data
        if released is not True:
            logger.error("Could not release the deletion lease for vendor %s", vendor)
        raise
    invalidate_catalog()
    return "deleted"


async def vendor_deletion_loop() -> None:
    while True:
        try:
            db = get_supabase()
            if not vendor_management_ready(db):
                await asyncio.sleep(30)
                continue
            now = datetime.now(timezone.utc).isoformat()
            rows = db.table("vendor_deletions").select("vendor_id").lte(
                "ready_at", now
            ).or_(f"lease_token.is.null,lease_expires_at.lt.{now}").order("ready_at").limit(1).execute().data or []
            if rows:
                await asyncio.to_thread(delete_vendor, UUID(rows[0]["vendor_id"]))
        except Exception:
            logger.exception("Vendor deletion worker failed")
        await asyncio.sleep(30)
