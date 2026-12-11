import io
import json
from decimal import Decimal, InvalidOperation
from urllib import error, request
from urllib.parse import parse_qs, quote, urlencode, urlsplit

from PIL import Image, UnidentifiedImageError

from .product_images import store_product_image
from .vendor_creator_stock import CreatorStockError, _base_url, _request
from .zoho_creator import _token

MAX_IMAGE_BYTES = 5 * 1024 * 1024
MAX_IMAGE_PIXELS = 25_000_000


def write_creator_website_product_id(record: dict, product_id: str) -> bool:
    current = record.get("Website_Product_ID")
    if current == product_id:
        return False
    if current not in (None, ""):
        raise CreatorStockError("Creator record has a different website product ID")
    record_id = str(record["ID"])
    url = f"{_base_url()}/report/Vendor_stock_Report/{quote(record_id, safe='')}"
    payload = json.dumps({"data": {"Website_Product_ID": product_id}, "skip_workflow": ["all"]}).encode()
    result = _request(url, data=payload, content_type="application/json", method="PATCH")
    if not isinstance(result.get("data"), dict) or str(result["data"].get("ID")) != record_id:
        raise CreatorStockError("Creator did not confirm the website product link")
    return True


def _price(value: object, field: str) -> str:
    try:
        amount = Decimal(str(value))
    except InvalidOperation as exc:
        raise CreatorStockError(f"Creator {field} is not a valid price") from exc
    if not amount.is_finite() or amount < 0 or amount > Decimal("9999999.999") or amount.as_tuple().exponent < -3:
        raise CreatorStockError(f"Creator {field} is outside the supported price range")
    return str(amount)


def _download_image(record_id: str, image_ref: str) -> bytes:
    paths = parse_qs(urlsplit(image_ref).query).get("filepath", [])
    if len(paths) != 1 or not paths[0]:
        raise CreatorStockError("Creator image reference has no valid filepath")
    url = f"{_base_url()}/report/Vendor_stock_Report/{quote(record_id, safe='')}/Product_Image/download"
    url += "?" + urlencode({"filepath": paths[0]})
    req = request.Request(url, headers={"Authorization": f"Zoho-oauthtoken {_token()}"}, method="GET")
    try:
        with request.urlopen(req, timeout=30) as response:
            data = response.read(MAX_IMAGE_BYTES + 1)
    except (error.URLError, TimeoutError) as exc:
        raise CreatorStockError("Creator product image could not be downloaded") from exc
    if not data or len(data) > MAX_IMAGE_BYTES:
        raise CreatorStockError("Creator product image is empty or larger than 5 MB")
    try:
        with Image.open(io.BytesIO(data)) as image:
            if image.format not in ("JPEG", "PNG", "WEBP") or image.width * image.height > MAX_IMAGE_PIXELS:
                raise CreatorStockError("Creator product image format or dimensions are unsupported")
            image.verify()
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
        raise CreatorStockError("Creator product image is invalid") from exc
    return data


def prepare_creator_vendor_product(db, record: dict) -> dict | None:
    record_id = str(record["ID"])
    jobs = db.table("vendor_creator_stock_jobs").select("request_id,variant_index").eq(
        "creator_record_id", record_id
    ).eq("status", "completed").execute().data or []
    if not jobs:
        return None
    if len(jobs) != 1:
        raise CreatorStockError("Creator stock record has multiple transfer jobs")
    job = jobs[0]
    request_id = str(job["request_id"])
    requests = db.table("vendor_product_requests").select("id,vendor_id,status").eq(
        "id", request_id
    ).limit(1).execute().data or []
    if len(requests) != 1 or requests[0]["status"] != "approved":
        raise CreatorStockError("Creator stock record does not have an approved request")
    if (
        str(record.get("Vendor_ID")) != str(requests[0]["vendor_id"])
        or str(record.get("Product_Request_ID")) != request_id
        or record.get("Stock_Sync_Key") != f"{request_id}:{job['variant_index']}"
    ):
        raise CreatorStockError("Creator stock record does not match its approved request")

    name = record.get("Product_Name")
    category = record.get("Category")
    status = record.get("Stock_Status")
    if not isinstance(name, str) or not name.strip() or len(name.strip()) > 200:
        raise CreatorStockError("Creator product name is invalid")
    if category not in ("clothing", "accessories", "saree"):
        raise CreatorStockError("Creator product category is invalid")
    if status not in ("Active", "Inactive"):
        raise CreatorStockError("Creator product stock status is invalid")
    stock_text = str(record.get("Stock_Quantity", ""))
    if not stock_text.isascii() or not stock_text.isdigit() or int(stock_text) > 2_147_483_647:
        raise CreatorStockError("Creator product stock quantity is invalid")
    images = record.get("Product_Image")
    if not isinstance(images, list) or len(images) != 1 or not isinstance(images[0], str) or not images[0]:
        raise CreatorStockError("Creator product must have exactly one photo")
    for field in ("Description", "Material", "Colour", "Size", "SKU"):
        if record.get(field) is not None and not isinstance(record[field], str):
            raise CreatorStockError(f"Creator {field} has an invalid value")

    price = _price(record.get("Selling_Price"), "Selling_Price")
    cost = _price(record.get("Cost_Price"), "Cost_Price")
    current = db.table("products").select("creator_image_ref,image_url").eq(
        "creator_record_id", record_id
    ).limit(1).execute().data or []
    image_ref = images[0]
    if current and current[0].get("creator_image_ref") == image_ref and current[0].get("image_url"):
        image_url = current[0]["image_url"]
    else:
        image_url = store_product_image(f"creator-{record_id}", _download_image(record_id, image_ref))
    return {
        "name": name.strip(), "description": record.get("Description") or "",
        "category": category, "material": record.get("Material") or "",
        "color": record.get("Colour") or "", "size": record.get("Size") or "",
        "sku": record.get("SKU") or "", "price": price, "cost": cost, "stock": int(stock_text),
        "status": status, "image_ref": image_ref, "image_url": image_url,
    }
