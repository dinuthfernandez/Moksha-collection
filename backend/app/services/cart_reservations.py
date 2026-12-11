import asyncio
import logging
from datetime import datetime, timedelta, timezone

from ..config import get_settings
from ..database import get_supabase
from .cache import invalidate_catalog
from .creator_vendor_stock_operations import process_vendor_stock_operation
from .zoho_inventory import ZohoInventoryClient

logger = logging.getLogger(__name__)

CART_HOLD_HOURS = 4


class ReservationError(RuntimeError):
    pass


def _zoho_client() -> ZohoInventoryClient:
    settings = get_settings()
    credentials = (
        settings.zoho_client_id,
        settings.zoho_client_secret,
        settings.zoho_refresh_token,
        settings.zoho_organization_id,
    )
    if not all(credentials):
        raise ReservationError("Inventory reservation is unavailable because Zoho is not configured")
    return ZohoInventoryClient(*credentials)


def set_cart_product_reservation(cart_id: str, product_id: str, quantity: int) -> dict:
    supabase = get_supabase()
    products = supabase.table("products").select("vendor_id").eq("id", product_id).limit(1).execute().data or []
    if not products:
        raise ReservationError("product_not_found")
    if products[0].get("vendor_id"):
        settings = get_settings()
        if not settings.creator_vendor_stock_operations_enabled or not settings.creator_vendor_product_sync_enabled:
            raise ReservationError("Vendor stock reservations are not available yet")
        result = supabase.rpc("set_vendor_cart_stock_reservation", {
            "p_cart_id": cart_id, "p_product_id": product_id, "p_quantity": quantity,
            "p_expires_at": (datetime.now(timezone.utc) + timedelta(hours=CART_HOLD_HOURS)).isoformat(),
        }).execute()
        if not result.data:
            raise ReservationError("Could not reserve this vendor product")
        reservation = result.data[0]
        invalidate_catalog()
        operation_id = reservation.get("operation_id")
        sync_pending = False
        if operation_id:
            status = process_vendor_stock_operation(str(operation_id))
            if status == "conflict":
                if quantity == 0:
                    logger.error("Released cart reservation has a conflicting Creator stock operation %s", operation_id)
                    sync_pending = True
                else:
                    raise ReservationError("Vendor stock requires staff review before it can be reserved")
            elif status != "completed":
                if quantity == 0:
                    sync_pending = True
                else:
                    raise ReservationError("Vendor stock is being synchronized. Please wait and try again")
        return {
            "product_id": product_id,
            "quantity": int(reservation["reserved_quantity"]),
            "expires_at": reservation.get("expires_at"),
            "stock_quantity": int(reservation["stock_quantity"]),
            "sync_pending": sync_pending,
        }

    client = _zoho_client()
    result = supabase.rpc(
        "set_cart_stock_reservation",
        {
            "p_cart_id": cart_id,
            "p_product_id": product_id,
            "p_quantity": quantity,
            "p_expires_at": (datetime.now(timezone.utc) + timedelta(hours=CART_HOLD_HOURS)).isoformat(),
        },
    ).execute()
    if not result.data:
        raise ReservationError("Could not reserve this product")
    invalidate_catalog()

    reservation = result.data[0]
    delta = int(reservation.get("delta_quantity") or 0)
    if delta:
        try:
            client.adjust_stock(str(reservation["zoho_item_id"]), -delta)
        except Exception as exc:
            try:
                supabase.rpc(
                    "set_cart_stock_reservation",
                    {
                        "p_cart_id": cart_id,
                        "p_product_id": product_id,
                        "p_quantity": int(reservation.get("previous_quantity") or 0),
                        "p_expires_at": reservation.get("previous_expires_at"),
                    },
                ).execute()
            except Exception:
                logger.exception("Failed to roll back Supabase cart reservation after Zoho adjustment failure")
            raise ReservationError("Zoho Inventory could not reserve this product") from exc

    return {
        "product_id": product_id,
        "quantity": int(reservation.get("reserved_quantity") or 0),
        "expires_at": reservation.get("expires_at"),
        "stock_quantity": int(reservation.get("stock_quantity") or 0),
    }


def release_expired_cart_reservations() -> int:
    supabase = get_supabase()
    result = supabase.rpc("claim_expired_cart_stock_reservations", {"p_limit": 100}).execute()
    reservations = result.data or []
    if not reservations:
        return 0

    client = _zoho_client()
    released = 0
    for reservation in reservations:
        cart_id = str(reservation["cart_id"])
        product_id = str(reservation["product_id"])
        expires_at = reservation["expires_at"]
        try:
            client.adjust_stock(str(reservation["zoho_item_id"]), int(reservation["quantity"]))
        except Exception:
            logger.exception("Zoho failed to release an expired cart stock reservation")
            try:
                supabase.rpc(
                    "unclaim_expired_cart_stock_reservation",
                    {"p_cart_id": cart_id, "p_product_id": product_id, "p_expires_at": expires_at},
                ).execute()
            except Exception:
                logger.exception("Failed to return expired reservation to the retry queue")
            continue

        try:
            completed = supabase.rpc(
                "complete_expired_cart_stock_reservation",
                {"p_cart_id": cart_id, "p_product_id": product_id, "p_expires_at": expires_at},
            ).execute()
            if completed.data is True or completed.data == [True]:
                released += 1
        except Exception:
            logger.exception("Zoho stock was released but Supabase reservation completion failed")
    invalidate_catalog()
    return released


async def cart_reservation_expiry_loop() -> None:
    while True:
        try:
            await asyncio.to_thread(release_expired_cart_reservations)
        except Exception:
            logger.exception("Cart reservation expiry worker failed")
        await asyncio.sleep(30)