import base64
import binascii
import io
import logging
import re
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from fastapi.responses import JSONResponse
from PIL import Image, UnidentifiedImageError
from postgrest.exceptions import APIError
from pydantic import BaseModel, Field, field_validator

from ..database import get_supabase
from ..config import get_settings
from ..deps import get_current_admin, get_current_vendor
from ..security import create_vendor_token, hash_password, verify_password
from ..services.product_images import compress_image
from ..services.creator_vendor_stock_operations import process_vendor_stock_operation
from ..services.cache import invalidate_catalog
from ..services.product_reviews import review_summaries, vendor_review_products
from ..services.vendor_deletion import delete_vendor
from ..services.vendor_management_schema import vendor_management_ready

logger = logging.getLogger(__name__)
router = APIRouter(tags=["vendors"])
Category = Literal["clothing", "accessories", "saree"]
MAX_IMAGE_BYTES = 5 * 1024 * 1024
MAX_REQUEST_IMAGE_BYTES = 25 * 1024 * 1024


class VendorCreate(BaseModel):
    username: str = Field(min_length=3, max_length=40)
    password: str = Field(min_length=12, max_length=72)
    store_name: str = Field(min_length=1, max_length=120)
    description: str = Field(min_length=1, max_length=2000)
    logo: str = Field(max_length=7_000_100)
    categories: list[Category] = Field(min_length=1, max_length=3)

    @field_validator("username")
    @classmethod
    def valid_username(cls, value: str) -> str:
        value = value.strip().lower()
        if not re.fullmatch(r"[a-z0-9._-]{3,40}", value):
            raise ValueError("Use 3–40 letters, numbers, dots, underscores or hyphens")
        return value

    @field_validator("password")
    @classmethod
    def valid_password(cls, value: str) -> str:
        if len(value.encode("utf-8")) > 72:
            raise ValueError("Password must be at most 72 bytes")
        return value

    @field_validator("store_name", "description")
    @classmethod
    def nonempty(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("This field is required")
        return value.strip()


class VendorLogin(BaseModel):
    username: str = Field(min_length=1, max_length=40)
    password: str = Field(min_length=1, max_length=72)


class ProductVariant(BaseModel):
    color: str = Field(max_length=100)
    size: str = Field(max_length=100)
    quantity: int = Field(ge=0, le=1_000_000)
    sku: str = Field(default="", max_length=100)
    image: str = Field(min_length=1, max_length=7_000_100)


class ProductRequest(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    description: str = Field(min_length=1, max_length=5000)
    category: Category
    material: str = Field(min_length=1, max_length=200)
    cost_price: Decimal = Field(ge=0, max_digits=10, decimal_places=3)
    selling_price: Decimal = Field(ge=0, max_digits=10, decimal_places=3)
    variants: list[ProductVariant] = Field(min_length=1, max_length=100)

    @field_validator("name", "description", "material")
    @classmethod
    def nonempty(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("This field is required")
        return value.strip()


class StoreVisit(BaseModel):
    session_id: UUID


class StoreVisibility(BaseModel):
    visible: bool


class ProductReview(BaseModel):
    decision: Literal["approved", "rejected"]
    reason: str | None = Field(default=None, max_length=2000)

    @field_validator("reason")
    @classmethod
    def trim_reason(cls, value: str | None) -> str | None:
        return value.strip() if value else None


class VendorStockSale(BaseModel):
    quantity: int = Field(ge=1, le=1_000_000)
    request_id: UUID


def image_bytes(value: str) -> bytes:
    if len(value) > 7_000_100:
        raise HTTPException(422, "Image must be no larger than 5 MB")
    try:
        encoded = value.split(",", 1)[1] if value.startswith("data:") else value
        data = base64.b64decode(encoded, validate=True)
        if len(data) > MAX_IMAGE_BYTES:
            raise HTTPException(422, "Image must be no larger than 5 MB")
        with Image.open(io.BytesIO(data)) as image:
            if image.format not in ("JPEG", "PNG", "WEBP"):
                raise HTTPException(422, "Use a JPEG, PNG or WebP image")
            if image.width * image.height > 25_000_000:
                raise HTTPException(422, "Image dimensions are too large")
            image.verify()
        return compress_image(data)
    except (ValueError, IndexError, binascii.Error, UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
        raise HTTPException(422, "Invalid image") from exc


def upload_image(bucket: str, path: str, data: bytes) -> None:
    get_supabase().storage.from_(bucket).upload(path, data, {"content-type": "image/jpeg"})


def delete_images(bucket: str, paths: list[str]) -> None:
    if not paths:
        return
    try:
        get_supabase().storage.from_(bucket).remove(paths)
    except Exception:
        logger.exception("Could not clean up uploaded vendor images in %s", bucket)


def visit_summary(vendor_id: str) -> dict:
    db = get_supabase()
    rows = db.rpc("vendor_visit_summary", {"p_vendor_id": vendor_id}).execute().data or []
    total = db.table("vendor_store_visits").select("vendor_id", count="exact").eq("vendor_id", vendor_id).limit(1).execute().count
    if total is None:
        raise RuntimeError("Could not count vendor store visits")
    counts = {row["day"]: int(row["visits"]) for row in rows}
    today = datetime.now(timezone.utc).date()
    return {
        "total": total,
        "daily": [{"date": (today - timedelta(days=i)).isoformat(), "visits": counts.get((today - timedelta(days=i)).isoformat(), 0)} for i in reversed(range(30))],
    }


@router.post("/admin/vendors", status_code=201, dependencies=[Depends(get_current_admin)])
def create_vendor(payload: VendorCreate):
    supabase = get_supabase()
    if supabase.table("vendors").select("id").eq("username", payload.username).limit(1).execute().data:
        raise HTTPException(409, "That username is already in use")
    vendor_id = str(uuid4())
    path = f"{vendor_id}/logo.jpg"
    data = image_bytes(payload.logo)
    upload_image("vendor-logos", path, data)
    try:
        url = supabase.storage.from_("vendor-logos").get_public_url(path).rstrip("?")
        result = supabase.table("vendors").insert({
            "id": vendor_id, "username": payload.username, "password_hash": hash_password(payload.password),
            "store_name": payload.store_name, "description": payload.description, "logo_url": url,
            "categories": list(dict.fromkeys(payload.categories)),
        }).execute()
    except Exception:
        logger.exception("Vendor creation failed; logo %s may require cleanup", path)
        raise
    if not result.data:
        delete_images("vendor-logos", [path])
        raise HTTPException(500, "Could not create vendor")
    return {"id": vendor_id, "store_name": payload.store_name}


@router.get("/admin/vendors", dependencies=[Depends(get_current_admin)])
def list_admin_vendors():
    db = get_supabase()
    ready = vendor_management_ready(db)
    columns = "id,username,store_name,description,logo_url,categories,is_active,created_at"
    if ready:
        columns += ",is_visible,is_deleting"
    rows = db.table("vendors").select(columns).order("created_at", desc=True).execute().data or []
    deletions = db.table("vendor_deletions").select("vendor_id,last_error").execute().data or [] if ready else []
    errors = {row["vendor_id"]: row["last_error"] for row in deletions}
    return [{
        "is_visible": True, "is_deleting": False, **row, "management_available": ready,
        "deletion_error": errors.get(row["id"]), "visits": visit_summary(row["id"]),
    } for row in rows]


@router.put("/admin/vendors/{vendor_id}/visibility", dependencies=[Depends(get_current_admin)])
def set_vendor_visibility(vendor_id: UUID, payload: StoreVisibility):
    if not vendor_management_ready(get_supabase()):
        raise HTTPException(503, "Store controls require database migration 039.")
    try:
        result = get_supabase().rpc("set_vendor_store_visibility", {
            "p_vendor_id": str(vendor_id), "p_visible": payload.visible,
        }).execute().data
    except APIError as exc:
        if "vendor_deletion_in_progress" in str(exc):
            raise HTTPException(409, "This store is being deleted and cannot be shown.") from exc
        raise
    if result is not True:
        raise HTTPException(404, "Store not found")
    invalidate_catalog()
    return {"visible": payload.visible}


@router.delete("/admin/vendors/{vendor_id}", dependencies=[Depends(get_current_admin)])
def delete_admin_vendor(vendor_id: UUID):
    if not vendor_management_ready(get_supabase()):
        raise HTTPException(503, "Store deletion requires database migration 039.")
    try:
        status = delete_vendor(vendor_id)
    except APIError as exc:
        message = str(exc)
        if "vendor_not_found" in message:
            raise HTTPException(404, "Store not found") from exc
        if "vendor_has_ongoing_orders" in message:
            raise HTTPException(409, "Complete or cancel this store's ongoing orders and resolve requested returns before deleting it.") from exc
        if "vendor_has_unfinished_stock_work" in message:
            raise HTTPException(409, "This store has active carts or unfinished stock synchronization. Resolve these before deleting it.") from exc
        if "vendor_deletion_waiting" in message:
            return JSONResponse(status_code=202, content={"status": "waiting"})
        if "vendor_deletion_busy" in message:
            return JSONResponse(status_code=202, content={"status": "processing"})
        raise
    except Exception as exc:
        logger.exception("Could not delete vendor %s", vendor_id)
        raise HTTPException(503, "Deletion could not be completed. The store remains hidden and will be retried; check the server logs.") from exc
    if status == "waiting":
        return JSONResponse(status_code=202, content={"status": status})
    return {"status": status}


@router.get("/admin/vendor-requests", dependencies=[Depends(get_current_admin)])
def list_product_requests(
    response: Response,
    status: Literal["pending", "approved", "rejected", "changes_requested", "all"] = "pending",
    page: int = Query(default=1, ge=1),
):
    response.headers["Cache-Control"] = "no-store"
    query = get_supabase().table("vendor_product_requests").select(
        "id,name,category,status,created_at,vendors(store_name)", count="exact"
    )
    if status != "all":
        query = query.eq("status", status)
    page_size = 20
    result = query.order("created_at", desc=True).order("id", desc=True).range((page - 1) * page_size, page * page_size - 1).execute()
    if result.count is None:
        raise HTTPException(503, "Could not count product requests")
    return {"items": result.data or [], "total": result.count, "page": page, "page_size": page_size}


@router.get("/admin/vendor-stock-issues", dependencies=[Depends(get_current_admin)])
def list_vendor_stock_issues(response: Response):
    response.headers["Cache-Control"] = "no-store"
    settings = get_settings()
    if not settings.creator_vendor_stock_operations_enabled or not settings.creator_vendor_product_sync_enabled:
        return {"enabled": False, "operations": [], "restocks": [], "invoices": []}
    db = get_supabase()
    operations = db.table("vendor_stock_operations").select(
        "id,product_id,creator_record_id,previous_stock,desired_stock,status,last_error,attempts,updated_at,"
        "products(name,creator_request_id)"
    ).neq("status", "completed").order("updated_at", desc=True).limit(100).execute().data or []
    restocks = db.table("vendor_order_restock_jobs").select(
        "order_item_id,status,last_error,attempts,updated_at,order_items(order_id,product_name)"
    ).neq("status", "completed").order("updated_at", desc=True).limit(100).execute().data or []
    invoice_jobs = db.rpc("list_pending_vendor_invoice_jobs").execute().data or []
    invoices = [{key: row.get(key) for key in ("order_id", "last_error", "attempts", "updated_at")} for row in invoice_jobs]
    return {"enabled": True, "operations": operations, "restocks": restocks, "invoices": invoices}


@router.post("/admin/vendor-stock-issues/{operation_id}/retry", dependencies=[Depends(get_current_admin)])
def retry_vendor_stock_conflict(operation_id: UUID):
    settings = get_settings()
    if not settings.creator_vendor_stock_operations_enabled or not settings.creator_vendor_product_sync_enabled:
        raise HTTPException(503, "Vendor stock updates are not available yet")
    result = get_supabase().table("vendor_stock_operations").update({
        "status": "pending", "last_error": None,
        "next_attempt_at": datetime.now(timezone.utc).isoformat(),
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }).eq("id", str(operation_id)).eq("status", "conflict").execute()
    if not result.data:
        raise HTTPException(409, "Stock conflict was not found or has already changed")
    return {"status": "pending"}


@router.get("/admin/vendor-requests/{request_id}", dependencies=[Depends(get_current_admin)])
def get_product_request(request_id: UUID, response: Response):
    response.headers["Cache-Control"] = "no-store"
    db = get_supabase()
    result = db.table("vendor_product_requests").select(
        "id,vendor_id,name,description,category,material,cost_price,selling_price,"
        "variants,image_paths,status,rejection_reason,created_at,updated_at,vendors(store_name)"
    ).eq("id", str(request_id)).limit(1).execute()
    if not result.data:
        raise HTTPException(404, "Product request not found")
    row = result.data[0]
    signed = {
        path: db.storage.from_("vendor-requests").create_signed_url(path, 900)["signedURL"]
        for path in row.pop("image_paths")
    }
    images = list(signed.values())
    for variant in row.get("variants", []):
        image_path = variant.pop("image_path", None)
        variant["image_url"] = signed.get(image_path) if image_path else None
    jobs = []
    if row["status"] == "approved":
        jobs = db.table("vendor_creator_stock_jobs").select(
            "variant_index,status,last_error"
        ).eq("request_id", str(request_id)).order("variant_index").execute().data or []
    return {**row, "image_urls": images, "creator_stock_jobs": jobs}


@router.post("/admin/vendor-requests/{request_id}/review", dependencies=[Depends(get_current_admin)])
def review_product_request(request_id: UUID, payload: ProductReview):
    if payload.decision == "rejected" and not payload.reason:
        raise HTTPException(422, "A rejection reason is required")
    if payload.decision == "approved" and payload.reason:
        raise HTTPException(422, "A rejection reason is only allowed when rejecting")
    if payload.decision == "approved":
        settings = get_settings()
        if not settings.zoho_creator_vendor_stock_sync_enabled or not all((
            settings.zoho_client_id, settings.zoho_client_secret, settings.zoho_refresh_token,
            settings.zoho_creator_owner, settings.zoho_creator_app,
        )):
            raise HTTPException(503, "Creator stock transfer is not configured. Contact an administrator.")
        db = get_supabase()
        rows = db.table("vendor_product_requests").select("variants,status").eq(
            "id", str(request_id)
        ).limit(1).execute().data or []
        if not rows or rows[0]["status"] != "pending":
            raise HTTPException(409, "Request not found or already reviewed. Refresh and try again.")
        if any(not variant.get("image_path") for variant in rows[0]["variants"]):
            raise HTTPException(422, "Each variant needs its own photo before approval. Ask the vendor to submit a new request.")
        result = db.rpc("approve_vendor_request_for_creator", {"p_request_id": str(request_id)}).execute()
        if result.data is not True:
            raise HTTPException(409, "Request not found or already reviewed. Refresh and try again.")
        return {"id": str(request_id), "status": "approved"}
    result = (
        get_supabase().table("vendor_product_requests")
        .update({
            "status": payload.decision,
            "rejection_reason": payload.reason if payload.decision == "rejected" else None,
            "updated_at": datetime.now(timezone.utc).isoformat(),
        })
        .eq("id", str(request_id)).eq("status", "pending").execute()
    )
    if not result.data:
        raise HTTPException(409, "Request not found or already reviewed. Refresh and try again.")
    return {"id": str(request_id), "status": payload.decision}


@router.post("/vendor/login")
def vendor_login(payload: VendorLogin):
    username = payload.username.strip().lower()
    if not re.fullmatch(r"[a-z0-9._-]{3,40}", username) or len(payload.password.encode("utf-8")) > 72:
        raise HTTPException(401, "Incorrect username or password")
    supabase = get_supabase()
    allowed = supabase.rpc("vendor_login_attempt", {"p_username": username}).execute().data
    if allowed is not True:
        raise HTTPException(429, "Too many sign-in attempts. Try again in 15 minutes.")
    rows = supabase.table("vendors").select("id,password_hash,is_active").eq("username", username).limit(1).execute().data or []
    if not rows or not rows[0]["is_active"] or not verify_password(payload.password, rows[0]["password_hash"]):
        raise HTTPException(401, "Incorrect username or password")
    supabase.table("vendor_login_attempts").delete().eq("username", username).execute()
    return {"access_token": create_vendor_token(rows[0]["id"])}


@router.get("/vendor/dashboard")
def vendor_dashboard(vendor: dict = Depends(get_current_vendor)):
    db = get_supabase()
    vendor_id = vendor["id"]
    requests = db.table("vendor_product_requests").select("id,name,status,rejection_reason,created_at").eq("vendor_id", vendor_id).order("created_at", desc=True).execute().data or []
    product_query = db.table("products").select("id,name,slug,price,stock_quantity,image_url").eq("vendor_id", vendor_id)
    product_query = product_query.or_("is_active.eq.true,vendor_hidden_active.eq.true") if vendor_management_ready(db) else product_query.eq("is_active", True)
    products = product_query.order("created_at", desc=True).execute().data or []
    orders = db.table("order_items").select("id,order_id,product_name,quantity,price,return_status,orders(status,created_at)").eq("vendor_id", vendor_id).order("order_id", desc=True).execute().data or []
    return {"vendor": vendor, "requests": requests, "products": products, "orders": orders, "visits": visit_summary(vendor_id)}


@router.post("/vendor/products/{product_id}/stock-sale")
def record_vendor_stock_sale(product_id: UUID, payload: VendorStockSale, vendor: dict = Depends(get_current_vendor)):
    settings = get_settings()
    if not settings.creator_vendor_stock_operations_enabled or not settings.creator_vendor_product_sync_enabled:
        raise HTTPException(503, "Vendor stock updates are not available yet")
    db = get_supabase()
    try:
        operation = db.rpc("adjust_vendor_stock", {
            "p_product_id": str(product_id), "p_vendor_id": str(vendor["id"]),
            "p_delta": -payload.quantity, "p_source_key": f"vendor-sale:{vendor['id']}:{payload.request_id}",
        }).execute().data
    except APIError as exc:
        message = str(exc)
        if "vendor_product_not_found" in message:
            raise HTTPException(404, "Vendor product not found") from exc
        if "insufficient_stock" in message:
            raise HTTPException(409, "There is not enough available stock") from exc
        if "vendor_stock_sync_in_progress" in message:
            raise HTTPException(409, "Stock is being synchronized. Please wait and try again") from exc
        if "vendor_stock_idempotency_mismatch" in message:
            raise HTTPException(409, "This stock update request was already used for a different change") from exc
        raise
    if not operation:
        raise HTTPException(503, "Could not record this stock update")
    invalidate_catalog()
    status = process_vendor_stock_operation(str(operation))
    if status == "conflict":
        raise HTTPException(409, "Stock requires staff review before it can be updated")
    if status != "completed":
        return JSONResponse(status_code=202, content={"status": "pending", "operation_id": str(operation)})
    return {"status": "completed", "operation_id": str(operation)}


@router.post("/vendor/requests", status_code=201)
def create_product_request(payload: ProductRequest, vendor: dict = Depends(get_current_vendor)):
    if payload.category not in vendor["categories"]:
        raise HTTPException(422, "Choose one of your store categories")
    encoded_images = [variant.image.split(",", 1)[-1] for variant in payload.variants]
    total_bytes = sum(len(image) * 3 // 4 - (len(image) - len(image.rstrip("="))) for image in encoded_images)
    if total_bytes > MAX_REQUEST_IMAGE_BYTES:
        raise HTTPException(422, "Variant photos must total no more than 25 MB")
    images = [image_bytes(variant.image) for variant in payload.variants]
    request_id = str(uuid4())
    paths: list[str] = []
    db = get_supabase()
    guarded = vendor_management_ready(db)
    if guarded and db.rpc("begin_vendor_request_upload", {
        "p_vendor_id": str(vendor["id"]), "p_request_id": request_id,
    }).execute().data is not True:
        raise HTTPException(409, "This store is no longer accepting product requests.")
    release_guard = True
    insert_attempted = False
    try:
        for index, image in enumerate(images):
            path = f"{vendor['id']}/{request_id}/{index}.jpg"
            paths.append(path)
            upload_image("vendor-requests", path, image)
        insert_attempted = True
        result = db.table("vendor_product_requests").insert({
            "id": request_id, "vendor_id": vendor["id"], "name": payload.name,
            "description": payload.description, "category": payload.category, "material": payload.material,
            "cost_price": str(payload.cost_price), "selling_price": str(payload.selling_price),
            "variants": [
                {**variant.model_dump(exclude={"image"}), "image_path": path}
                for variant, path in zip(payload.variants, paths)
            ],
            "image_paths": paths,
        }).execute()
        if not result.data:
            raise HTTPException(500, "Could not submit product request")
    except Exception:
        logger.exception("Product request %s failed", request_id)
        if insert_attempted:
            release_guard = False
            logger.error("Product request %s may have been saved; retaining its upload guard for review", request_id)
        elif paths:
            try:
                db.storage.from_("vendor-requests").remove(paths)
            except Exception:
                release_guard = False
                logger.exception("Could not clean up product request %s images", request_id)
        raise
    finally:
        if guarded and release_guard:
            try:
                released = db.rpc("finish_vendor_request_upload", {
                    "p_vendor_id": str(vendor["id"]), "p_request_id": request_id,
                }).execute().data
                if released is not True:
                    logger.error("Could not release upload guard for product request %s", request_id)
            except Exception:
                logger.exception("Could not release upload guard for product request %s", request_id)
    return {"id": request_id, "status": "pending"}


@router.get("/stores")
def public_stores():
    db = get_supabase()
    query = db.table("vendors").select("id,store_name,description,logo_url,categories").eq("is_active", True)
    if vendor_management_ready(db):
        query = query.eq("is_visible", True)
    return query.order("store_name").execute().data or []


@router.get("/stores/{vendor_id}")
def public_store(vendor_id: UUID):
    db = get_supabase()
    query = db.table("vendors").select("id,store_name,description,logo_url,categories").eq("id", str(vendor_id)).eq("is_active", True)
    if vendor_management_ready(db):
        query = query.eq("is_visible", True)
    rows = query.limit(1).execute().data or []
    if not rows:
        raise HTTPException(404, "Store not found")
    products = db.table("products").select("id,name,slug,price,image_url,stock_quantity,creator_request_id").eq("vendor_id", str(vendor_id)).eq("is_active", True).eq("is_primary_variant", True).order("created_at", desc=True).execute().data or []
    if products:
        siblings = vendor_review_products(db, str(vendor_id))
        groups = {}
        for product in products:
            key = f"request:{product['creator_request_id']}" if product.get("creator_request_id") else f"product:{product['id']}"
            groups.setdefault(key, []).append(product["id"])
        for sibling in siblings:
            key = f"request:{sibling['creator_request_id']}" if sibling.get("creator_request_id") else f"product:{sibling['id']}"
            if key in groups and sibling["id"] not in groups[key]:
                groups[key].append(sibling["id"])
        summaries = review_summaries(db, groups)
        for product in products:
            request_id = product.pop("creator_request_id", None)
            key = f"request:{request_id}" if request_id else f"product:{product['id']}"
            product["review_summary"] = summaries[key]
    return {"store": rows[0], "products": products}


@router.post("/stores/{vendor_id}/visits", status_code=202)
def record_store_visit(vendor_id: UUID, payload: StoreVisit):
    db = get_supabase()
    query = db.table("vendors").select("id").eq("id", str(vendor_id)).eq("is_active", True)
    if vendor_management_ready(db):
        query = query.eq("is_visible", True)
    found = query.limit(1).execute().data
    if not found:
        raise HTTPException(404, "Store not found")
    db.table("vendor_store_visits").upsert({"vendor_id": str(vendor_id), "session_id": str(payload.session_id)}, on_conflict="vendor_id,session_id", ignore_duplicates=True).execute()
    return {"recorded": True}
