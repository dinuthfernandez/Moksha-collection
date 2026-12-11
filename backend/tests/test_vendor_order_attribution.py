import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from uuid import uuid4

from fastapi import HTTPException

from app.routers import orders
from app.schemas import OrderIn
from app.services import zoho_inventory


class VendorOrderAttributionTests(unittest.TestCase):
    def test_vendor_and_mixed_carts_require_stock_features(self):
        for mixed in (False, True):
            with self.subTest(mixed=mixed):
                db = MagicMock()
                products = [{"id": str(uuid4()), "vendor_id": str(uuid4())}]
                if mixed:
                    products.append({"id": str(uuid4()), "vendor_id": None})
                db.table.return_value.select.return_value.in_.return_value.execute.return_value.data = products
                payload = OrderIn(
                    reservation_token=uuid4(), customer_name="Test", phone="1234",
                    items=[{"product_id": product["id"], "quantity": 1} for product in products],
                )
                with patch.object(orders, "get_supabase", return_value=db), \
                     patch.object(orders, "get_settings", return_value=SimpleNamespace(
                         creator_vendor_product_sync_enabled=False,
                         creator_vendor_stock_operations_enabled=False,
                     )), \
                     patch.object(orders, "validate_zoho_inventory_connection"):
                    with self.assertRaises(HTTPException) as raised:
                        asyncio.run(orders.create_order(payload, {"id": "test-customer"}))
                self.assertEqual(raised.exception.status_code, 503)
                db.table.return_value.insert.assert_not_called()
                db.rpc.assert_not_called()

    def test_vendor_checkout_is_supported_when_stock_features_are_enabled(self):
        settings = SimpleNamespace(
            creator_vendor_product_sync_enabled=True,
            creator_vendor_stock_operations_enabled=True,
        )
        orders._ensure_checkout_supported([{"vendor_id": str(uuid4())}], settings)
        orders._ensure_checkout_supported(
            [{"vendor_id": str(uuid4())}, {"vendor_id": None}], settings
        )

    def test_main_products_are_not_blocked(self):
        orders._ensure_checkout_supported([{"vendor_id": None}, {}])

    def test_invoice_item_must_be_an_active_service(self):
        settings = SimpleNamespace(
            zoho_vendor_invoice_item_id="service", zoho_client_id="id", zoho_client_secret="secret",
            zoho_refresh_token="token", zoho_organization_id="org",
        )
        client = MagicMock()
        with patch.object(zoho_inventory, "get_settings", return_value=settings), \
             patch.object(zoho_inventory, "ZohoInventoryClient", return_value=client):
            for item in (None, {"product_type": "goods", "status": "active"},
                         {"product_type": "service", "status": "inactive"}):
                client.fetch_item.return_value = item
                with self.assertRaises(RuntimeError):
                    zoho_inventory.validate_vendor_invoice_item()
            client.fetch_item.return_value = {"product_type": "service", "status": "active"}
            zoho_inventory.validate_vendor_invoice_item()

    def test_bad_vendor_invoice_configuration_fails_before_creating_order(self):
        db = MagicMock()
        product_id = str(uuid4())
        db.table.return_value.select.return_value.in_.return_value.execute.return_value.data = [
            {"id": product_id, "vendor_id": str(uuid4())}
        ]
        payload = OrderIn(
            reservation_token=uuid4(), customer_name="Test", phone="1234",
            items=[{"product_id": product_id, "quantity": 1}],
        )
        with patch.object(orders, "get_supabase", return_value=db), \
             patch.object(orders, "get_settings", return_value=SimpleNamespace()), \
             patch.object(orders, "validate_zoho_inventory_connection"), \
             patch.object(orders, "_ensure_checkout_supported"), \
             patch.object(orders, "validate_vendor_invoice_item", side_effect=RuntimeError("not configured")):
            with self.assertRaises(HTTPException) as raised:
                asyncio.run(orders.create_order(payload, {"id": "test-customer"}))
        self.assertEqual(raised.exception.status_code, 503)
        db.table.return_value.insert.assert_not_called()
        db.rpc.assert_not_called()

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
            {"id": main_id, "name": "Moksha item", "vendor_id": None, "zoho_item_id": "main-item"},
        ]
        db.table("products").select.return_value.in_.return_value.execute.return_value.data = products
        reservations = db.table("cart_stock_reservations").select.return_value
        reservations.eq.return_value.eq.return_value.gt.return_value.execute.return_value.data = [
            {"product_id": product_id, "quantity": 1}, {"product_id": main_id, "quantity": 2}
        ]
        db.rpc.return_value.execute.return_value.data = {"order": {"id": order_id, "status": "pending"}, "created": True}
        payload = OrderIn(
            reservation_token=uuid4(), customer_name="Test", phone="1234",
            items=[{"product_id": product_id, "quantity": 1}, {"product_id": main_id, "quantity": 2}],
        )
        settings = SimpleNamespace(
            zoho_client_id="id", zoho_client_secret="secret", zoho_refresh_token="token",
            zoho_organization_id="org", zoho_vendor_invoice_item_id="vendor-service",
        )
        with patch.object(orders, "get_supabase", return_value=db), \
             patch.object(orders, "validate_zoho_inventory_connection"), \
             patch.object(orders, "validate_vendor_invoice_item", return_value="vendor-service"), \
             patch.object(orders, "create_invoice_for_order", return_value={"invoice_id": "invoice"}) as invoice, \
             patch.object(orders, "get_current_coupons", return_value=[]), \
             patch.object(orders, "select_coupon", return_value=None), \
             patch.object(orders, "calculate_coupon_discount", return_value=0), \
             patch.object(orders, "effective_price", return_value=1.0), \
             patch.object(orders, "_get_delivery_charge", return_value=0), \
             patch.object(orders, "_ensure_checkout_supported"), \
             patch.object(orders, "get_settings", return_value=settings), \
             patch.object(orders, "push_online_order"):
            result = asyncio.run(orders.create_order(payload, {"id": "test-customer"}))
        arguments = db.rpc.call_args.args[1]
        inserted = arguments["p_items"]
        self.assertEqual(result["id"], order_id)
        self.assertEqual(inserted[0]["vendor_id"], vendor_id)
        self.assertNotIn("vendor_id", inserted[1])
        self.assertEqual(db.rpc.call_args.args[0], "create_vendor_checkout")
        self.assertEqual(arguments["p_cart_id"], str(payload.reservation_token))
        self.assertEqual(arguments["p_expected"], {product_id: 1, main_id: 2})
        invoice.assert_not_called()
        lines = arguments["p_invoice_lines"]
        self.assertEqual([(line["item_id"], line["quantity"]) for line in lines],
                         [("vendor-service", 1), ("main-item", 2)])

    def test_completed_vendor_checkout_retry_uses_rpc_fingerprint(self):
        db = MagicMock()
        tables = {name: MagicMock() for name in ("products", "cart_stock_reservations", "orders", "order_items")}
        db.table.side_effect = lambda name: tables[name]
        product_id, customer_id, order_id = str(uuid4()), str(uuid4()), str(uuid4())
        payload = OrderIn(reservation_token=uuid4(), customer_name="Test", phone="1234",
                          items=[{"product_id": product_id, "quantity": 1}])
        tables["products"].select.return_value.in_.return_value.execute.return_value.data = [
            {"id": product_id, "name": "Vendor item", "price": 5, "vendor_id": str(uuid4())}
        ]
        tables["cart_stock_reservations"].select.return_value.eq.return_value.eq.return_value.gt.return_value.execute.return_value.data = []
        existing_order = {"id": order_id, "status": "pending"}
        db.rpc.return_value.execute.return_value.data = {"order": existing_order, "created": False}
        settings = SimpleNamespace(
            zoho_client_id="id", zoho_client_secret="secret", zoho_refresh_token="token",
            zoho_organization_id="org", zoho_vendor_invoice_item_id="service",
        )
        with patch.object(orders, "get_supabase", return_value=db), \
             patch.object(orders, "get_settings", return_value=settings), \
             patch.object(orders, "validate_zoho_inventory_connection"), \
             patch.object(orders, "validate_vendor_invoice_item", return_value="service"), \
             patch.object(orders, "_ensure_checkout_supported"), \
             patch.object(orders, "get_current_coupons", return_value=[]), \
             patch.object(orders, "select_coupon", return_value=None), \
             patch.object(orders, "calculate_coupon_discount", return_value=0), \
             patch.object(orders, "effective_price", return_value=7.5), \
             patch.object(orders, "_get_delivery_charge", return_value=0):
            result = asyncio.run(orders.create_order(payload, {"id": customer_id}))

        self.assertEqual(result["id"], order_id)
        db.rpc.assert_called_once()
        checkout_args = db.rpc.call_args.args[1]
        self.assertEqual(checkout_args["p_items"][0]["price"], 7.5)
        self.assertEqual(checkout_args["p_order"]["subtotal_amount"], 7.5)
