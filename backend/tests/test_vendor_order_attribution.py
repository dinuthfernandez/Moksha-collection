import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from uuid import uuid4

from app.routers import orders
from app.schemas import OrderIn


class VendorOrderAttributionTests(unittest.TestCase):
    def test_order_items_retain_vendor_ownership_without_changing_main_items(self):
        db = MagicMock()
        tables = {name: MagicMock() for name in ("products", "cart_stock_reservations", "orders", "order_items")}
        db.table.side_effect = lambda name: tables[name]
        vendor_id = str(uuid4())
        product_id = str(uuid4())
        main_id = str(uuid4())
        order_id = str(uuid4())
        products = [
            {"id": product_id, "name": "Vendor item", "vendor_id": vendor_id},
            {"id": main_id, "name": "Moksha item", "vendor_id": None},
        ]
        db.table("products").select.return_value.in_.return_value.execute.return_value.data = products
        reservations = db.table("cart_stock_reservations").select.return_value
        reservations.eq.return_value.eq.return_value.gt.return_value.execute.return_value.data = [
            {"product_id": product_id, "quantity": 1}, {"product_id": main_id, "quantity": 2}
        ]
        db.table("orders").insert.return_value.execute.return_value.data = [{"id": order_id, "status": "pending"}]
        db.rpc.return_value.execute.return_value.data = 2
        payload = OrderIn(
            reservation_token=uuid4(), customer_name="Test", phone="1234",
            items=[{"product_id": product_id, "quantity": 1}, {"product_id": main_id, "quantity": 2}],
        )
        settings = SimpleNamespace(zoho_client_id="", zoho_client_secret="", zoho_refresh_token="", zoho_organization_id="")
        with patch.object(orders, "get_supabase", return_value=db), \
             patch.object(orders, "validate_zoho_inventory_connection"), \
             patch.object(orders, "get_current_coupons", return_value=[]), \
             patch.object(orders, "select_coupon", return_value=None), \
             patch.object(orders, "calculate_coupon_discount", return_value=0), \
             patch.object(orders, "effective_price", return_value=1.0), \
             patch.object(orders, "_get_delivery_charge", return_value=0), \
             patch.object(orders, "get_settings", return_value=settings), \
             patch.object(orders, "push_online_order"):
            result = asyncio.run(orders.create_order(payload, {"id": "test-customer"}))
        inserted = [call.args[0] for call in db.table("order_items").insert.call_args_list]
        self.assertEqual(result["id"], order_id)
        self.assertEqual(inserted[0]["vendor_id"], vendor_id)
        self.assertNotIn("vendor_id", inserted[1])
