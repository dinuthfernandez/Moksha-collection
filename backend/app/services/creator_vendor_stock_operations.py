import asyncio
import json
import logging
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

from ..database import get_supabase
from .cache import invalidate_catalog
from .creator_vendor_webhook import fetch_creator_record
from .vendor_creator_stock import CreatorStockError, _base_url, _request

logger = logging.getLogger(__name__)


class CreatorStockConflict(CreatorStockError):
    pass


def _creator_stock(record_id: str, vendor_id: str, request_id: str, *, reducing: bool) -> int:
    record = fetch_creator_record(record_id)
    if str(record.get("Vendor_ID")) != vendor_id or str(record.get("Product_Request_ID")) != request_id:
        raise CreatorStockConflict("Creator product ownership changed; manual review is required")
    if reducing and record.get("Stock_Status") != "Active":
        raise CreatorStockConflict("Creator product is inactive; manual review is required")
    stock = str(record.get("Stock_Quantity", ""))
    if not stock.isascii() or not stock.isdigit() or int(stock) > 2_147_483_647:
        raise CreatorStockError("Creator stock quantity is invalid")
    return int(stock)


def _set_creator_stock(record_id: str, stock: int) -> None:
    url = f"{_base_url()}/report/Vendor_stock_Report/{quote(record_id, safe='')}"
    payload = json.dumps({"data": {"Stock_Quantity": stock}, "skip_workflow": ["all"]}).encode()
    result = _request(url, data=payload, content_type="application/json", method="PATCH")
    data = result.get("data")
    if not isinstance(data, dict) or str(data.get("ID")) != record_id:
        raise CreatorStockError("Creator did not confirm the updated stock record")


def process_vendor_stock_operation(operation_id: str | None = None) -> str:
    db = get_supabase()
    claimed = db.rpc("claim_vendor_stock_operation", {"p_operation_id": operation_id}).execute().data or []
    if not claimed:
        if not operation_id:
            return "idle"
        rows = db.table("vendor_stock_operations").select("status").eq("id", operation_id).limit(1).execute().data or []
        if len(rows) != 1:
            raise CreatorStockError("Vendor stock operation was not found")
        status = rows[0].get("status")
        if status not in ("pending", "processing", "conflict", "completed"):
            raise CreatorStockError("Vendor stock operation has an invalid status")
        return "pending" if status == "processing" else status
    job = claimed[0]
    record_id = str(job["creator_record_id"])
    previous = int(job["previous_stock"])
    desired = int(job["desired_stock"])
    status = "completed"
    message = None
    retry_at = None
    try:
        products = db.table("products").select("vendor_id,creator_request_id,creator_record_id").eq(
            "id", job["product_id"]
        ).limit(1).execute().data or []
        if len(products) != 1 or str(products[0].get("creator_record_id")) != record_id:
            raise CreatorStockConflict("Vendor product link changed; manual review is required")
        vendor_id = str(products[0].get("vendor_id") or "")
        request_id = str(products[0].get("creator_request_id") or "")
        if not vendor_id or not request_id:
            raise CreatorStockConflict("Vendor product ownership is missing; manual review is required")
        current = _creator_stock(record_id, vendor_id, request_id, reducing=desired < previous)
        if current == previous:
            _set_creator_stock(record_id, desired)
            current = _creator_stock(record_id, vendor_id, request_id, reducing=desired < previous)
        if current != desired:
            raise CreatorStockConflict("Creator stock changed outside the website; manual review is required")
    except CreatorStockConflict as exc:
        logger.error("Vendor stock operation %s requires manual review: %s", job["id"], exc)
        status = "conflict"
        message = str(exc)
    except Exception as exc:
        logger.exception("Vendor stock operation %s failed; it will be retried", job["id"])
        status = "pending"
        message = str(exc) if isinstance(exc, CreatorStockError) else f"Unexpected {type(exc).__name__}; check logs"
        delay = min(3600, 30 * (2 ** min(int(job["attempts"]), 7)))
        retry_at = (datetime.now(timezone.utc) + timedelta(seconds=delay)).isoformat()
    result = db.rpc("finish_vendor_stock_operation", {
        "p_id": job["id"], "p_token": job["lease_token"], "p_status": status,
        "p_error": message, "p_retry_at": retry_at,
    }).execute().data
    if result is not True:
        raise CreatorStockError("Vendor stock operation lease was lost before recording its result")
    return status


def process_vendor_order_restock() -> bool:
    db = get_supabase()
    claimed = db.rpc("claim_vendor_order_restock").execute().data or []
    if not claimed:
        return False
    job = claimed[0]
    completed = False
    message = None
    retry_at = None
    try:
        items = db.table("order_items").select("product_id,vendor_id,quantity").eq(
            "id", job["order_item_id"]
        ).limit(1).execute().data or []
        if len(items) != 1 or not items[0].get("product_id") or not items[0].get("vendor_id"):
            raise CreatorStockError("Vendor order item or ownership is unavailable")
        item = items[0]
        quantity = int(item.get("quantity") or 0)
        if quantity <= 0:
            raise CreatorStockError("Vendor order item quantity is invalid")
        operation = db.rpc("adjust_vendor_stock", {
            "p_product_id": item["product_id"], "p_vendor_id": item["vendor_id"],
            "p_delta": quantity, "p_source_key": f"order-restock:{job['order_item_id']}",
        }).execute().data
        if not operation:
            raise CreatorStockError("Vendor restock operation could not be created")
        invalidate_catalog()
        completed = True
    except Exception as exc:
        logger.exception("Vendor order restock %s failed; it will be retried", job["order_item_id"])
        message = str(exc) if isinstance(exc, CreatorStockError) else f"Unexpected {type(exc).__name__}; check logs"
        delay = min(3600, 30 * (2 ** min(int(job["attempts"]), 7)))
        retry_at = (datetime.now(timezone.utc) + timedelta(seconds=delay)).isoformat()
    result = db.rpc("finish_vendor_order_restock", {
        "p_item_id": job["order_item_id"], "p_token": job["lease_token"],
        "p_completed": completed, "p_error": message, "p_retry_at": retry_at,
    }).execute().data
    if result is not True:
        raise CreatorStockError("Vendor restock lease was lost before recording its result")
    return True


async def vendor_stock_operations_loop() -> None:
    while True:
        try:
            db = get_supabase()
            await asyncio.to_thread(lambda: db.rpc("release_one_expired_vendor_reservation").execute())
            await asyncio.to_thread(process_vendor_order_restock)
            status = await asyncio.to_thread(process_vendor_stock_operation)
        except Exception:
            logger.exception("Vendor stock operations worker failed")
            status = "idle"
        if status == "idle":
            await asyncio.sleep(5)
