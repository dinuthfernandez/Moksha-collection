import asyncio
import json
import logging
import re
import threading
import time
from datetime import datetime, timedelta, timezone
from concurrent.futures import ThreadPoolExecutor
from typing import Any
from urllib import parse, request
from urllib.error import HTTPError
from uuid import uuid4

from ..config import get_settings
from ..database import get_supabase
from .cache import invalidate_catalog
from .product_images import store_product_image
from .product_visibility import is_storefront_product

logger = logging.getLogger(__name__)

_progress_callback: Any = None
_automatic_next_check: datetime | None = None
_automatic_checking = False
_AUTOMATIC_HEARTBEAT_SECONDS = 15
_AUTOMATIC_HEARTBEAT_TIMEOUT_SECONDS = 60


def set_progress_callback(callback: Any) -> None:
    """Registers a callable(percent, message) that sync steps report to (used by the super admin panel)."""
    global _progress_callback
    _progress_callback = callback


def _report(percent: float, message: str) -> None:
    if _progress_callback:
        try:
            _progress_callback(percent, message)
        except Exception:
            pass


_ZOHO_RETRIES = 8
_ZOHO_RETRY_STATUSES = {429, 500, 502, 503, 504}
_LIGHT_SYNC_FIELDS = ("name", "description", "zoho_sku", "stock_quantity", "category_slug", "subcategory_name", "subcategory_slug")
_WRITE_WORKERS = 6

WEBSITE_CONTACT_NAME = "Online Customer"
_ADJUSTMENT_DEFAULTS_TTL_SECONDS = 300
_adjustment_defaults_lock = threading.Lock()
_adjustment_defaults_by_org: dict[str, tuple[float, dict[str, str]]] = {}


def build_online_customer_contact_name(customer_name: str) -> str:
    first_name = (customer_name or "").strip().split(" ")[0] or "Guest"
    return f"{WEBSITE_CONTACT_NAME} ({first_name})"


class ZohoInventoryClient:
    """Small Zoho Inventory client that refreshes the OAuth token once and reuses it."""

    def __init__(self, client_id: str, client_secret: str, refresh_token: str, organization_id: str):
        self.client_id = client_id
        self.client_secret = client_secret
        self.refresh_token = refresh_token
        self.organization_id = organization_id
        self.access_token: str | None = None
        self.token_expires_at = 0.0

    def _refresh_access_token(self) -> str:
        payload = parse.urlencode(
            {
                "grant_type": "refresh_token",
                "client_id": self.client_id,
                "client_secret": self.client_secret,
                "refresh_token": self.refresh_token,
            }
        ).encode("utf-8")

        req = request.Request(
            "https://accounts.zoho.com/oauth/v2/token",
            data=payload,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            method="POST",
        )

        response_body = ""
        for attempt in range(_ZOHO_RETRIES):
            try:
                with request.urlopen(req, timeout=30) as response:
                    response_body = response.read().decode("utf-8")
                break
            except Exception as exc:  # pragma: no cover - surfaced to caller
                if attempt == _ZOHO_RETRIES - 1:
                    raise RuntimeError(f"Zoho token refresh failed: {exc}") from exc
                time.sleep(2 ** (attempt + 1))

        data = json.loads(response_body)
        access_token = data.get("access_token")
        if not access_token:
            raise RuntimeError(f"Zoho token response missing access_token: {response_body}")

        self.access_token = access_token
        expires_in = int(data.get("expires_in", 3600))
        self.token_expires_at = time.time() + max(expires_in - 30, 30)
        return access_token

    def get_access_token(self) -> str:
        if not self.access_token or time.time() >= self.token_expires_at:
            return self._refresh_access_token()
        return self.access_token

    def _request_json(
        self,
        path: str,
        params: dict[str, Any] | None = None,
        method: str = "GET",
        json_body: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        token = self.get_access_token()
        headers = {
            "Authorization": f"Zoho-oauthtoken {token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

        base_url = "https://www.zohoapis.com/inventory/v1"
        url = path if path.startswith("http") else f"{base_url}{path}"
        if params:
            url = f"{url}?{parse.urlencode(params, doseq=True)}"

        data = json.dumps(json_body).encode("utf-8") if json_body is not None else None
        req = request.Request(url, data=data, headers=headers, method=method)
        # Only reads are retried; retrying a write could create duplicate invoices/adjustments.
        attempts = _ZOHO_RETRIES if method == "GET" else 1
        body = ""
        for attempt in range(attempts):
            delay = min(30, 2 ** (attempt + 1))
            try:
                with request.urlopen(req, timeout=60) as response:
                    body = response.read().decode("utf-8")
                break
            except HTTPError as exc:  # pragma: no cover - surfaced to caller
                if exc.code in _ZOHO_RETRY_STATUSES and attempt < attempts - 1:
                    time.sleep(delay)
                    continue
                error_body = exc.read().decode("utf-8") if exc.fp else ""
                raise RuntimeError(f"Zoho API request failed for {path}: {exc} — {error_body[:500]}") from exc
            except Exception as exc:  # pragma: no cover - surfaced to caller
                if attempt < attempts - 1:
                    time.sleep(delay)
                    continue
                raise RuntimeError(f"Zoho API request failed for {path}: {exc}") from exc

        if not body:
            return {}

        try:
            return json.loads(body)
        except json.JSONDecodeError as exc:
            raise RuntimeError(f"Invalid Zoho API JSON for {path}: {body[:500]}") from exc

    def fetch_all_items(self) -> list[dict[str, Any]]:
        """Fetches the full inventory in paginated batches. This is the single hourly inventory sync."""
        page = 1
        page_size = 200
        items: list[dict[str, Any]] = []
        seen_ids: set[str] = set()

        while True:
            result = self._request_json(
                "/items",
                {
                    "organization_id": self.organization_id,
                    "page": page,
                    "per_page": page_size,
                    "filter_by": "Status.All",
                },
            )

            batch = result.get("items") or result.get("data") or []
            if not batch:
                break

            for entry in batch:
                entry_id = str(entry.get("item_id") or "")
                if entry_id and entry_id in seen_ids:
                    continue
                seen_ids.add(entry_id)
                items.append(entry)

            _report(min(20.0, 2.0 + page * 1.5), f"Fetched {len(items)} items from Zoho (page {page})")
            has_more = (result.get("page_context") or {}).get("has_more_page")
            if has_more is False or (has_more is None and len(batch) < page_size):
                break

            page += 1

        return items

    def fetch_item(self, zoho_item_id: str) -> dict[str, Any] | None:
        """Fetches one item's full detail. Returns None only when Zoho confirms it no longer exists."""
        try:
            result = self._request_json(f"/items/{zoho_item_id}", {"organization_id": self.organization_id})
        except RuntimeError as exc:
            if "HTTP Error 404" in str(exc):
                return None
            raise
        return result.get("item") or None

    def download_item_image(self, zoho_item_id: str) -> bytes | None:
        """Downloads the raw image attached to a Zoho item, or None if it has none."""
        url = (
            f"https://www.zohoapis.com/inventory/v1/items/{zoho_item_id}/image"
            f"?{parse.urlencode({'organization_id': self.organization_id})}"
        )
        req = request.Request(
            url, headers={"Authorization": f"Zoho-oauthtoken {self.get_access_token()}"}, method="GET"
        )
        try:
            with request.urlopen(req, timeout=60) as response:
                data = response.read()
        except HTTPError as exc:
            if exc.code in (400, 404):
                return None
            raise RuntimeError(f"Zoho image download failed for {zoho_item_id}: {exc}") from exc
        return data or None

    def validate_connection(self) -> None:
        result = self._request_json(
            "/items",
            {"organization_id": self.organization_id, "page": 1, "per_page": 1},
        )
        if result.get("code") not in (0, "0"):
            raise RuntimeError("Zoho Inventory connection check failed")

    def adjust_stock(self, zoho_item_id: str, delta_quantity: int) -> None:
        """Create a Zoho Inventory quantity adjustment for a website stock change."""
        if not zoho_item_id or not delta_quantity:
            return

        defaults = self._get_inventory_adjustment_defaults()
        item = self._request_json(
            f"/items/{zoho_item_id}",
            {"organization_id": self.organization_id},
        ).get("item") or {}
        line_item = {
            "item_id": zoho_item_id,
            "name": item.get("name") or item.get("item_name") or "Website product",
            "quantity_adjusted": delta_quantity,
            "adjustment_account_id": defaults["adjustment_account_id"],
        }
        if item.get("unit"):
            line_item["unit"] = item["unit"]

        result = self._request_json(
            "/inventoryadjustments",
            {"organization_id": self.organization_id},
            method="POST",
            json_body={
                "date": datetime.now(timezone.utc).date().isoformat(),
                "reason": defaults["reason"],
                "reason_id": defaults["reason_id"],
                "adjustment_type": "quantity",
                "adjustment_account_id": defaults["adjustment_account_id"],
                "description": "Website cart stock reservation or release",
                "reference_number": f"WEB-{uuid4().hex[:16].upper()}",
                "line_items": [line_item],
            },
        )
        if result.get("code") not in (0, "0") or not result.get("inventory_adjustment"):
            raise RuntimeError(f"Zoho inventory adjustment failed: {result.get('message', 'unknown error')}")

    def _get_inventory_adjustment_defaults(self) -> dict[str, str]:
        now = time.monotonic()
        with _adjustment_defaults_lock:
            cached = _adjustment_defaults_by_org.get(self.organization_id)
            if cached and now - cached[0] < _ADJUSTMENT_DEFAULTS_TTL_SECONDS:
                return cached[1]

            summaries = self._request_json(
                "/inventoryadjustments",
                {"organization_id": self.organization_id, "page": 1, "per_page": 1},
            ).get("inventory_adjustments") or []
            if not summaries or not summaries[0].get("inventory_adjustment_id"):
                raise RuntimeError("Zoho has no previous inventory adjustment to supply its adjustment reason and account")

            adjustment = self._request_json(
                f"/inventoryadjustments/{summaries[0]['inventory_adjustment_id']}",
                {"organization_id": self.organization_id},
            ).get("inventory_adjustment") or {}
            line_items = adjustment.get("line_items") or []
            adjustment_account_id = adjustment.get("adjustment_account_id") or (
                line_items[0].get("adjustment_account_id") if line_items else None
            )
            reason_id = adjustment.get("reason_id")
            reason = adjustment.get("reason")
            if not adjustment_account_id or not reason_id or not reason:
                raise RuntimeError("Zoho's previous inventory adjustment is missing its reason or adjustment account")

            defaults = {
                "adjustment_account_id": str(adjustment_account_id),
                "reason_id": str(reason_id),
                "reason": str(reason),
            }
            _adjustment_defaults_by_org[self.organization_id] = (now, defaults)
            return defaults

    def find_contact_id_by_name(self, contact_name: str) -> str | None:
        """Looks up an existing Zoho contact by its exact display name."""
        result = self._request_json(
            "/contacts",
            {"organization_id": self.organization_id, "contact_name": contact_name},
        )
        contacts = result.get("contacts") or []
        for contact in contacts:
            if contact.get("contact_name") == contact_name:
                return str(contact.get("contact_id"))
        return None

    def create_contact(self, contact_name: str) -> str:
        """Creates a Zoho contact with the given display name."""
        result = self._request_json(
            "/contacts",
            {"organization_id": self.organization_id},
            method="POST",
            json_body={"contact_name": contact_name, "contact_type": "customer"},
        )
        contact = result.get("contact") or {}
        contact_id = contact.get("contact_id")
        if not contact_id:
            raise RuntimeError(f"Zoho contact creation did not return a contact_id: {result}")
        return str(contact_id)

    def get_or_create_contact_id(self, contact_name: str) -> str:
        return self.find_contact_id_by_name(contact_name) or self.create_contact(contact_name)

    def get_or_create_vendor_invoice_contact_id(self, contact_name: str, order_id: str) -> str:
        def find(name: str) -> dict[str, Any] | None:
            result = self._request_json("/contacts", {
                "organization_id": self.organization_id, "contact_name": name,
            })
            contacts = result.get("contacts")
            if not isinstance(contacts, list):
                raise RuntimeError("Zoho returned an invalid contact search result")
            matches = [contact for contact in contacts if contact.get("contact_name") == name]
            if len(matches) > 1:
                raise RuntimeError("Multiple matching Zoho customer contacts require review")
            return matches[0] if matches else None

        contact = find(contact_name)
        if contact is None:
            return self.create_contact(contact_name)
        if contact.get("status") == "inactive":
            contact_name = f"Website Order {order_id}"
            contact = find(contact_name)
            if contact is None:
                return self.create_contact(contact_name)
        if contact.get("status") != "active" or not contact.get("contact_id"):
            raise RuntimeError("Zoho customer contact is not active or has no ID")
        return str(contact["contact_id"])

    def void_invoice(self, invoice_id: str) -> None:
        self._request_json(
            f"/invoices/{invoice_id}/status/void",
            {"organization_id": self.organization_id},
            method="POST",
        )

    def email_invoice(self, invoice_id: str, recipient: str) -> None:
        if not recipient.strip():
            raise ValueError("An invoice recipient email is required")
        result = self._request_json(
            f"/invoices/{invoice_id}/email",
            {"organization_id": self.organization_id, "send_attachment": "true"},
            method="POST",
            json_body={"to_mail_ids": [recipient.strip()]},
        )
        if result.get("code") != 0:
            raise RuntimeError(f"Zoho did not confirm invoice email delivery: {result.get('message', 'unknown error')}")

    def find_invoice_by_number(self, invoice_number: str) -> dict[str, Any] | None:
        result = self._request_json("/invoices", {
            "organization_id": self.organization_id, "invoice_number": invoice_number, "filter_by": "Status.All",
        })
        invoices = result.get("invoices")
        if not isinstance(invoices, list):
            raise RuntimeError("Zoho returned an invalid invoice search result")
        matching = [invoice for invoice in invoices if invoice.get("invoice_number") == invoice_number]
        if len(matching) > 1:
            raise RuntimeError("Zoho returned duplicate invoice numbers")
        return matching[0] if matching else None

    def fetch_invoice(self, invoice_id: str) -> dict[str, Any]:
        result = self._request_json(f"/invoices/{invoice_id}", {"organization_id": self.organization_id})
        invoice = result.get("invoice")
        if not isinstance(invoice, dict) or str(invoice.get("invoice_id") or "") != invoice_id:
            raise RuntimeError("Zoho returned an invalid invoice")
        return invoice

    def _get_or_create_delivery_item_id(self) -> str:
        name = "Delivery Charge"
        found = self._request_json("/items", {"organization_id": self.organization_id, "name": name}).get("items") or []
        for entry in found:
            if str(entry.get("name", "")).strip().lower() == name.lower() and entry.get("item_id"):
                return str(entry["item_id"])
        created = self._request_json(
            "/items",
            {"organization_id": self.organization_id},
            method="POST",
            json_body={"name": name, "sku": "DELIVERY", "rate": 0, "product_type": "service", "item_type": "sales"},
        ).get("item")
        if not created or not created.get("item_id"):
            raise RuntimeError("Could not create the Delivery Charge item in Zoho")
        return str(created["item_id"])

    def get_or_create_vendor_invoice_item_id(self) -> str:
        name, sku = "Moksha Vendor Product", "MOKSHA-VENDOR-SERVICE"

        def find() -> str | None:
            result = self._request_json("/items", {"organization_id": self.organization_id, "name": name})
            items = result.get("items")
            if not isinstance(items, list):
                raise RuntimeError("Zoho returned an invalid vendor service item search")
            matches = [item for item in items if str(item.get("name") or "").strip().lower() == name.lower()]
            if len(matches) > 1:
                raise RuntimeError("Multiple vendor invoice service items need review")
            if not matches:
                return None
            item_id = str(matches[0].get("item_id") or "")
            item = self.fetch_item(item_id) if item_id else None
            if not item or item.get("sku") != sku or item.get("product_type") != "service" or item.get("status") != "active":
                raise RuntimeError("Existing vendor invoice item is not the expected active service")
            return item_id

        existing = find()
        if existing:
            return existing
        try:
            created = self._request_json("/items", {"organization_id": self.organization_id}, method="POST",
                json_body={"name": name, "sku": sku, "rate": 0, "product_type": "service", "item_type": "sales"})
        except RuntimeError:
            existing = find()
            if existing:
                return existing
            raise
        item = created.get("item")
        item_id = str(item.get("item_id") or "") if isinstance(item, dict) else ""
        verified = self.fetch_item(item_id) if item_id else None
        if not verified or verified.get("sku") != sku or verified.get("product_type") != "service" or verified.get("status") != "active":
            raise RuntimeError("Could not verify the vendor invoice service item")
        return item_id

    def create_invoice(
        self,
        contact_id: str,
        line_items: list[dict[str, Any]],
        customer_name: str,
        phone: str,
        email: str | None,
        address: str | None,
        city: str | None,
        notes: str | None,
        shipping_charge: float = 0,
        invoice_number: str | None = None,
    ) -> dict[str, Any]:
        """Creates a detailed Zoho Inventory invoice for a real website order, with one line
        item per ordered product (referencing the Zoho item_id, quantity and rate)."""
        notes_parts = [f"Website order for {customer_name} (phone: {phone})"]
        if email:
            notes_parts.append(f"Email: {email}")
        if address:
            notes_parts.append(f"Address: {address}")
        if city:
            notes_parts.append(f"City: {city}")
        if notes:
            notes_parts.append(f"Notes: {notes}")

        invoice_lines = list(line_items)
        if shipping_charge and shipping_charge > 0:
            # VAT-registered orgs reject the shipping_charge field, so delivery is a service line item.
            invoice_lines.append(
                {
                    "item_id": self._get_or_create_delivery_item_id(),
                    "quantity": 1,
                    "rate": round(float(shipping_charge), 3),
                }
            )

        payload = {
            "customer_id": contact_id,
            "line_items": invoice_lines,
            "notes": " | ".join(notes_parts),
        }
        params: dict[str, Any] = {"organization_id": self.organization_id}
        if invoice_number:
            payload["invoice_number"] = invoice_number
            params["ignore_auto_number_generation"] = "true"
        result = self._request_json(
            "/invoices",
            params,
            method="POST",
            json_body=payload,
        )
        invoice = result.get("invoice")
        if not invoice:
            raise RuntimeError(f"Zoho invoice creation failed: {result}")
        return invoice


def validate_zoho_inventory_connection() -> None:
    settings = get_settings()
    if not all(
        [
            settings.zoho_client_id,
            settings.zoho_client_secret,
            settings.zoho_refresh_token,
            settings.zoho_organization_id,
        ]
    ):
        raise RuntimeError("Zoho Inventory credentials are not configured")

    client = ZohoInventoryClient(
        client_id=settings.zoho_client_id,
        client_secret=settings.zoho_client_secret,
        refresh_token=settings.zoho_refresh_token,
        organization_id=settings.zoho_organization_id,
    )
    client.validate_connection()


def validate_vendor_invoice_item() -> str:
    settings = get_settings()
    client = ZohoInventoryClient(
        client_id=settings.zoho_client_id,
        client_secret=settings.zoho_client_secret,
        refresh_token=settings.zoho_refresh_token,
        organization_id=settings.zoho_organization_id,
    )
    if not settings.zoho_vendor_invoice_item_id:
        return client.get_or_create_vendor_invoice_item_id()
    item = client.fetch_item(settings.zoho_vendor_invoice_item_id)
    if not item or item.get("product_type") != "service" or item.get("status") != "active":
        raise RuntimeError("Vendor invoice item must be an active Zoho service item")
    return settings.zoho_vendor_invoice_item_id


def _slugify(value: str, fallback: str) -> str:
    safe = "".join(ch.lower() if ch.isalnum() else "-" for ch in value).strip("-")
    safe = "-".join(part for part in safe.split("-") if part)
    return safe or fallback


def _to_float(value: Any) -> float:
    if value is None or value == "":
        return 0.0
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _to_int(value: Any) -> int:
    if value is None or value == "":
        return 0
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _extract_image_url(item: dict[str, Any]) -> str | None:
    for key in ("image_url", "image", "product_image", "item_image"):
        url = item.get(key)
        if isinstance(url, str) and url:
            return url

    media = item.get("media") or item.get("images") or []
    if isinstance(media, list):
        for entry in media:
            if isinstance(entry, dict):
                for key in ("url", "image_url", "download_url"):
                    url = entry.get(key)
                    if isinstance(url, str) and url:
                        return url
    return None


def _extract_sku(item: dict[str, Any]) -> str | None:
    for key in ("sku", "item_code", "product_code", "code"):
        value = item.get(key)
        if value not in (None, ""):
            return str(value)
    return None


def _extract_stock(item: dict[str, Any]) -> int:
    for key in ("stock_on_hand", "available_stock", "actual_available_stock", "quantity", "stock"):
        value = item.get(key)
        if value not in (None, ""):
            return _to_int(value)
    return 0


def _extract_price(item: dict[str, Any]) -> float:
    for key in ("selling_price", "rate", "unit_price", "sales_rate", "price"):
        value = item.get(key)
        if value not in (None, ""):
            return _to_float(value)
    return 0.0


def _extract_name(item: dict[str, Any]) -> str:
    for key in ("name", "item_name", "product_name"):
        value = item.get(key)
        if value not in (None, ""):
            return str(value)
    return "Unnamed Product"


def _extract_description(item: dict[str, Any]) -> str | None:
    # Zoho's "Item Description" is stored on the item group; the item's own description is the
    # Sales Information one, which is intentionally left empty.
    if "_group_description" in item:
        return item["_group_description"] or None
    for key in ("description", "item_description", "product_description"):
        value = item.get(key)
        if value not in (None, ""):
            return str(value)
    return None


def _fetch_group_descriptions(client: "ZohoInventoryClient", group_ids: set[str]) -> dict[str, str]:
    """Item Description per item group. Groups that cannot be fetched are left out of the result."""
    def one(gid: str) -> tuple[str, str | None]:
        try:
            result = client._request_json(f"/itemgroups/{gid}", {"organization_id": client.organization_id})
            return gid, str((result.get("item_group") or {}).get("description") or "")
        except Exception:
            logger.warning("Could not fetch Zoho item group %s", gid)
            return gid, None

    result: dict[str, str] = {}
    total = len(group_ids)
    with ThreadPoolExecutor(max_workers=_WRITE_WORKERS) as pool:
        for done, (gid, desc) in enumerate(pool.map(one, group_ids), 1):
            if desc is not None:
                result[gid] = desc
            if done % 50 == 0 or done == total:
                _report(25 + 25 * done / max(total, 1), f"Descriptions: {done}/{total} item groups")
    return result


def _extract_item_id(item: dict[str, Any]) -> str | None:
    for key in ("item_id", "id", "itemId", "product_id"):
        value = item.get(key)
        if value not in (None, ""):
            return str(value)
    return None


def _truthy_flag(value: str | None) -> bool | None:
    if value is None:
        return None
    return str(value).strip().casefold() in {"true", "1", "yes", "y", "checked"}


def _extract_online_flag(item: dict[str, Any]) -> bool:
    """The custom "Show in website" checkbox (cf_show_in_website). Zoho omits unticked checkboxes, so missing = False."""
    return bool(_truthy_flag(_extract_custom_field(item, "cf_show_in_website", "Show in website")))


def _extract_clearance(item: dict[str, Any]) -> bool:
    for api_name, label in (("cf_clearance_sale", "Clearance Sale"), ("cf_clearance", "Clearance")):
        flag = _truthy_flag(_extract_custom_field(item, api_name, label))
        if flag is not None:
            return flag
    return False


def _is_online_store_enabled(item: dict[str, Any]) -> bool:
    # Shown on the website only when the item is active AND its "Show in website" box is ticked.
    return item.get("status") == "active" and _extract_online_flag(item) and is_storefront_product(_extract_sku(item))


def _extract_brand(item: dict[str, Any]) -> str | None:
    for key in ("brand", "manufacturer"):
        value = item.get(key)
        if value not in (None, ""):
            return str(value)
    return None


def _extract_dimension(item: dict[str, Any], key: str) -> float | None:
    value = item.get(key)
    if value in (None, ""):
        return None
    parsed = _to_float(value)
    return parsed if parsed else None


def _extract_weight(item: dict[str, Any]) -> float | None:
    value = item.get("weight")
    if value in (None, ""):
        return None
    parsed = _to_float(value)
    return parsed if parsed else None


def _extract_category_slug(item: dict[str, Any]) -> str | None:
    catalog_keys = (
        "cf_catalog",
        "cf_catalog_unformatted",
        "cf_catalog_formatted",
        "cf_product_category",
        "cf_product_category_unformatted",
        "cf_product_category_formatted",
        "catalog",
        "category_slug",
    )
    values = [item.get(key) for key in catalog_keys]
    custom_field_hash = item.get("custom_field_hash")
    if isinstance(custom_field_hash, dict):
        values.extend(custom_field_hash.get(key) for key in catalog_keys)

    custom_fields = item.get("custom_fields")
    if isinstance(custom_fields, list):
        values.extend(
            field.get("value")
            for field in custom_fields
            if isinstance(field, dict)
            and str(field.get("label") or "").strip().casefold() in {"catalog", "product category"}
        )

    for value in values:
        if isinstance(value, dict):
            value = value.get("value") or value.get("name") or value.get("label")
        normalized = str(value or "").strip().casefold()
        if normalized in {"clothing", "accessories", "saree"}:
            return normalized
    return None


def _extract_custom_field(item: dict[str, Any], api_name: str, label: str) -> str | None:
    """Reads a Zoho custom field (e.g. cf_product_sub_category, cf_color, cf_size,
    cf_website_serial) off a raw item, trying the flat keys first (how Zoho's
    /items list endpoint returns them) and falling back to the custom_fields /
    custom_field_hash shapes some endpoints use."""
    keys = (api_name, f"{api_name}_formatted", f"{api_name}_unformatted")
    values = [item.get(key) for key in keys]

    custom_field_hash = item.get("custom_field_hash")
    if isinstance(custom_field_hash, dict):
        values.extend(custom_field_hash.get(key) for key in keys)

    custom_fields = item.get("custom_fields")
    if isinstance(custom_fields, list):
        values.extend(
            field.get("value")
            for field in custom_fields
            if isinstance(field, dict) and str(field.get("label") or "").strip().casefold() == label.casefold()
        )

    for value in values:
        if isinstance(value, dict):
            value = value.get("value") or value.get("name") or value.get("label")
        if value not in (None, ""):
            return str(value).strip()
    return None


def _extract_subcategory_name(item: dict[str, Any]) -> str | None:
    return _extract_custom_field(item, "cf_product_sub_category", "Product Sub Category")


def _extract_sub_subcategory_name(item: dict[str, Any]) -> str | None:
    return _extract_custom_field(item, "cf_product_sub_sub_category", "Product Sub sub category")


def _extract_color(item: dict[str, Any]) -> str | None:
    return _extract_custom_field(item, "cf_color", "Color")


def _extract_size(item: dict[str, Any]) -> str | None:
    return _extract_custom_field(item, "cf_size", "Size")


def _extract_kids_size(item: dict[str, Any]) -> str | None:
    return _extract_custom_field(item, "cf_kids_size", "Kids size")


def _extract_website_serial(item: dict[str, Any]) -> str | None:
    return _extract_custom_field(item, "cf_website_serial", "Website Serial")


# Smallest-to-largest rank used to pick the single "primary" listing card out of a
# group of same-design (same Zoho group name) variants. Unknown/kids sizes sort last
# within their own bucket so they never accidentally outrank a recognized adult size.
_SIZE_RANK = {
    "xs": 0,
    "s": 1,
    "m": 2,
    "l": 3,
    "xl": 4,
    "xxl": 5,
    "2xl": 5,
    "xxxl": 6,
    "3xl": 6,
    "4xl": 7,
    "5xl": 8,
}


def _size_sort_key(size: str | None) -> tuple[int, int, str]:
    normalized = (size or "").strip().lower().replace(" ", "")
    if normalized in _SIZE_RANK:
        return (0, _SIZE_RANK[normalized], normalized)
    # Kids sizes are usually numeric age ranges (e.g. "2-3", "4-5") — sort numerically.
    leading_digits = re.match(r"^(\d+)", normalized)
    if leading_digits:
        return (1, int(leading_digits.group(1)), normalized)
    return (2, 0, normalized)


def _mark_primary_variants(records: list[dict[str, Any]]) -> None:
    """Mutates `records` in place, setting is_primary_variant so that exactly one
    row per non-empty Zoho group name is the primary (smallest size, then
    color name, then SKU, as tie-breakers). Rows without a group name are
    always their own primary (singleton)."""
    groups: dict[str, list[dict[str, Any]]] = {}
    for record in records:
        record["is_primary_variant"] = True
        name = record.get("zoho_group_name")
        if name not in (None, ""):
            groups.setdefault(name, []).append(record)

    for group in groups.values():
        if len(group) < 2:
            continue
        group.sort(
            key=lambda r: (
                not r.get("category_hierarchy_valid", True),
                _size_sort_key(r.get("size")),
                (r.get("color") or "").strip().lower(),
                (r.get("zoho_sku") or "").strip().lower(),
            )
        )
        for record in group[1:]:
            record["is_primary_variant"] = False


async def sync_products_to_supabase(full: bool = False) -> int:
    """Light sync by default: refresh basic fields, categories and images on existing products.
    New products are inserted in full, and only changed rows are written."""
    settings = get_settings()
    if not all(
        [
            settings.zoho_client_id,
            settings.zoho_client_secret,
            settings.zoho_refresh_token,
            settings.zoho_organization_id,
        ]
    ):
        return 0

    client = ZohoInventoryClient(
        client_id=settings.zoho_client_id,
        client_secret=settings.zoho_client_secret,
        refresh_token=settings.zoho_refresh_token,
        organization_id=settings.zoho_organization_id,
    )

    items = await asyncio.to_thread(client.fetch_all_items)
    if not items:
        return 0

    # All blocking Supabase I/O runs in a worker thread so the sync never
    # stalls the asyncio event loop (and therefore never blocks other API requests).
    return await asyncio.to_thread(_write_products_to_supabase, items, False, not full)


def get_automatic_sync_enabled() -> bool:
    rows = get_supabase().table("app_state").select("value").eq("key", "zoho_automatic_sync").limit(1).execute().data
    if rows == []:
        return True
    if not isinstance(rows, list) or not rows:
        raise ValueError("Invalid automatic Zoho sync response")
    value = rows[0].get("value")
    if not isinstance(value, dict) or type(value.get("enabled")) is not bool:
        raise ValueError("Invalid automatic Zoho sync setting")
    return value["enabled"]


def set_automatic_sync_enabled(enabled: bool) -> None:
    get_supabase().table("app_state").upsert(
        {"key": "zoho_automatic_sync", "value": {"enabled": enabled}}
    ).execute()


ALLOWED_SUBCATEGORIES: dict[str, dict[str, str]] = {
    "clothing": {
        "tops-kurties": "Tops & Kurties",
        "3-piece-set": "3 Piece Set",
        "co-ord-set": "Co-ord Set",
        "frock": "Frock",
        "readymade-blouse": "Readymade Blouse",
        "dhavani-set": "Dhavani Set",
        "dupatta": "Dupatta",
        "bottom-wear": "Bottom Wear",
        "kids-wear": "Kids Wear",
        "unstitched-salwar-material": "Unstitched Salwar Material",
        "pavada-blouse": "Pavada Blouse",
        "2-piece-set": "2 Piece Set",
        "kaftan": "Kaftan",
        "skirt-top": "Skirt & Top",
    },
    "saree": {
        "saree": "Saree",
        "silk": "Silk",
        "cotton": "Cotton",
        "set-saree": "Set Saree",
        "set-mundu": "Set Mundu",
        "fancy": "Fancy",
        **{
            _slug: _name
            for _slug, _name in (
                ("banarasi", "Banarasi"), ("kanjeevaram", "Kanjeevaram"), ("chanderi", "Chanderi"),
                ("patola", "Patola"), ("paithani", "Paithani"), ("tant", "Tant"),
                ("chanderi-cotton", "Chanderi Cotton"), ("mulmul", "Mulmul"), ("sambalpuri", "Sambalpuri"),
                ("bandhani", "Bandhani"), ("kalamkari", "Kalamkari"), ("ajrakh", "Ajrakh"), ("batik", "Batik"),
                ("leheriya", "Leheriya"), ("chikankari", "Chikankari"), ("kantha", "Kantha"),
                ("phulkari", "Phulkari"), ("gota-patti", "Gota Patti"), ("kasavu", "Kasavu"),
                ("tissue", "Tissue"), ("semi-silk", "Semi Silk"), ("georgette", "Georgette"),
                ("organza", "Organza"), ("net", "Net"), ("party-wear", "Party Wear"),
                ("xmas-special", "Xmas Special"), ("banarasi-sarees", "Banarasi Sarees"),
                ("tissue-silk", "Tissue Silk"), ("modal-n-semi-modal", "Modal N Semi Modal"),
                ("semi-katan", "Semi Katan"), ("wedding-collection", "Wedding Collection"),
                ("mirror-saree", "Mirror Saree"), ("kanchi-cotton", "Kanchi Cotton"),
                ("kalyani-cotton", "Kalyani Cotton"),
                ("999-below-saress-offer", "999 Below Sarees Offer"),
            )
        },
    },
    "accessories": {
        "bindi": "Bindi",
        "earrings": "Earrings",
        "necklace": "Necklace",
        "bangles": "Bangles",
        "hair-accessories": "Hair Accessories",
        "tic-tac": "Tic Tac",
        "bracelet": "Bracelet",
        "eye-liner": "Eye Liner",
        "ear-chains": "Ear Chains",
        "safety-pin": "Safety Pin",
        "nose-pin": "Nose Pin",
        "ear-supporters": "Ear Supporters",
        "anklets": "Anklets",
        "hip-chain": "Hip Chain",
        "nettichutti": "Nettichutti",
        "sticker": "Sticker",
        "saree-pin": "Saree Pin",
    },
}
OTHERS_SUBCATEGORY: dict[str, tuple[str, str]] = {
    "clothing": ("Others", "others"),
    "accessories": ("Other Accessories", "accessories-others"),
    "saree": ("Others", "saree-others"),
}
SAREE_SUBCATEGORY_SLUGS = set(ALLOWED_SUBCATEGORIES["saree"])
_SUBCATEGORY_ALIASES = {
    "kurti": "tops-kurties",
    "kurtis": "tops-kurties",
    "kurthi": "tops-kurties",
    "top": "tops-kurties",
    "tops": "tops-kurties",
    "short-top": "tops-kurties",
    "tops-kurtis": "tops-kurties",
    "tops-and-kurties": "tops-kurties",
    "blouse": "readymade-blouse",
    "blouses": "readymade-blouse",
    "pant": "bottom-wear",
    "pants": "bottom-wear",
    "pavada": "bottom-wear",
    "pavadai": "bottom-wear",
    "dress-material": "unstitched-salwar-material",
    "unstitched-salwar": "unstitched-salwar-material",
    "kids": "kids-wear",
    "kid-wear": "kids-wear",
    "traditional-heritage-silk-sarees": "silk",
    "silk-saree": "silk",
    "silk-sarees": "silk",
    "mul-cotton": "cotton",
    "cotton-saree": "cotton",
    "cotton-sarees": "cotton",
    "bracelets": "bracelet",
    "ear-chain": "ear-chains",
    "hair-clip": "hair-accessories",
    "hair-clips": "hair-accessories",
    "2-pcs-set": "2-piece-set",
    "3-pcs-set": "3-piece-set",
    "coord-set": "co-ord-set",
    "co-ord-sets": "co-ord-set",
    "fork": "frock",
    "pattupavada": "pavada-blouse",
    "pavada-blouses": "pavada-blouse",
    "set-mund": "set-mundu",
    "duppatta": "dupatta",
    "skirts-top": "skirt-top",
    "earring": "earrings",
    "bangle": "bangles",
    "anklet": "anklets",
    "mala": "necklace",
    "malas": "necklace",
    "necklaces": "necklace",
}
_SUB_SUBCATEGORIES: dict[str, dict[str, str]] = {
    "necklace": {"fancy": "Fancy", "haaram": "Haaram", "oxidized": "Oxidized", "traditional": "Traditional", "simple-chain": "Simple Chain"},
    "earrings": {"jumkhas": "Jumkhas", "stud": "Stud", "fancy": "Fancy", "oxidised": "Oxidised"},
    "bangles": {"fancy": "Fancy", "glass-bangle": "Glass Bangle", "oxidized": "Oxidized", "traditional": "Traditional", "kids": "Kids"},
}
_SUB_SUBCATEGORY_ALIASES: dict[str, dict[str, str]] = {
    "necklace": {"long-haram": "haaram", "haram": "haaram", "oxidised": "oxidized"},
    "earrings": {"jumkha": "jumkhas", "studs": "stud", "oxidized": "oxidised"},
    "bangles": {"glass-bangles": "glass-bangle", "oxidised": "oxidized", "kid": "kids"},
}

_CATEGORY_IMAGES: dict[str, str] = {
    **{
        slug: f"/assets/category-tiles/{slug}.{ext}"
        for slug, ext in {
            "saree": "jpg", "co-ord-set": "jpg", "3-piece-set": "jpg",
            "frock": "jpg", "set-mundu": "jpg", "pavada-blouse": "jpg", "set-saree": "jpg", "dupatta": "jpeg",
            "2-piece-set": "jpg", "dhavani-set": "jpeg",
            "kaftan": "jpg", "skirt-top": "jpg",
            "bindi": "jpg", "earrings": "jpg", "necklace": "jpg", "bangles": "jpg",
            "tic-tac": "jpg", "eye-liner": "jpg",
            "safety-pin": "jpg", "nose-pin": "jpg", "ear-supporters": "jpg",
            "anklets": "jpg", "hip-chain": "jpg", "nettichutti": "jpg", "sticker": "jpg", "saree-pin": "jpg",
        }.items()
    },
    "tops-kurties": "/assets/category-tiles/kurti.jpg",
    "readymade-blouse": "/assets/category-tiles/blouse.jpg",
    "bottom-wear": "/assets/category-tiles/pant.jpg",
    "kids-wear": "/assets/category-tiles/frock.jpg",
    "unstitched-salwar-material": "/assets/category-tiles/dress-material.jpg",
    "bracelet": "/assets/category-tiles/bracelets.jpg",
    "ear-chains": "/assets/category-tiles/ear-chain.jpg",
    "hair-accessories": "/assets/category-tiles/hair-clip.jpg",
    "others": "/assets/category-tiles/others.jpeg",
    "accessories-others": "/assets/category-tiles/accessories-others.jpg",
    "saree-others": "/assets/category-tiles/saree-others.jpg",
    **{
        slug: "/assets/category-tiles/all-sarees.jpeg"
        for slug in ALLOWED_SUBCATEGORIES["saree"]
        if slug not in ("saree", "set-saree", "set-mundu")
    },
}
_CATEGORY_DISPLAY_ORDER = (
    ("saree", "silk"),
    ("saree", "cotton"),
    ("saree", "set-saree"),
    ("saree", "set-mundu"),
    ("saree", "fancy"),
    ("clothing", "tops-kurties"),
    ("clothing", "3-piece-set"),
    ("clothing", "co-ord-set"),
    ("clothing", "frock"),
    ("clothing", "readymade-blouse"),
    ("clothing", "dhavani-set"),
    ("clothing", "dupatta"),
    ("clothing", "bottom-wear"),
    ("clothing", "kids-wear"),
    ("clothing", "unstitched-salwar-material"),
    ("accessories", "necklace"),
    ("accessories", "earrings"),
    ("accessories", "bangles"),
    ("accessories", "anklets"),
    ("accessories", "bracelet"),
    ("accessories", "hip-chain"),
    ("accessories", "ear-chains"),
    ("accessories", "hair-accessories"),
    ("accessories", "nose-pin"),
    ("saree", "saree"),
    ("clothing", "pavada-blouse"),
    ("clothing", "2-piece-set"),
    ("clothing", "kaftan"),
    ("clothing", "skirt-top"),
    ("accessories", "bindi"),
    ("accessories", "tic-tac"),
    ("accessories", "eye-liner"),
    ("accessories", "safety-pin"),
    ("accessories", "ear-supporters"),
    ("accessories", "nettichutti"),
    ("accessories", "sticker"),
    ("accessories", "saree-pin"),
    *(
        ("saree", slug)
        for slug in ALLOWED_SUBCATEGORIES["saree"]
        if slug not in ("saree", "silk", "cotton", "set-saree", "set-mundu", "fancy")
    ),
    ("clothing", "others"),
    ("saree", "saree-others"),
    ("accessories", "accessories-others"),
)


def _normalize_sub_subcategory(subcategory_slug: str | None, name: str | None) -> tuple[str | None, str | None]:
    if not name:
        return None, None
    slug = _slugify(name, "")
    if not slug:
        return name, None
    allowed = _SUB_SUBCATEGORIES.get(subcategory_slug or "")
    if allowed is None:
        return name, slug
    slug = _SUB_SUBCATEGORY_ALIASES.get(subcategory_slug or "", {}).get(slug, slug)
    return (allowed[slug], slug) if slug in allowed else (name, slug)


def _normalize_subcategory(category_slug: str | None, name: str | None) -> tuple[str | None, str | None]:
    """Keep every listed subcategory; route unknown Zoho values to that section's Others."""
    if category_slug not in ALLOWED_SUBCATEGORIES:
        return name, (_slugify(name, "") if name else None)
    slug = _slugify(name, "") if name else ""
    slug = _SUBCATEGORY_ALIASES.get(slug, slug)
    allowed = ALLOWED_SUBCATEGORIES[category_slug]
    if slug in allowed:
        return allowed[slug], slug
    return OTHERS_SUBCATEGORY[category_slug]


def _sync_subcategories_to_categories(supabase: Any, subcategories_seen: dict[tuple[str, str], str]) -> None:
    """Ensure every supported subcategory and its fallback exists in the categories table."""
    desired: dict[tuple[str, str], str] = {}
    for category_type, slug in _CATEGORY_DISPLAY_ORDER:
        if slug == OTHERS_SUBCATEGORY.get(category_type, (None, None))[1]:
            desired[(category_type, slug)] = OTHERS_SUBCATEGORY[category_type][0]
        else:
            desired[(category_type, slug)] = ALLOWED_SUBCATEGORIES[category_type][slug]

    existing = supabase.table("categories").select("id,name,slug,type,image_url,display_order,is_active").execute()
    existing_rows = existing.data or []

    existing_by_slug = {row["slug"]: row for row in existing_rows if row.get("slug")}
    new_rows: list[dict[str, Any]] = []
    for order, ((category_type, slug), name) in enumerate(desired.items(), start=1):
        image_url = _CATEGORY_IMAGES.get(slug)
        row = existing_by_slug.get(slug)
        if row is None:
            new_rows.append(
                {
                    "name": name,
                    "slug": slug,
                    "type": category_type,
                    "image_url": image_url,
                    "display_order": order,
                    "is_active": True,
                }
            )
            continue

        updates: dict[str, Any] = {
            "name": name,
            "type": category_type,
            "display_order": order,
            "is_active": True,
            "image_url": image_url,
        }
        supabase.table("categories").update(updates).eq("id", row["id"]).execute()

    desired_slugs = {slug for _, slug in desired}
    for row in existing_rows:
        if row.get("slug") not in desired_slugs and row.get("is_active", True):
            supabase.table("categories").update({"is_active": False}).eq("id", row["id"]).execute()

    for start in range(0, len(new_rows), 100):
        supabase.table("categories").insert(new_rows[start : start + 100]).execute()


def _resolve_product_image(
    client: ZohoInventoryClient | None, item: dict[str, Any], item_id: str, existing_row: dict[str, Any] | None
) -> dict[str, Any]:
    """Returns image_url/image_source_id for a record. Zoho images are downloaded, compressed to
    <= 300 KB and stored in Supabase Storage; an unchanged image is never re-downloaded."""
    document_id = str(item.get("image_document_id") or "").strip()
    if not document_id:
        if "image_document_id" not in item and not _extract_image_url(item):
            logger.warning("Zoho item %s has no image metadata; preserving its existing image", item_id)
            return {
                "image_url": (existing_row or {}).get("image_url"),
                "image_source_id": (existing_row or {}).get("image_source_id"),
            }
        return {"image_url": _extract_image_url(item), "image_source_id": None}

    if existing_row and existing_row.get("image_url") and existing_row.get("image_source_id") == document_id:
        return {"image_url": existing_row["image_url"], "image_source_id": document_id}

    fallback = {
        "image_url": (existing_row or {}).get("image_url"),
        "image_source_id": (existing_row or {}).get("image_source_id"),
    }
    if client is None:
        return fallback
    try:
        data = client.download_item_image(item_id)
        if not data:
            logger.warning("Zoho image %s for item %s was unavailable; retaining previous image", document_id, item_id)
            return fallback
        return {"image_url": store_product_image(item_id, data), "image_source_id": document_id}
    except Exception:
        logger.exception("Could not sync image for Zoho item %s", item_id)
        return fallback


def _same_value(old: Any, new: Any) -> bool:
    if old in (None, "") and new in (None, ""):
        return True
    if isinstance(old, (int, float)) or isinstance(new, (int, float)):
        try:
            return abs(float(old) - float(new)) < 1e-9
        except (TypeError, ValueError):
            return False
    return old == new


def _changed_fields(row: dict[str, Any], record: dict[str, Any]) -> dict[str, Any]:
    return {
        key: value
        for key, value in record.items()
        if key != "last_synced_at" and not _same_value(row.get(key), value)
    }


def _with_retry(action: Any, attempts: int = 3) -> Any:
    for attempt in range(attempts):
        try:
            return action()
        except Exception:
            if attempt == attempts - 1:
                raise
            time.sleep(1 + attempt)


def _apply_updates(supabase: Any, updates: list[tuple[str, dict[str, Any]]]) -> None:
    """Writes per-row updates concurrently; each row only carries the fields that changed."""
    if not updates:
        return

    def write(update: tuple[str, dict[str, Any]]) -> None:
        row_id, fields = update
        _with_retry(lambda: supabase.table("products").update(fields).eq("id", row_id).execute())

    with ThreadPoolExecutor(max_workers=_WRITE_WORKERS) as pool:
        list(pool.map(write, updates))


def _load_products(supabase: Any, columns: str = "*") -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    page_size = 1000
    offset = 0
    while True:
        batch = supabase.table("products").select(columns).range(offset, offset + page_size - 1).execute().data or []
        rows.extend(batch)
        if len(batch) < page_size:
            return rows
        offset += page_size


def load_product_group_members(supabase: Any, group_name: str) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    offset = 0
    while True:
        batch = (
            supabase.table("products").select("*").eq("zoho_group_name", group_name)
            .eq("is_active", True).order("id").range(offset, offset + 999).execute().data or []
        )
        rows.extend(batch)
        if len(batch) < 1000:
            return rows
        offset += len(batch)


def load_vendor_product_group_members(supabase: Any, vendor_id: str, request_id: str) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    offset = 0
    while True:
        batch = (
            supabase.table("products").select("*").eq("vendor_id", vendor_id)
            .eq("creator_request_id", request_id).eq("is_active", True)
            .order("id").range(offset, offset + 999).execute().data or []
        )
        rows.extend(batch)
        if len(batch) < 1000:
            return rows
        offset += len(batch)


def _light_record(item: dict[str, Any]) -> dict[str, Any]:
    return {
        "name": _extract_name(item),
        "description": _extract_description(item),
        "zoho_sku": _extract_sku(item),
        "stock_quantity": _extract_stock(item),
        "is_clearance": _extract_clearance(item),
    }


def _zoho_group_fields(item: dict[str, Any]) -> dict[str, str | None]:
    fields = {}
    for source, target in (("group_id", "zoho_group_id"), ("group_name", "zoho_group_name")):
        if source not in item:
            raise ValueError(f"Zoho item {_extract_item_id(item)} is missing {source}; product group was not synced")
        value = item[source]
        if value is not None and not isinstance(value, str):
            raise ValueError(f"Zoho item {_extract_item_id(item)} has invalid {source}")
        fields[target] = (value.strip() or None) if value is not None else None
    return fields


def _category_fields(item: dict[str, Any], subcategories_seen: dict[tuple[str, str], str]) -> dict[str, Any]:
    category_slug = _extract_category_slug(item)
    subcategory_name = _extract_subcategory_name(item)
    sub_subcategory_name = _extract_sub_subcategory_name(item)
    hierarchy_valid = not sub_subcategory_name or bool(category_slug and subcategory_name)
    raw_sub_slug = _slugify(subcategory_name, "") if subcategory_name else ""
    if raw_sub_slug in ("glass-bangles", "glass-bangle"):
        subcategory_name, sub_subcategory_name = "Bangles", sub_subcategory_name or "Glass Bangle"
        raw_sub_slug = "bangles"
        hierarchy_valid = bool(category_slug)
    if _SUBCATEGORY_ALIASES.get(raw_sub_slug, raw_sub_slug) in SAREE_SUBCATEGORY_SLUGS:
        category_slug = "saree"
    subcategory_name, subcategory_slug = _normalize_subcategory(category_slug, subcategory_name)
    sub_subcategory_name, sub_subcategory_slug = _normalize_sub_subcategory(subcategory_slug, sub_subcategory_name)
    if category_slug and subcategory_name and subcategory_slug:
        subcategories_seen[(category_slug, subcategory_slug)] = subcategory_name
    return {
        "category_slug": category_slug,
        "subcategory_name": subcategory_name,
        "subcategory_slug": subcategory_slug,
        "sub_subcategory_name": sub_subcategory_name,
        "sub_subcategory_slug": sub_subcategory_slug,
        "category_hierarchy_valid": hierarchy_valid,
    }


def _full_record(
    item: dict[str, Any],
    item_id: str,
    slug: str,
    image: dict[str, Any],
    subcategories_seen: dict[tuple[str, str], str],
) -> dict[str, Any]:
    return {
        "zoho_item_id": item_id,
        "slug": slug,
        "price": _extract_price(item),
        "compare_at_price": _extract_price(item),
        **_zoho_group_fields(item),
        **_category_fields(item, subcategories_seen),
        "website_serial": _extract_website_serial(item),
        "color": _extract_color(item),
        "size": _extract_size(item),
        "kids_size": _extract_kids_size(item),
        "image_url": image["image_url"],
        "image_source_id": image["image_source_id"],
        "brand": _extract_brand(item),
        "length": _extract_dimension(item, "length"),
        "width": _extract_dimension(item, "width"),
        "height": _extract_dimension(item, "height"),
        "weight": _extract_weight(item),
        "dimension_unit": item.get("dimension_unit") or None,
        "weight_unit": item.get("weight_unit") or None,
        "last_synced_at": datetime.now(timezone.utc).isoformat(),
        "is_active": True,
        **_light_record(item),
    }


def _primary_variant_updates(
    rows: list[dict[str, Any]], new_records: list[dict[str, Any]]
) -> list[tuple[str, dict[str, Any]]]:
    """Re-ranks design variants after new products arrive; returns only rows whose primary flag flips."""
    stubs = [
        {
            "id": row["id"],
            "zoho_group_name": row.get("zoho_group_name"),
            "size": row.get("size"),
            "color": row.get("color"),
            "zoho_sku": row.get("zoho_sku"),
            "category_hierarchy_valid": row.get("category_hierarchy_valid", True),
            "_was": row.get("is_primary_variant"),
        }
        for row in rows
        if row.get("is_active") and not row.get("vendor_id")
    ]
    _mark_primary_variants(stubs + new_records)
    return [
        (stub["id"], {"is_primary_variant": stub["is_primary_variant"]})
        for stub in stubs
        if stub["_was"] != stub["is_primary_variant"]
    ]


def _write_products_to_supabase(items: list[dict[str, Any]], partial: bool = False, light: bool = False) -> int:
    """Writes Zoho items to Supabase.

    light=True refreshes basic fields, categories and images on existing products; new products are inserted
    in full. Only changed rows are written, concurrently, and inserts are batched.
    partial=True means `items` is a subset, so nothing is deactivated or deleted."""
    supabase = get_supabase()
    settings = get_settings()
    client = ZohoInventoryClient(
        client_id=settings.zoho_client_id,
        client_secret=settings.zoho_client_secret,
        refresh_token=settings.zoho_refresh_token,
        organization_id=settings.zoho_organization_id,
    )

    existing_rows = _load_products(supabase)
    # Until SQL 025 adds the column, clearance is skipped so the sync keeps working.
    has_clearance_column = any("is_clearance" in row for row in existing_rows)
    existing_map = {row.get("zoho_item_id"): row for row in existing_rows if row.get("zoho_item_id")}
    used_slugs = {row.get("slug") for row in existing_rows if row.get("slug")}

    items = list(items)
    zoho_item_ids = {_extract_item_id(item) for item in items}
    zoho_item_ids.discard(None)

    # Zoho's paginated list can silently omit items, so anything we hold that is missing from it is
    # checked directly: still there -> processed normally, confirmed gone (404) -> removable.
    deleted_item_ids: list[str] = []
    if not partial:
        for missing_id in [i for i in existing_map if i not in zoho_item_ids]:
            try:
                found = client.fetch_item(missing_id)
            except Exception:
                logger.warning("Could not verify Zoho item %s; leaving it untouched", missing_id)
                zoho_item_ids.add(missing_id)
                continue
            if found:
                items.append(found)
                zoho_item_ids.add(missing_id)
            else:
                deleted_item_ids.append(missing_id)

    online_items = [item for item in items if _is_online_store_enabled(item)]
    online_item_ids = {_extract_item_id(item) for item in online_items}
    online_item_ids.discard(None)

    for item in online_items:
        item_id = _extract_item_id(item)
        if item_id:
            _zoho_group_fields(item)

    # The light sync leaves existing products' descriptions alone; only new products and full syncs read them.
    needs_group = [i for i in online_items if not light or existing_map.get(_extract_item_id(i)) is None]
    group_descriptions = _fetch_group_descriptions(client, {str(i["group_id"]) for i in needs_group if i.get("group_id")})
    for item in needs_group:
        if not item.get("group_id"):
            continue
        fetched = group_descriptions.get(str(item["group_id"]))
        previous = existing_map.get(_extract_item_id(item)) or {}
        item["_group_description"] = fetched if fetched is not None else previous.get("description")

    now = datetime.now(timezone.utc).isoformat()
    subcategories_seen: dict[tuple[str, str], str] = {}  # (type, slug) -> name
    updates: list[tuple[str, dict[str, Any]]] = []
    new_records: list[dict[str, Any]] = []
    existing_records: list[tuple[dict[str, Any], dict[str, Any]]] = []
    processed = 0
    category_changed = False
    _report(50, f"Processing {len(online_items)} online items (names, images, categories, product groups)")
    for item in online_items:
        item_id = _extract_item_id(item)
        if not item_id:
            continue
        processed += 1
        if processed % 100 == 0:
            _report(50 + 30 * processed / max(len(online_items), 1), f"Processed {processed}/{len(online_items)} items")
        row = existing_map.get(item_id)

        if row is not None and light:
            record = {
                **_light_record(item),
                **_zoho_group_fields(item),
                **_category_fields(item, subcategories_seen),
                **_resolve_product_image(client, item, item_id, row),
            }
            record.pop("description", None)
            if not has_clearance_column:
                record.pop("is_clearance", None)
            if not row.get("is_active"):
                record["is_active"] = True
            changed = _changed_fields(row, record)
            if changed:
                updates.append((row["id"], {**changed, "last_synced_at": now}))
                if "subcategory_slug" in changed or "category_slug" in changed:
                    category_changed = True
            continue

        if row is not None:
            slug = row["slug"]
        else:
            base_slug = _slugify(_extract_name(item), item_id)
            slug = base_slug
            suffix = 2
            while slug in used_slugs:
                slug = f"{base_slug}-{suffix}"
                suffix += 1
            used_slugs.add(slug)

        image = _resolve_product_image(client, item, item_id, row)
        record = _full_record(item, item_id, slug, image, subcategories_seen)
        if not has_clearance_column:
            record.pop("is_clearance", None)
        if row is None:
            new_records.append(record)
        else:
            existing_records.append((row, record))

    for row, record in existing_records:
        changed = _changed_fields(row, record)
        if changed:
            updates.append((row["id"], {**changed, "last_synced_at": now}))

    # Keep Zoho items that are still present but not online; physically remove confirmed-deleted items.
    disabled_item_ids = [
        zoho_item_id
        for zoho_item_id, row in existing_map.items()
        if zoho_item_id in zoho_item_ids and zoho_item_id not in online_item_ids and row.get("is_active")
    ]
    if partial:
        disabled_item_ids = []
        deleted_item_ids = []

    # Safety net: a partial/odd Zoho response must never wipe out the catalogue.
    # Items explicitly unticked in Zoho are an intentional change, so they don't count toward the safety net.
    unticked_ids = {
        zoho_item_id
        for zoho_item_id in disabled_item_ids
        if any(
            _extract_item_id(i) == zoho_item_id and i.get("status") == "active" and _extract_online_flag(i) is False
            for i in items
        )
    }
    removal_count = len(disabled_item_ids) - len(unticked_ids) + len(deleted_item_ids)
    if existing_map and removal_count > 20 and removal_count > len(existing_map) * 0.3:
        logger.warning(
            "Zoho sync skipped deactivating/deleting %s of %s products (suspicious response)",
            removal_count,
            len(existing_map),
        )
        disabled_item_ids = [i for i in disabled_item_ids if i in unticked_ids]
        deleted_item_ids = []

    changes_by_id = dict(updates)
    removed_ids = set(disabled_item_ids) | set(deleted_item_ids)
    current_rows = [
        {**row, **changes_by_id.get(row["id"], {}), "is_active": False}
        if row.get("zoho_item_id") in removed_ids
        else {**row, **changes_by_id.get(row["id"], {})}
        for row in existing_rows
    ]
    for row_id, fields in _primary_variant_updates(current_rows, new_records):
        changes_by_id.setdefault(row_id, {}).update(fields)
    updates = list(changes_by_id.items())

    _report(82, f"Writing to Supabase: {len(updates)} updates, {len(new_records)} new products")
    _apply_updates(supabase, updates)
    for start in range(0, len(new_records), 100):
        batch = new_records[start : start + 100]
        _with_retry(lambda: supabase.table("products").insert(batch).execute())

    if not light or new_records or category_changed:
        _sync_subcategories_to_categories(supabase, subcategories_seen)

    for start in range(0, len(disabled_item_ids), 100):
        item_id_batch = disabled_item_ids[start : start + 100]
        supabase.table("products").update({"is_active": False}).in_("zoho_item_id", item_id_batch).execute()
    for start in range(0, len(deleted_item_ids), 100):
        item_id_batch = deleted_item_ids[start : start + 100]
        supabase.table("products").delete().in_("zoho_item_id", item_id_batch).execute()

    logger.info(
        "Zoho %s sync: %s online items, %s inserted, %s updated, %s deactivated, %s deleted",
        "light" if light else "full",
        processed,
        len(new_records),
        len(updates),
        len(disabled_item_ids),
        len(deleted_item_ids),
    )
    if updates or new_records or disabled_item_ids or deleted_item_ids:
        invalidate_catalog()
    _report(98, "Finalising")
    return processed


_REFRESH_PREVIEW_FIELDS = (
    "name", "description", "zoho_sku", "stock_quantity", "price", "category_slug", "subcategory_name",
    "sub_subcategory_name", "category_hierarchy_valid",
    "color", "size", "kids_size", "website_serial", "zoho_group_id", "zoho_group_name", "image_url", "is_active",
)


def refresh_product_from_zoho(sku: str) -> dict[str, Any]:
    """Re-fetches one product from Zoho (all fields, image forced) and overwrites its Supabase row.
    Raises LookupError when the SKU is unknown here or in Zoho, RuntimeError when Zoho cannot be reached."""
    supabase = get_supabase()
    settings = get_settings()
    if not all([settings.zoho_client_id, settings.zoho_client_secret, settings.zoho_refresh_token, settings.zoho_organization_id]):
        raise RuntimeError("Zoho Inventory credentials are not configured")

    rows = supabase.table("products").select("*").eq("zoho_sku", sku).limit(2).execute().data or []
    if not rows:
        raise LookupError(f"No product with SKU {sku} in the database")
    row = rows[0]

    client = ZohoInventoryClient(
        client_id=settings.zoho_client_id,
        client_secret=settings.zoho_client_secret,
        refresh_token=settings.zoho_refresh_token,
        organization_id=settings.zoho_organization_id,
    )
    item_id = row.get("zoho_item_id")
    item = client.fetch_item(item_id) if item_id else None
    if item is None:
        listing = client._request_json("/items", {"organization_id": client.organization_id, "sku": sku}).get("items") or []
        match = next((entry for entry in listing if entry.get("sku") == sku), None)
        item = client.fetch_item(match["item_id"]) if match else None
    if item is None:
        raise LookupError(f"SKU {sku} was not found in Zoho Inventory")
    item_id = _extract_item_id(item) or item_id
    _zoho_group_fields(item)

    if item.get("group_id"):
        group_desc = _fetch_group_descriptions(client, {str(item["group_id"])}).get(str(item["group_id"]))
        item["_group_description"] = group_desc if group_desc is not None else row.get("description")

    image = {"image_url": row.get("image_url"), "image_source_id": row.get("image_source_id")}
    image_refreshed = False
    data = client.download_item_image(item_id)
    if data:
        document_id = str(item.get("image_document_id") or "").strip()
        image = {"image_url": store_product_image(item_id, data), "image_source_id": document_id or None}
        image_refreshed = True

    record = _full_record(item, item_id, row["slug"], image, {})
    if "is_clearance" not in row:
        record.pop("is_clearance", None)
    record["is_active"] = _is_online_store_enabled(item)

    old_group = row.get("zoho_group_name")
    groups = {name for name in (old_group, record.get("zoho_group_name")) if name}
    sibling_rows = [
        sibling for name in groups for sibling in load_product_group_members(supabase, name)
        if sibling["id"] != row["id"]
    ]
    record["is_primary_variant"] = True
    group = [dict(r) for r in sibling_rows if r.get("is_active")]
    if record["is_active"]:
        group.append(record)
    _mark_primary_variants(group)

    changed = _changed_fields(row, record)
    _with_retry(lambda: supabase.table("products").update(record).eq("id", row["id"]).execute())
    flips = [
        (sibling["id"], {"is_primary_variant": flagged["is_primary_variant"]})
        for sibling, flagged in zip([r for r in sibling_rows if r.get("is_active")], group)
        if sibling.get("is_primary_variant") != flagged["is_primary_variant"]
    ]
    _apply_updates(supabase, flips)
    invalidate_catalog()

    updated = {"id": row["id"], **{key: record.get(key) for key in _REFRESH_PREVIEW_FIELDS}}
    return {
        "sku": sku,
        "changed_fields": sorted(changed),
        "image_refreshed": image_refreshed,
        "product": updated,
    }


async def sync_loop() -> None:
    global _automatic_next_check, _automatic_checking
    settings = get_settings()
    interval_seconds = settings.zoho_inventory_sync_interval_seconds
    changed = asyncio.Event()
    publisher = asyncio.create_task(_publish_automatic_schedule(changed))
    try:
        while True:
            _automatic_next_check = None
            _automatic_checking = True
            changed.set()
            try:
                if await asyncio.to_thread(get_automatic_sync_enabled):
                    await sync_products_to_supabase()
            except Exception:
                logger.exception("Automatic Zoho inventory sync or setting check failed")
            finally:
                _automatic_checking = False
            _automatic_next_check = datetime.now(timezone.utc) + timedelta(seconds=interval_seconds)
            changed.set()
            await asyncio.sleep(interval_seconds)
    finally:
        publisher.cancel()
        try:
            await publisher
        except asyncio.CancelledError:
            pass


def _write_automatic_schedule(value: dict[str, Any]) -> None:
    get_supabase().table("app_state").upsert({"key": "zoho_automatic_schedule", "value": value}).execute()


async def _publish_automatic_schedule(changed: asyncio.Event) -> None:
    while True:
        changed.clear()
        value = {
            "next_check_at": _automatic_next_check.isoformat() if _automatic_next_check else None,
            "checking": _automatic_checking,
            "heartbeat_at": datetime.now(timezone.utc).isoformat(),
        }
        try:
            await asyncio.to_thread(_write_automatic_schedule, value)
        except Exception:
            logger.exception("Could not publish automatic Zoho sync schedule")
        try:
            await asyncio.wait_for(changed.wait(), timeout=_AUTOMATIC_HEARTBEAT_SECONDS)
        except asyncio.TimeoutError:
            continue


def automatic_sync_schedule() -> dict[str, Any]:
    rows = get_supabase().table("app_state").select("value").eq("key", "zoho_automatic_schedule").limit(1).execute().data
    if rows == []:
        return {"next_check_at": None, "checking": False, "scheduler_online": False}
    if not isinstance(rows, list) or not rows or not isinstance(rows[0].get("value"), dict):
        raise ValueError("Invalid automatic Zoho sync schedule response")
    value = rows[0]["value"]
    if type(value.get("checking")) is not bool or not isinstance(value.get("heartbeat_at"), str):
        raise ValueError("Invalid automatic Zoho sync schedule")
    heartbeat = datetime.fromisoformat(value["heartbeat_at"])
    if heartbeat.tzinfo is None:
        raise ValueError("Automatic Zoho sync heartbeat has no timezone")
    age = (datetime.now(timezone.utc) - heartbeat).total_seconds()
    online = -30 <= age < _AUTOMATIC_HEARTBEAT_TIMEOUT_SECONDS
    next_check = value.get("next_check_at")
    if next_check is not None:
        if not isinstance(next_check, str) or datetime.fromisoformat(next_check).tzinfo is None:
            raise ValueError("Invalid automatic Zoho sync next check")
    return {
        "next_check_at": next_check if online else None,
        "checking": value["checking"] if online else False,
        "scheduler_online": online,
    }


def create_invoice_for_order(
    customer_name: str,
    phone: str,
    email: str | None,
    address: str | None,
    city: str | None,
    notes: str | None,
    line_items: list[dict[str, Any]],
    shipping_charge: float = 0,
    invoice_number: str | None = None,
) -> dict[str, Any]:
    """Creates a real, detailed Zoho Inventory invoice for a website order. Runs
    synchronously — callers on the async request path should wrap this in asyncio.to_thread."""
    settings = get_settings()
    client = ZohoInventoryClient(
        client_id=settings.zoho_client_id,
        client_secret=settings.zoho_client_secret,
        refresh_token=settings.zoho_refresh_token,
        organization_id=settings.zoho_organization_id,
    )
    contact_name = build_online_customer_contact_name(customer_name)
    contact_id = client.get_or_create_contact_id(contact_name)
    return client.create_invoice(
        contact_id=contact_id,
        line_items=line_items,
        customer_name=customer_name,
        phone=phone,
        email=email,
        address=address,
        city=city,
        notes=notes,
        shipping_charge=shipping_charge,
        invoice_number=invoice_number,
    )
