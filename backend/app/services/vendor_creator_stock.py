import asyncio
import json
import logging
from datetime import datetime, timedelta, timezone
from urllib import error, parse, request
from uuid import uuid4

from ..config import get_settings
from ..database import get_supabase
from .zoho_creator import _invalidate_token, _token

logger = logging.getLogger(__name__)


class CreatorStockError(RuntimeError):
    pass


def _base_url() -> str:
    settings = get_settings()
    if not all((settings.zoho_creator_owner, settings.zoho_creator_app,
                settings.zoho_client_id, settings.zoho_client_secret, settings.zoho_refresh_token)):
        raise CreatorStockError("Zoho Creator is not configured")
    owner = parse.quote(settings.zoho_creator_owner, safe="")
    app = parse.quote(settings.zoho_creator_app, safe="")
    return f"{settings.zoho_creator_api_url}/data/{owner}/{app}"


def _request_with_cursor(
    url: str, *, data: bytes | None = None, content_type: str | None = None,
    cursor: str | None = None, method: str | None = None,
) -> tuple[dict, str | None]:
    for attempt in range(2):
        token = _token()
        headers = {"Authorization": f"Zoho-oauthtoken {token}"}
        if content_type:
            headers["Content-Type"] = content_type
        if cursor:
            headers["record_cursor"] = cursor
        req = request.Request(url, data=data, headers=headers, method=method or ("POST" if data is not None else "GET"))
        try:
            with request.urlopen(req, timeout=30) as response:
                result = json.load(response)
                next_cursor = response.headers.get("record_cursor")
        except error.HTTPError as exc:
            try:
                result = json.load(exc)
            except (ValueError, UnicodeDecodeError):
                raise CreatorStockError(f"Creator returned HTTP {exc.code}") from exc
            if exc.code == 401 and result.get("code") == 1030 and attempt == 0:
                _invalidate_token(token)
                continue
            if exc.code == 400 and result.get("code") == 9280:
                return {"code": 9280}, None
            raise CreatorStockError(f"Creator returned HTTP {exc.code}, code {result.get('code')}") from exc
        except (error.URLError, TimeoutError, ValueError) as exc:
            raise CreatorStockError("Creator request failed or returned invalid JSON") from exc
        if result.get("code") != 3000:
            raise CreatorStockError(f"Creator returned code {result.get('code')}")
        return result, next_cursor
    raise CreatorStockError("Creator authorization retry failed")


def _request(url: str, *, data: bytes | None = None, content_type: str | None = None, method: str | None = None) -> dict:
    result, _ = _request_with_cursor(url, data=data, content_type=content_type, method=method)
    return result


def _find_record(key: str) -> dict | None:
    query = parse.urlencode({
        "criteria": f'Stock_Sync_Key == "{key}"',
        "field_config": "custom",
        "fields": "Stock_Sync_Key,Product_Image",
    })
    result = _request(f"{_base_url()}/report/Vendor_stock_Report?{query}")
    if result["code"] == 9280:
        return None
    records = result.get("data")
    if not isinstance(records, list) or len(records) != 1:
        raise CreatorStockError("Creator returned an unexpected number of matching stock records")
    record = records[0]
    if record.get("Stock_Sync_Key") != key or not record.get("ID") or "Product_Image" not in record:
        raise CreatorStockError("Creator report must expose Stock Sync Key and Product Image")
    return record


def _create_record(product: dict, variant: dict, key: str) -> None:
    data = {
        "Stock_Sync_Key": key,
        "Vendor_ID": product["vendor_id"],
        "Vendor_Name": product["vendors"]["store_name"],
        "Product_Request_ID": product["id"],
        "Product_Name": product["name"],
        "Description": product["description"],
        "Category": product["category"],
        "Material": product["material"],
        "Colour": variant["color"],
        "Size": variant["size"],
        "SKU": variant["sku"],
        "Cost_Price": str(product["cost_price"]),
        "Selling_Price": str(product["selling_price"]),
        "Stock_Quantity": variant["quantity"],
        "Stock_Status": "Active",
    }
    payload = json.dumps({"data": data, "skip_workflow": ["all"]}).encode()
    result = _request(f"{_base_url()}/form/Vendor_stock", data=payload, content_type="application/json")
    if not result.get("data", {}).get("ID"):
        raise CreatorStockError("Creator did not return the new stock record ID")


def _upload_image(record_id: str, image: bytes) -> None:
    boundary = f"moksha-{uuid4().hex}"
    prefix = (
        f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="variant.jpg"\r\n'
        "Content-Type: image/jpeg\r\n\r\n"
    ).encode()
    data = prefix + image + f"\r\n--{boundary}--\r\n".encode()
    query = parse.urlencode({"skip_workflow": '["all"]'})
    url = f"{_base_url()}/report/Vendor_stock_Report/{parse.quote(record_id, safe='')}/Product_Image/upload?{query}"
    _request(url, data=data, content_type=f"multipart/form-data; boundary={boundary}")


def sync_one_job() -> bool:
    db = get_supabase()
    claimed = db.rpc("claim_vendor_creator_stock_job").execute().data or []
    if not claimed:
        return False
    job = claimed[0]
    request_id = str(job["request_id"])
    index = job["variant_index"]
    token = job["lease_token"]
    try:
        rows = db.table("vendor_product_requests").select(
            "id,vendor_id,name,description,category,material,cost_price,selling_price,"
            "variants,status,vendors(store_name)"
        ).eq("id", request_id).limit(1).execute().data or []
        if not rows or rows[0]["status"] != "approved":
            raise CreatorStockError("Approved product request is unavailable")
        product = rows[0]
        variant = product["variants"][index]
        key = f"{request_id}:{index}"
        record = _find_record(key)
        if record is None:
            _create_record(product, variant, key)
            record = _find_record(key)
        if record is None:
            raise CreatorStockError("Created Creator stock record could not be found")
        images = record["Product_Image"]
        if not isinstance(images, list):
            raise CreatorStockError("Creator returned an unexpected image field format")
        if len(images) > 1:
            raise CreatorStockError("Creator stock record has more than one photo; manual review required")
        if not images:
            image = db.storage.from_("vendor-requests").download(variant["image_path"])
            _upload_image(str(record["ID"]), image)
            record = _find_record(key)
            if record is None or not isinstance(record["Product_Image"], list) or len(record["Product_Image"]) != 1:
                raise CreatorStockError("Could not verify the uploaded variant photo")
        update = {"status": "completed", "creator_record_id": str(record["ID"]), "last_error": None}
    except Exception as exc:
        logger.exception("Creator stock sync failed for request %s variant %s", request_id, index)
        delay = min(3600, 30 * (2 ** min(job["attempts"], 7)))
        message = str(exc) if isinstance(exc, CreatorStockError) else f"Unexpected {type(exc).__name__}; check server logs"
        update = {"status": "failed", "last_error": message[:500],
                  "next_attempt_at": (datetime.now(timezone.utc) + timedelta(seconds=delay)).isoformat()}
    update.update({"lease_token": None, "lease_expires_at": None, "updated_at": datetime.now(timezone.utc).isoformat()})
    result = db.table("vendor_creator_stock_jobs").update(update).eq("request_id", request_id).eq(
        "variant_index", index
    ).eq("lease_token", token).execute()
    if not result.data:
        raise CreatorStockError("Stock sync lease was lost before recording the result")
    return True


async def vendor_creator_stock_loop() -> None:
    while True:
        try:
            processed = await asyncio.to_thread(sync_one_job)
        except Exception:
            logger.exception("Creator stock sync worker failed")
            processed = False
        if not processed:
            await asyncio.sleep(30)
