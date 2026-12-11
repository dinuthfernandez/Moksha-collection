import unittest
from unittest.mock import MagicMock, patch

from app.services import order_inventory


class VendorOrderRestockTests(unittest.TestCase):
    def test_vendor_items_are_left_to_the_durable_restock_queue(self):
        db = MagicMock()
        client = MagicMock()
        order_inventory._restock_items(db, client, "order", [
            {"id": "item", "product_id": "product", "vendor_id": "vendor", "quantity": 2}
        ])
        db.table.assert_not_called()
        client.adjust_stock.assert_not_called()

    def test_main_items_keep_inventory_restock_behavior(self):
        db = MagicMock()
        db.table.return_value.select.return_value.eq.return_value.limit.return_value.execute.return_value.data = [
            {"stock_quantity": 1, "zoho_item_id": "inventory-item", "vendor_id": None}
        ]
        client = MagicMock()
        with patch.object(order_inventory, "invalidate_catalog"):
            order_inventory._restock_items(db, client, "order", [
                {"id": "item", "product_id": "product", "quantity": 2}
            ])
        db.table.return_value.update.assert_called_once_with({"stock_quantity": 3})
        client.adjust_stock.assert_called_once_with("inventory-item", 2)

    def test_return_failure_does_not_reopen_vendor_items_already_queued(self):
        db = MagicMock()
        table = db.table.return_value
        query = table.update.return_value
        query.eq.return_value.eq.return_value.execute.return_value.data = [
            {"id": "vendor-item", "vendor_id": "vendor"}, {"id": "main-item", "vendor_id": None}
        ]
        with patch.object(order_inventory, "_zoho_client", return_value=None), \
             patch.object(order_inventory, "_restock_items", side_effect=RuntimeError("restock failed")), \
             patch.object(order_inventory, "refresh_order_return_status"):
            with self.assertRaisesRegex(RuntimeError, "restock failed"):
                order_inventory.complete_item_returns(db, "order")
        query.in_.assert_called_once_with("id", ["main-item"])


if __name__ == "__main__":
    unittest.main()
