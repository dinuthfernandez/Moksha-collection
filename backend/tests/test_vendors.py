import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.deps import get_current_admin, get_current_vendor
from app.routers import vendors
from app import security
from app.services import vendor_creator_stock

VENDOR_ID = "c1be5a0e-bb4f-4efb-96f1-5d177fa93801"
OTHER_ID = "b1be5a0e-bb4f-4efb-96f1-5d177fa93802"


class VendorTests(unittest.TestCase):
    def setUp(self):
        app = FastAPI()
        app.include_router(vendors.router, prefix="/api")
        self.app = app
        self.client = TestClient(app)
        self.db = MagicMock()
        self.db.rpc.return_value.execute.return_value.data = True
        self.db.table.return_value.insert.return_value.execute.return_value.data = [{"id": "request-id"}]
        self.patches = [
            patch.object(vendors, "get_supabase", return_value=self.db),
            patch.object(vendors, "vendor_management_ready", return_value=True),
            patch.object(vendors, "image_bytes", return_value=b"image"),
            patch.object(vendors, "upload_image"),
            patch.object(vendors, "get_settings", return_value=SimpleNamespace(
                zoho_creator_vendor_stock_sync_enabled=True, zoho_client_id="test",
                zoho_client_secret="test", zoho_refresh_token="test",
                zoho_creator_owner="test", zoho_creator_app="test",
            )),
        ]
        for item in self.patches:
            item.start()
            self.addCleanup(item.stop)

    def payload(self):
        return {
            "name": "Silk top", "description": "Handmade", "category": "clothing",
            "material": "Silk", "cost_price": "4.000", "selling_price": "8.500",
            "variants": [{"color": "Red", "size": "M", "quantity": 3, "sku": "R-M", "image": "data:image/jpeg;base64,abc"}],
            "vendor_id": OTHER_ID,
        }

    def test_request_requires_vendor_session(self):
        response = self.client.post("/api/vendor/requests", json=self.payload())
        self.assertEqual(response.status_code, 401)
        self.db.table.assert_not_called()

    def test_request_uses_authenticated_vendor_and_stores_product_data(self):
        self.app.dependency_overrides[get_current_vendor] = lambda: {"id": VENDOR_ID, "categories": ["clothing"]}
        response = self.client.post("/api/vendor/requests", json=self.payload())
        self.assertEqual(response.status_code, 201)
        values = self.db.table.return_value.insert.call_args.args[0]
        self.assertEqual(values["vendor_id"], VENDOR_ID)
        self.assertEqual(values["cost_price"], "4.000")
        self.assertEqual(values["variants"][0]["quantity"], 3)
        self.assertTrue(values["image_paths"][0].startswith(VENDOR_ID + "/"))
        self.assertEqual(values["variants"][0]["image_path"], values["image_paths"][0])
        self.assertNotIn("image", values["variants"][0])

    def test_each_variant_requires_a_photo(self):
        self.app.dependency_overrides[get_current_vendor] = lambda: {"id": VENDOR_ID, "categories": ["clothing"]}
        payload = self.payload()
        payload["variants"].append({"color": "Blue", "size": "L", "quantity": 2, "sku": ""})
        response = self.client.post("/api/vendor/requests", json=payload)
        self.assertEqual(response.status_code, 422)
        self.db.table.assert_not_called()

    def test_vendor_cannot_request_another_category(self):
        self.app.dependency_overrides[get_current_vendor] = lambda: {"id": VENDOR_ID, "categories": ["saree"]}
        response = self.client.post("/api/vendor/requests", json=self.payload())
        self.assertEqual(response.status_code, 422)
        self.db.table.assert_not_called()

    def test_failed_image_upload_is_cleaned_before_releasing_guard(self):
        self.app.dependency_overrides[get_current_vendor] = lambda: {"id": VENDOR_ID, "categories": ["clothing"]}
        with patch.object(vendors, "upload_image", side_effect=RuntimeError("upload failed")), \
             self.assertLogs(vendors.logger, level="ERROR"), self.assertRaises(RuntimeError):
            self.client.post("/api/vendor/requests", json=self.payload())
        self.db.storage.from_.return_value.remove.assert_called_once()
        self.assertEqual(self.db.rpc.call_args.args[0], "finish_vendor_request_upload")

    def test_ambiguous_request_insert_retains_images_and_guard(self):
        self.app.dependency_overrides[get_current_vendor] = lambda: {"id": VENDOR_ID, "categories": ["clothing"]}
        self.db.table.return_value.insert.return_value.execute.side_effect = RuntimeError("connection lost")
        with self.assertLogs(vendors.logger, level="ERROR"), self.assertRaises(RuntimeError):
            self.client.post("/api/vendor/requests", json=self.payload())
        self.db.storage.from_.return_value.remove.assert_not_called()
        self.assertEqual(self.db.rpc.call_args.args[0], "begin_vendor_request_upload")

    def test_admin_creation_requires_admin_auth(self):
        response = self.client.post("/api/admin/vendors", json={
            "username": "shop", "password": "a-strong-password", "store_name": "Store",
            "description": "Our shop", "categories": ["clothing"], "logo": "abc",
        })
        self.assertEqual(response.status_code, 401)
        self.db.table.assert_not_called()

    def test_dashboard_scopes_all_private_queries_to_vendor(self):
        vendor = {"id": VENDOR_ID, "categories": ["clothing"]}
        self.app.dependency_overrides[get_current_vendor] = lambda: vendor
        with patch.object(vendors, "visit_summary", return_value={"total": 0, "daily": []}):
            response = self.client.get("/api/vendor/dashboard")
        self.assertEqual(response.status_code, 200)
        for table in ("products", "order_items", "vendor_product_requests"):
            query = self.db.table(table).select.return_value
            query.eq.assert_any_call("vendor_id", VENDOR_ID)

    def test_vendor_token_cannot_be_used_as_customer_or_admin(self):
        settings = SimpleNamespace(jwt_secret_key="test-key-with-at-least-32-bytes-long", jwt_algorithm="HS256")
        with patch.object(security, "get_settings", return_value=settings):
            token = security.create_vendor_token(VENDOR_ID)
            self.assertEqual(security.vendor_token_subject(token), VENDOR_ID)
            self.assertIsNone(security.decode_access_token(token))
            self.assertFalse(security.is_valid_admin_token(token))

    def test_repeated_visit_uses_vendor_and_session_as_idempotency_key(self):
        self.db.table.return_value.select.return_value.eq.return_value.eq.return_value.eq.return_value.limit.return_value.execute.return_value.data = [{"id": VENDOR_ID}]
        response = self.client.post(f"/api/stores/{VENDOR_ID}/visits", json={"session_id": OTHER_ID})
        self.assertEqual(response.status_code, 202)
        self.db.table.return_value.upsert.assert_called_once_with(
            {"vendor_id": VENDOR_ID, "session_id": OTHER_ID}, on_conflict="vendor_id,session_id", ignore_duplicates=True
        )

    def test_product_review_routes_require_admin(self):
        for method, path, body in [
            ("get", "/api/admin/vendor-requests", None),
            ("get", f"/api/admin/vendor-requests/{VENDOR_ID}", None),
            ("post", f"/api/admin/vendor-requests/{VENDOR_ID}/review", {"decision": "approved"}),
        ]:
            with self.subTest(path=path):
                response = getattr(self.client, method)(path, **({"json": body} if body else {}))
                self.assertEqual(response.status_code, 401)
        self.db.table.assert_not_called()

    def test_approval_atomically_queues_creator_jobs_without_publishing(self):
        self.app.dependency_overrides[get_current_admin] = lambda: True
        self.db.table.return_value.select.return_value.eq.return_value.limit.return_value.execute.return_value.data = [
            {"status": "pending", "variants": [{"image_path": "one.jpg"}]}
        ]
        self.db.rpc.return_value.execute.return_value.data = True
        response = self.client.post(f"/api/admin/vendor-requests/{VENDOR_ID}/review", json={"decision": "approved"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "approved")
        self.db.table.assert_called_once_with("vendor_product_requests")
        self.db.rpc.assert_called_once_with("approve_vendor_request_for_creator", {"p_request_id": VENDOR_ID})

    def test_approval_rejects_legacy_requests_without_variant_photos(self):
        self.app.dependency_overrides[get_current_admin] = lambda: True
        self.db.table.return_value.select.return_value.eq.return_value.limit.return_value.execute.return_value.data = [
            {"status": "pending", "variants": [{"color": "Red"}]}
        ]
        response = self.client.post(f"/api/admin/vendor-requests/{VENDOR_ID}/review", json={"decision": "approved"})
        self.assertEqual(response.status_code, 422)
        self.db.rpc.assert_not_called()

    def test_rejection_requires_reason_and_conflicts_are_reported(self):
        self.app.dependency_overrides[get_current_admin] = lambda: True
        path = f"/api/admin/vendor-requests/{VENDOR_ID}/review"
        self.assertEqual(self.client.post(path, json={"decision": "rejected", "reason": "  "}).status_code, 422)
        self.db.table.assert_not_called()
        update = self.db.table.return_value.update.return_value
        update.eq.return_value.eq.return_value.execute.return_value.data = []
        self.assertEqual(self.client.post(path, json={"decision": "rejected", "reason": "Blurry images"}).status_code, 409)
        self.assertEqual(self.db.table.return_value.update.call_args.args[0]["rejection_reason"], "Blurry images")

    def test_admin_detail_signs_private_images_without_returning_paths(self):
        self.app.dependency_overrides[get_current_admin] = lambda: True
        self.db.table.return_value.select.return_value.eq.return_value.limit.return_value.execute.return_value.data = [{
            "id": VENDOR_ID, "image_paths": ["vendor/request/0.jpg"], "name": "Top", "status": "pending",
            "variants": [{"image_path": "vendor/request/0.jpg"}],
        }]
        self.db.storage.from_.return_value.create_signed_url.return_value = {"signedURL": "https://example.test/signed"}
        response = self.client.get(f"/api/admin/vendor-requests/{VENDOR_ID}")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["image_urls"], ["https://example.test/signed"])
        self.assertNotIn("image_paths", response.json())
        self.assertNotIn("image_path", response.json()["variants"][0])
        self.assertEqual(response.json()["variants"][0]["image_url"], "https://example.test/signed")
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.db.storage.from_.assert_called_with("vendor-requests")
        self.db.storage.from_.return_value.create_signed_url.assert_called_once_with("vendor/request/0.jpg", 900)


class CreatorStockTests(unittest.TestCase):
    def setUp(self):
        self.db = MagicMock()
        self.job = {"request_id": VENDOR_ID, "variant_index": 0, "lease_token": OTHER_ID, "attempts": 1}
        self.db.rpc.return_value.execute.return_value.data = [self.job]
        self.db.table.return_value.select.return_value.eq.return_value.limit.return_value.execute.return_value.data = [{
            "id": VENDOR_ID, "vendor_id": OTHER_ID, "name": "Top", "description": "Description",
            "category": "clothing", "material": "Silk", "cost_price": "1.234", "selling_price": "2.345",
            "status": "approved", "vendors": {"store_name": "Shop"},
            "variants": [{"color": "Red", "size": "M", "quantity": 3, "sku": "", "image_path": "photo.jpg"}],
        }]
        self.db.storage.from_.return_value.download.return_value = b"jpeg"
        self.db.table.return_value.update.return_value.eq.return_value.eq.return_value.eq.return_value.execute.return_value.data = [self.job]

    def test_creates_one_record_and_uploads_one_photo(self):
        with patch.object(vendor_creator_stock, "get_supabase", return_value=self.db), \
             patch.object(vendor_creator_stock, "_find_record", side_effect=[None, {"ID": "1", "Product_Image": []}, {"ID": "1", "Product_Image": ["photo"]}]), \
             patch.object(vendor_creator_stock, "_create_record") as create, \
             patch.object(vendor_creator_stock, "_upload_image") as upload:
            self.assertTrue(vendor_creator_stock.sync_one_job())
        self.assertEqual(create.call_args.args[1]["quantity"], 3)
        self.assertEqual(create.call_args.args[2], f"{VENDOR_ID}:0")
        upload.assert_called_once_with("1", b"jpeg")
        self.assertEqual(self.db.table.return_value.update.call_args.args[0]["status"], "completed")

    def test_retry_reuses_existing_record_and_photo(self):
        with patch.object(vendor_creator_stock, "get_supabase", return_value=self.db), \
             patch.object(vendor_creator_stock, "_find_record", return_value={"ID": "1", "Product_Image": ["photo"]}), \
             patch.object(vendor_creator_stock, "_create_record") as create, \
             patch.object(vendor_creator_stock, "_upload_image") as upload:
            self.assertTrue(vendor_creator_stock.sync_one_job())
        create.assert_not_called()
        upload.assert_not_called()
        self.assertEqual(self.db.table.return_value.update.call_args.args[0]["status"], "completed")

    def test_failure_is_recorded_for_retry(self):
        with patch.object(vendor_creator_stock, "get_supabase", return_value=self.db), \
             patch.object(vendor_creator_stock, "_find_record", side_effect=vendor_creator_stock.CreatorStockError("Creator unavailable")):
            self.assertTrue(vendor_creator_stock.sync_one_job())
        update = self.db.table.return_value.update.call_args.args[0]
        self.assertEqual(update["status"], "failed")
        self.assertEqual(update["last_error"], "Creator unavailable")


if __name__ == "__main__":
    unittest.main()
