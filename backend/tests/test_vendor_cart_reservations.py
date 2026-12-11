import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from app.services import cart_reservations as cart


class VendorCartReservationTests(unittest.TestCase):
    def setUp(self):
        self.db = MagicMock()
        self.product_query = self.db.table.return_value.select.return_value.eq.return_value.limit.return_value.execute.return_value
        self.product_query.data = [{"vendor_id": "vendor"}]
        self.db.rpc.return_value.execute.return_value.data = [{
            "operation_id": "operation", "reserved_quantity": 2, "expires_at": "later", "stock_quantity": 3,
        }]
        self.settings = SimpleNamespace(creator_vendor_stock_operations_enabled=True, creator_vendor_product_sync_enabled=True)

    def test_vendor_hold_waits_for_creator_update(self):
        with patch.object(cart, "get_supabase", return_value=self.db), \
             patch.object(cart, "get_settings", return_value=self.settings), \
             patch.object(cart, "invalidate_catalog"), \
             patch.object(cart, "process_vendor_stock_operation", return_value="completed") as process, \
             patch.object(cart, "_zoho_client") as inventory:
            result = cart.set_cart_product_reservation("cart", "product", 2)
        self.assertEqual((result["quantity"], result["stock_quantity"]), (2, 3))
        process.assert_called_once_with("operation")
        inventory.assert_not_called()
        self.assertEqual(self.db.rpc.call_args.args[0], "set_vendor_cart_stock_reservation")

    def test_pending_or_conflicting_vendor_hold_is_not_reported_as_success(self):
        for status in ("pending", "conflict"):
            with self.subTest(status=status), \
                 patch.object(cart, "get_supabase", return_value=self.db), \
                 patch.object(cart, "get_settings", return_value=self.settings), \
                 patch.object(cart, "invalidate_catalog"), \
                 patch.object(cart, "process_vendor_stock_operation", return_value=status):
                with self.assertRaises(cart.ReservationError):
                    cart.set_cart_product_reservation("cart", "product", 2)

    def test_release_is_confirmed_after_database_commits_even_if_creator_is_pending(self):
        self.db.rpc.return_value.execute.return_value.data = [{
            "operation_id": "operation", "reserved_quantity": 0, "expires_at": None, "stock_quantity": 4,
        }]
        for status in ("pending", "conflict"):
            with self.subTest(status=status), \
                 patch.object(cart, "get_supabase", return_value=self.db), \
                 patch.object(cart, "get_settings", return_value=self.settings), \
                 patch.object(cart, "invalidate_catalog"), \
                 patch.object(cart, "process_vendor_stock_operation", return_value=status):
                result = cart.set_cart_product_reservation("cart", "product", 0)
                self.assertEqual(result["quantity"], 0)
                self.assertTrue(result["sync_pending"])

    def test_main_product_continues_using_inventory_adjustment(self):
        self.product_query.data = [{"vendor_id": None}]
        self.db.rpc.return_value.execute.return_value.data = [{
            "delta_quantity": 2, "zoho_item_id": "inventory-item", "reserved_quantity": 2,
            "expires_at": "later", "stock_quantity": 3,
        }]
        client = MagicMock()
        with patch.object(cart, "get_supabase", return_value=self.db), \
             patch.object(cart, "_zoho_client", return_value=client), \
             patch.object(cart, "invalidate_catalog"):
            result = cart.set_cart_product_reservation("cart", "product", 2)
        self.assertEqual(result["quantity"], 2)
        client.adjust_stock.assert_called_once_with("inventory-item", -2)
        self.assertEqual(self.db.rpc.call_args.args[0], "set_cart_stock_reservation")


if __name__ == "__main__":
    unittest.main()
