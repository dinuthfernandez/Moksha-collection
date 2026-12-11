import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
from postgrest.exceptions import APIError

from app.deps import get_current_admin, get_current_vendor
from app.routers import vendors


class VendorStockSaleTests(unittest.TestCase):
    def setUp(self):
        app = FastAPI()
        app.include_router(vendors.router, prefix="/api")
        self.client = TestClient(app)
        self.app = app
        self.db = MagicMock()
        self.db.rpc.return_value.execute.return_value.data = str(uuid4())
        self.vendor_id = str(uuid4())
        self.product_id = str(uuid4())
        self.request_id = str(uuid4())
        self.settings = SimpleNamespace(creator_vendor_stock_operations_enabled=True, creator_vendor_product_sync_enabled=True)

    def test_vendor_session_is_required(self):
        with patch.object(vendors, "get_supabase", return_value=self.db):
            response = self.client.post(f"/api/vendor/products/{self.product_id}/stock-sale", json={
                "quantity": 1, "request_id": self.request_id,
            })
        self.assertEqual(response.status_code, 401)
        self.db.rpc.assert_not_called()

    def test_sale_uses_authenticated_vendor_and_idempotency_key(self):
        self.app.dependency_overrides[get_current_vendor] = lambda: {"id": self.vendor_id}
        with patch.object(vendors, "get_settings", return_value=self.settings), \
             patch.object(vendors, "get_supabase", return_value=self.db), \
             patch.object(vendors, "process_vendor_stock_operation", return_value="completed"):
            response = self.client.post(f"/api/vendor/products/{self.product_id}/stock-sale", json={
                "quantity": 2, "request_id": self.request_id, "vendor_id": str(uuid4()),
            })
        self.assertEqual(response.status_code, 200)
        arguments = self.db.rpc.call_args.args[1]
        self.assertEqual(arguments["p_vendor_id"], self.vendor_id)
        self.assertEqual(arguments["p_delta"], -2)
        self.assertEqual(arguments["p_source_key"], f"vendor-sale:{self.vendor_id}:{self.request_id}")

    def test_pending_sale_is_not_reported_as_completed(self):
        self.app.dependency_overrides[get_current_vendor] = lambda: {"id": self.vendor_id}
        with patch.object(vendors, "get_settings", return_value=self.settings), \
             patch.object(vendors, "get_supabase", return_value=self.db), \
             patch.object(vendors, "process_vendor_stock_operation", return_value="pending"):
            response = self.client.post(f"/api/vendor/products/{self.product_id}/stock-sale", json={
                "quantity": 1, "request_id": self.request_id,
            })
        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.json()["status"], "pending")

    def test_cannot_adjust_another_vendors_product(self):
        self.app.dependency_overrides[get_current_vendor] = lambda: {"id": self.vendor_id}
        self.db.rpc.return_value.execute.side_effect = APIError({"message": "vendor_product_not_found", "code": "P0001"})
        with patch.object(vendors, "get_settings", return_value=self.settings), \
             patch.object(vendors, "get_supabase", return_value=self.db):
            response = self.client.post(f"/api/vendor/products/{self.product_id}/stock-sale", json={
                "quantity": 1, "request_id": self.request_id,
            })
        self.assertEqual(response.status_code, 404)

    def test_stock_issue_retry_requires_admin_and_conflict_status(self):
        operation_id = str(uuid4())
        path = f"/api/admin/vendor-stock-issues/{operation_id}/retry"
        with patch.object(vendors, "get_supabase", return_value=self.db):
            self.assertEqual(self.client.post(path).status_code, 401)
        self.db.table.assert_not_called()
        self.app.dependency_overrides[get_current_admin] = lambda: {"id": "admin"}
        self.db.table.return_value.update.return_value.eq.return_value.eq.return_value.execute.return_value.data = []
        with patch.object(vendors, "get_settings", return_value=self.settings), \
             patch.object(vendors, "get_supabase", return_value=self.db):
            self.assertEqual(self.client.post(path).status_code, 409)
        query = self.db.table.return_value.update.return_value
        query.eq.return_value.eq.assert_called_once_with("status", "conflict")

    def test_stock_issue_view_does_not_query_uninstalled_tables_when_disabled(self):
        self.app.dependency_overrides[get_current_admin] = lambda: {"id": "admin"}
        self.settings.creator_vendor_stock_operations_enabled = False
        with patch.object(vendors, "get_settings", return_value=self.settings), \
             patch.object(vendors, "get_supabase", return_value=self.db):
            response = self.client.get("/api/admin/vendor-stock-issues")
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json()["enabled"])
        self.db.table.assert_not_called()


if __name__ == "__main__":
    unittest.main()
