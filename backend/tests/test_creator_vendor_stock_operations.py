import json
import io
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError

from app.services import creator_vendor_stock_operations as operations
from app.services import vendor_creator_stock, zoho_creator
from app.services.vendor_creator_stock import CreatorStockError


class CreatorVendorStockOperationTests(unittest.TestCase):
    def setUp(self):
        self.db = MagicMock()
        self.job = {
            "id": "operation", "product_id": "product", "creator_record_id": "123",
            "previous_stock": 5, "desired_stock": 3, "attempts": 1, "lease_token": "lease",
        }
        self.db.rpc.side_effect = lambda name, *args: SimpleNamespace(
            execute=lambda: SimpleNamespace(data=[self.job] if name == "claim_vendor_stock_operation" else True)
        )
        self.db.table.return_value.select.return_value.eq.return_value.limit.return_value.execute.return_value.data = [
            {"vendor_id": "vendor", "creator_request_id": "request", "creator_record_id": "123"}
        ]
        self.record = {
            "ID": "123", "Vendor_ID": "vendor", "Product_Request_ID": "request",
            "Stock_Status": "Active", "Stock_Quantity": "5",
        }

    def test_change_is_written_and_verified_before_completion(self):
        with patch.object(operations, "get_supabase", return_value=self.db), \
             patch.object(operations, "fetch_creator_record", side_effect=[self.record, {**self.record, "Stock_Quantity": "3"}]), \
             patch.object(operations, "_set_creator_stock") as update:
            self.assertEqual(operations.process_vendor_stock_operation("operation"), "completed")
        update.assert_called_once_with("123", 3)
        self.db.rpc.assert_any_call("finish_vendor_stock_operation", {
            "p_id": "operation", "p_token": "lease", "p_status": "completed", "p_error": None, "p_retry_at": None,
        })

    def test_retry_does_not_repeat_an_already_applied_change(self):
        with patch.object(operations, "get_supabase", return_value=self.db), \
             patch.object(operations, "fetch_creator_record", return_value={**self.record, "Stock_Quantity": "3"}), \
             patch.object(operations, "_set_creator_stock") as update:
            self.assertEqual(operations.process_vendor_stock_operation("operation"), "completed")
        update.assert_not_called()

    def test_unexpected_creator_stock_is_marked_conflict(self):
        with patch.object(operations, "get_supabase", return_value=self.db), \
             patch.object(operations, "fetch_creator_record", return_value={**self.record, "Stock_Quantity": "4"}), \
             patch.object(operations, "_set_creator_stock") as update, \
             self.assertLogs(operations.logger, level="ERROR"):
            self.assertEqual(operations.process_vendor_stock_operation("operation"), "conflict")
        update.assert_not_called()
        self.assertEqual(self.db.rpc.call_args.args[1]["p_status"], "conflict")

    def test_creator_error_is_scheduled_for_retry(self):
        with patch.object(operations, "get_supabase", return_value=self.db), \
             patch.object(operations, "fetch_creator_record", side_effect=CreatorStockError("unavailable")), \
             self.assertLogs(operations.logger, level="ERROR"):
            self.assertEqual(operations.process_vendor_stock_operation("operation"), "pending")
        arguments = self.db.rpc.call_args.args[1]
        self.assertEqual(arguments["p_status"], "pending")
        self.assertIsNotNone(arguments["p_retry_at"])

    def test_creator_patch_updates_only_stock_and_skips_workflows(self):
        with patch.object(operations, "_base_url", return_value="https://creator.example.test"), \
             patch.object(operations, "_request", return_value={"data": {"ID": "123"}}) as send:
            operations._set_creator_stock("123", 3)
        self.assertEqual(send.call_args.kwargs["method"], "PATCH")
        self.assertEqual(json.loads(send.call_args.kwargs["data"]), {
            "data": {"Stock_Quantity": 3}, "skip_workflow": ["all"],
        })

    def test_expired_creator_token_is_refreshed_once_and_request_retried(self):
        error = HTTPError("https://example.test", 401, "Unauthorized", {}, io.BytesIO(b'{"code":1030}'))
        response = MagicMock()
        response.__enter__.return_value = response
        response.read.return_value = b'{"code":3000,"data":[]}'
        response.headers = {}
        with patch.object(vendor_creator_stock, "_token", side_effect=["old", "new"]), \
             patch.object(vendor_creator_stock, "_invalidate_token") as invalidate, \
             patch.object(vendor_creator_stock.request, "urlopen", side_effect=[error, response]) as send:
            result = vendor_creator_stock._request("https://example.test")
        self.assertEqual(result["code"], 3000)
        invalidate.assert_called_once_with("old")
        self.assertEqual(send.call_count, 2)
        self.assertEqual(send.call_args.args[0].get_header("Authorization"), "Zoho-oauthtoken new")

    def test_invalidating_an_old_token_does_not_expire_a_newer_token(self):
        client = SimpleNamespace(access_token="new", token_expires_at=100)
        with patch.object(zoho_creator, "_client", client):
            zoho_creator._invalidate_token("old")
            self.assertEqual(client.token_expires_at, 100)
            zoho_creator._invalidate_token("new")
            self.assertEqual(client.token_expires_at, 0)

    def test_return_job_queues_an_idempotent_stock_restock(self):
        job = {"order_item_id": "item", "lease_token": "lease", "attempts": 1}
        item = {"product_id": "product", "vendor_id": "vendor", "quantity": 2}
        self.db.rpc.side_effect = lambda name, *args: SimpleNamespace(
            execute=lambda: SimpleNamespace(data=[job] if name == "claim_vendor_order_restock" else (
                "operation" if name == "adjust_vendor_stock" else True
            ))
        )
        self.db.table.return_value.select.return_value.eq.return_value.limit.return_value.execute.return_value.data = [item]
        with patch.object(operations, "get_supabase", return_value=self.db), \
             patch.object(operations, "invalidate_catalog"):
            self.assertTrue(operations.process_vendor_order_restock())
        self.db.rpc.assert_any_call("adjust_vendor_stock", {
            "p_product_id": "product", "p_vendor_id": "vendor", "p_delta": 2,
            "p_source_key": "order-restock:item",
        })
        self.assertTrue(self.db.rpc.call_args.args[1]["p_completed"])

    def test_return_job_retries_when_stock_cannot_be_adjusted(self):
        job = {"order_item_id": "item", "lease_token": "lease", "attempts": 1}
        item = {"product_id": "product", "vendor_id": "vendor", "quantity": 2}
        def rpc(name, *args):
            if name == "adjust_vendor_stock":
                raise CreatorStockError("stock synchronization pending")
            return SimpleNamespace(execute=lambda: SimpleNamespace(
                data=[job] if name == "claim_vendor_order_restock" else True
            ))
        self.db.rpc.side_effect = rpc
        self.db.table.return_value.select.return_value.eq.return_value.limit.return_value.execute.return_value.data = [item]
        with patch.object(operations, "get_supabase", return_value=self.db), \
             self.assertLogs(operations.logger, level="ERROR"):
            self.assertTrue(operations.process_vendor_order_restock())
        arguments = self.db.rpc.call_args.args[1]
        self.assertFalse(arguments["p_completed"])
        self.assertEqual(arguments["p_error"], "stock synchronization pending")
        self.assertIsNotNone(arguments["p_retry_at"])


if __name__ == "__main__":
    unittest.main()
