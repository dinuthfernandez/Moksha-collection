import json
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from uuid import UUID

from fastapi import FastAPI
from fastapi.testclient import TestClient
from postgrest.exceptions import APIError

from app.deps import get_current_admin
from app.routers import vendors, wishlists
from app.services import vendor_deletion, vendor_management_schema
from app.services.vendor_creator_stock import CreatorStockError

VENDOR_ID = "c1be5a0e-bb4f-4efb-96f1-5d177fa93801"
OTHER_ID = "b1be5a0e-bb4f-4efb-96f1-5d177fa93802"


class VendorDeletionTests(unittest.TestCase):
    def test_safety_migration_must_have_exact_revision(self):
        db = MagicMock()
        db.rpc.return_value.execute.return_value.data = "an-old-draft"
        with patch.object(vendor_management_schema, "_missing_logged", False), \
             self.assertLogs(vendor_management_schema.logger, level="WARNING"):
            self.assertFalse(vendor_management_schema.vendor_management_ready(db))
        db.rpc.return_value.execute.return_value.data = "20261211-039-v1"
        self.assertTrue(vendor_management_schema.vendor_management_ready(db))

    def test_missing_safety_revision_disables_store_controls(self):
        db = MagicMock()
        db.rpc.return_value.execute.side_effect = APIError({"message": "Missing function", "code": "PGRST202"})
        with patch.object(vendor_management_schema, "_missing_logged", False), \
             self.assertLogs(vendor_management_schema.logger, level="WARNING"):
            self.assertFalse(vendor_management_schema.vendor_management_ready(db))

    def test_hidden_vendor_product_is_not_shown_in_wishlist(self):
        db = MagicMock()
        wishlist = MagicMock()
        products = MagicMock()
        db.table.side_effect = lambda name: wishlist if name == "customer_wishlists" else products
        wishlist.select.return_value.eq.return_value.order.return_value.execute.return_value.data = [
            {"product_id": "product", "image_url": "old"},
        ]
        products.select.return_value.in_.return_value.execute.return_value.data = [
            {"id": "product", "vendor_id": VENDOR_ID, "is_active": False},
        ]
        with patch.object(wishlists, "get_supabase", return_value=db):
            self.assertEqual(wishlists.list_wishlist({"id": "customer"}), [])

    def test_requires_admin(self):
        app = FastAPI()
        app.include_router(vendors.router)
        with patch.object(vendors, "delete_vendor") as delete:
            response = TestClient(app).delete(f"/admin/vendors/{VENDOR_ID}")
        self.assertEqual(response.status_code, 401)
        delete.assert_not_called()

    def test_ongoing_order_blocks_deletion(self):
        app = FastAPI()
        app.include_router(vendors.router)
        app.dependency_overrides[get_current_admin] = lambda: True
        error = APIError({"message": "vendor_has_ongoing_orders", "code": "P0001"})
        with patch.object(vendors, "get_supabase", return_value=MagicMock()), \
             patch.object(vendors, "vendor_management_ready", return_value=True), \
             patch.object(vendors, "delete_vendor", side_effect=error):
            response = TestClient(app).delete(f"/admin/vendors/{VENDOR_ID}")
        self.assertEqual(response.status_code, 409)
        self.assertIn("ongoing orders", response.json()["detail"])

    def test_safety_wait_is_reported_as_pending(self):
        app = FastAPI()
        app.include_router(vendors.router)
        app.dependency_overrides[get_current_admin] = lambda: True
        with patch.object(vendors, "get_supabase", return_value=MagicMock()), \
             patch.object(vendors, "vendor_management_ready", return_value=True), \
             patch.object(vendors, "delete_vendor", return_value="waiting"):
            response = TestClient(app).delete(f"/admin/vendors/{VENDOR_ID}")
        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.json(), {"status": "waiting"})

    def test_delete_is_disabled_until_safety_migration_is_installed(self):
        app = FastAPI()
        app.include_router(vendors.router)
        app.dependency_overrides[get_current_admin] = lambda: True
        with patch.object(vendors, "get_supabase", return_value=MagicMock()), \
             patch.object(vendors, "vendor_management_ready", return_value=False), \
             patch.object(vendors, "delete_vendor") as delete:
            response = TestClient(app).delete(f"/admin/vendors/{VENDOR_ID}")
        self.assertEqual(response.status_code, 503)
        delete.assert_not_called()

    def test_creator_lookup_checks_vendor_on_every_page(self):
        pages = [
            ({"code": 3000, "data": [{"ID": "123", "Vendor_ID": VENDOR_ID}]}, "next"),
            ({"code": 3000, "data": [{"ID": "456", "Vendor_ID": OTHER_ID}]}, None),
        ]
        with patch.object(vendor_deletion, "_base_url", return_value="https://example.test"), \
             patch.object(vendor_deletion, "_request_with_cursor", side_effect=pages):
            with self.assertRaises(CreatorStockError):
                vendor_deletion._creator_records(VENDOR_ID)

    def test_creator_deletion_is_scoped_and_verifies_absence(self):
        db = MagicMock()
        db.rpc.return_value.execute.return_value.data = True
        with patch.object(vendor_deletion, "_base_url", return_value="https://example.test"), \
             patch.object(vendor_deletion, "_creator_records", side_effect=[{"123", "456"}, {"456"}, set()]), \
             patch.object(vendor_deletion, "_request", return_value={"code": 3000}) as request:
            ids = vendor_deletion._delete_creator_records(db, VENDOR_ID, "token", {"123"})
        self.assertEqual(ids, {"123", "456"})
        self.assertEqual(request.call_count, 2)
        for call in request.call_args_list:
            payload = json.loads(call.kwargs["data"])
            self.assertEqual(payload["criteria"], f'Vendor_ID == "{VENDOR_ID}"')
            self.assertEqual(call.kwargs["method"], "DELETE")
            self.assertIn("process_until_limit=true", call.args[0])

    def test_creator_deletion_stops_when_no_progress_is_made(self):
        db = MagicMock()
        db.rpc.return_value.execute.return_value.data = True
        with patch.object(vendor_deletion, "_base_url", return_value="https://example.test"), \
             patch.object(vendor_deletion, "_creator_records", side_effect=[{"123"}, {"123"}]), \
             patch.object(vendor_deletion, "_request", return_value={"code": 3000}):
            with self.assertRaises(CreatorStockError):
                vendor_deletion._delete_creator_records(db, VENDOR_ID, "token", set())

    def test_reassigned_creator_record_blocks_cleanup(self):
        db = MagicMock()
        db.rpc.return_value.execute.return_value.data = True
        with patch.object(vendor_deletion, "_base_url", return_value="https://example.test"), \
             patch.object(vendor_deletion, "_creator_records", return_value=set()), \
             patch.object(vendor_deletion, "_request", return_value={
                 "code": 3000, "data": [{"ID": "123", "Vendor_ID": OTHER_ID}],
             }) as request:
            with self.assertRaises(CreatorStockError):
                vendor_deletion._delete_creator_records(db, VENDOR_ID, "token", {"123"})
        self.assertEqual(request.call_count, 1)
        self.assertNotEqual(request.call_args.kwargs.get("method"), "DELETE")

    def test_failure_releases_lease_without_finalizing(self):
        db = MagicMock()
        def rpc(name, *args):
            value = {"token": "token", "creator_ids": ["123"]} if name == "begin_vendor_deletion" else True
            return SimpleNamespace(execute=lambda: SimpleNamespace(data=value))
        db.rpc.side_effect = rpc
        with patch.object(vendor_deletion, "get_supabase", return_value=db), \
             patch.object(vendor_deletion, "invalidate_catalog"), \
             patch.object(vendor_deletion, "_delete_creator_records", side_effect=CreatorStockError("denied")), \
             self.assertLogs(vendor_deletion.logger, level="ERROR"):
            with self.assertRaises(CreatorStockError):
                vendor_deletion.delete_vendor(UUID(VENDOR_ID))
        name, arguments = db.rpc.call_args.args
        self.assertEqual(name, "finish_vendor_deletion")
        self.assertIsNotNone(arguments["p_error"])

    def test_success_cleans_only_vendor_and_owned_creator_folders(self):
        db = MagicMock()
        def rpc(name, *args):
            value = {"token": "token", "creator_ids": ["123"]} if name == "begin_vendor_deletion" else True
            return SimpleNamespace(execute=lambda: SimpleNamespace(data=value))
        db.rpc.side_effect = rpc
        with patch.object(vendor_deletion, "get_supabase", return_value=db), \
             patch.object(vendor_deletion, "invalidate_catalog"), \
             patch.object(vendor_deletion, "_delete_creator_records", return_value={"123", "456"}), \
             patch.object(vendor_deletion, "_order_image_paths", return_value={"creator-123/order.jpg"}), \
             patch.object(vendor_deletion, "_clear_folder") as clean:
            self.assertEqual(vendor_deletion.delete_vendor(UUID(VENDOR_ID)), "deleted")
        self.assertEqual([(call.args[1], call.args[2]) for call in clean.call_args_list], [
            ("vendor-logos", VENDOR_ID), ("vendor-requests", VENDOR_ID),
            ("product-images", "creator-123"), ("product-images", "creator-456"),
        ])
        self.assertEqual(clean.call_args_list[2].args[-1], {"creator-123/order.jpg"})
        self.assertIsNone(db.rpc.call_args.args[1]["p_error"])

    def test_cleanup_keeps_images_referenced_by_order_history(self):
        db = MagicMock()
        db.rpc.return_value.execute.return_value.data = True
        bucket = db.storage.from_.return_value
        bucket.list.return_value = [
            {"id": "1", "name": "order.jpg"}, {"id": "2", "name": "unused.jpg"},
        ]
        bucket.remove.return_value = [{"name": "unused.jpg"}]
        vendor_deletion._clear_folder(
            db, "product-images", "creator-123", VENDOR_ID, "token", {"creator-123/order.jpg"},
        )
        bucket.remove.assert_called_once_with(["creator-123/unused.jpg"])


if __name__ == "__main__":
    unittest.main()
