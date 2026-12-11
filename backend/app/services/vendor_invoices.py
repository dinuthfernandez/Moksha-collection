import asyncio
import logging
from datetime import datetime, timedelta, timezone

from ..config import get_settings
from ..database import get_supabase
from .zoho_inventory import ZohoInventoryClient, build_online_customer_contact_name

logger = logging.getLogger(__name__)


def process_vendor_invoice() -> bool:
    db = get_supabase()
    jobs = db.rpc("claim_vendor_invoice_job").execute().data or []
    if not jobs:
        return False
    job = jobs[0]
    order_id = str(job["order_id"])
    expected_number = f"WEB-{order_id}"
    invoice_id = None
    invoice_number = None
    voided = False
    message = None
    retry_at = None
    try:
        rows = db.table("orders").select("*").eq("id", order_id).limit(1).execute().data or []
        if len(rows) != 1:
            raise RuntimeError("Order is unavailable")
        order = rows[0]
        items = db.table("order_items").select("return_status").eq("order_id", order_id).execute().data or []
        if not items:
            raise RuntimeError("Order has no items")
        should_void = order["status"] == "cancelled" or all(
            item.get("return_status") == "completed" for item in items
        )
        if not should_void and not str(order.get("email") or "").strip():
            raise RuntimeError("Customer email is missing; the invoice cannot be sent")
        settings = get_settings()
        client = ZohoInventoryClient(
            settings.zoho_client_id, settings.zoho_client_secret, settings.zoho_refresh_token,
            settings.zoho_organization_id,
        )
        if order.get("zoho_invoice_id"):
            invoice = client.fetch_invoice(str(order["zoho_invoice_id"]))
        else:
            invoice = client.find_invoice_by_number(expected_number)
        if invoice is None and not should_void:
            contact_id = client.get_or_create_vendor_invoice_contact_id(
                build_online_customer_contact_name(order["customer_name"]), order_id
            )
            invoice = client.create_invoice(
                contact_id=contact_id, line_items=job["line_items"],
                customer_name=order["customer_name"], phone=order["phone"], email=order.get("email"),
                address=order.get("address"), city=order.get("city"), notes=order.get("notes"),
                shipping_charge=float(order.get("delivery_charge") or 0), invoice_number=expected_number,
            )
        if invoice is not None:
            found_id = str(invoice.get("invoice_id") or "")
            found_number = str(invoice.get("invoice_number") or "")
            if not found_id or found_number != expected_number:
                raise RuntimeError("Zoho invoice did not match the order")
            invoice_id, invoice_number = found_id, found_number
            if should_void:
                invoice = client.fetch_invoice(invoice_id)
                if invoice.get("status") != "void":
                    client.void_invoice(invoice_id)
                    invoice = client.fetch_invoice(invoice_id)
                if invoice.get("status") != "void":
                    raise RuntimeError("Zoho invoice void was not confirmed")
                voided = True
            else:
                invoice = client.fetch_invoice(invoice_id)
                status = invoice.get("status")
                if status == "void":
                    raise RuntimeError("Zoho invoice is void while the website order is active")
                if status not in {"sent", "viewed", "paid", "partially_paid", "overdue", "unpaid"}:
                    client.email_invoice(invoice_id, order["email"])
    except Exception as exc:
        logger.exception("Vendor invoice processing failed for order %s", order_id)
        message = f"Invoice processing failed ({type(exc).__name__}); check server logs"
        delay = min(3600, 30 * (2 ** min(int(job["attempts"]), 7)))
        retry_at = (datetime.now(timezone.utc) + timedelta(seconds=delay)).isoformat()
    result = db.rpc("finish_vendor_invoice_job", {
        "p_order_id": order_id, "p_token": job["lease_token"], "p_generation": job["generation"],
        "p_invoice_id": invoice_id or None, "p_invoice_number": invoice_number or None,
        "p_voided": voided, "p_error": message, "p_retry_at": retry_at,
    }).execute().data
    if result is not True:
        raise RuntimeError("Vendor invoice lease was lost before recording its result")
    return True


async def vendor_invoice_loop() -> None:
    while True:
        try:
            processed = await asyncio.to_thread(process_vendor_invoice)
        except Exception:
            logger.exception("Vendor invoice worker failed")
            processed = False
        if not processed:
            await asyncio.sleep(5)
