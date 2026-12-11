import unittest
from unittest.mock import MagicMock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.routers import products


class ProductLookupTests(unittest.TestCase):
    def setUp(self):
        app = FastAPI()
        app.include_router(products.router, prefix="/api")
        self.client = TestClient(app)
        self.db = MagicMock()
        self.query = self.db.table.return_value.select.return_value.eq.return_value
        self.record = {
            "id": "c1be5a0e-bb4f-4efb-96f1-5d177fa93801",
            "name": "Test dress",
            "slug": "test-dress",
            "is_active": True,
            "price": 5,
            "stock_quantity": 1,
        }
        self.query.limit.return_value.execute.return_value.data = [self.record]
        self.db_patch = patch.object(products, "get_supabase", return_value=self.db)
        self.cache_patch = patch.object(products, "cached", side_effect=lambda key, ttl, loader: loader())
        self.db_patch.start()
        self.cache_patch.start()
        self.addCleanup(self.db_patch.stop)
        self.addCleanup(self.cache_patch.stop)

    def test_lookup_by_id_and_slug(self):
        for path, field, value in [
            (f"/api/products/by-id/{self.record['id']}", "id", self.record["id"]),
            ("/api/products/test-dress", "slug", "test-dress"),
        ]:
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json()["slug"], "test-dress")
                self.db.table.return_value.select.return_value.eq.assert_called_with(field, value)

    def test_unavailable_and_invalid_ids(self):
        self.query.limit.return_value.execute.return_value.data = []
        self.assertEqual(self.client.get(f"/api/products/by-id/{self.record['id']}").status_code, 404)
        self.assertEqual(self.client.get("/api/products/by-id/not-a-uuid").status_code, 422)
        self.query.limit.return_value.execute.return_value.data = [{**self.record, "is_active": False}]
        self.assertEqual(self.client.get(f"/api/products/by-id/{self.record['id']}").status_code, 404)

    def test_internal_items_cannot_be_opened_by_slug_or_id(self):
        for sku in ("DELIVERY", "test-clip"):
            self.query.limit.return_value.execute.return_value.data = [{**self.record, "zoho_sku": sku}]
            for path in (f"/api/products/by-id/{self.record['id']}", "/api/products/test-dress"):
                with self.subTest(sku=sku, path=path):
                    self.assertEqual(self.client.get(path).status_code, 404)

    def test_variants_are_loaded_by_group_name_not_website_serial(self):
        self.query.limit.return_value.execute.return_value.data = [
            {**self.record, "zoho_group_name": "Silk, blue", "website_serial": "old-serial"}
        ]
        siblings = [
            self.record,
            {**self.record, "id": "other", "slug": "other", "name": "Other size"},
        ]
        with patch.object(products, "load_product_group_members", return_value=siblings) as load:
            response = self.client.get("/api/products/test-dress")
        self.assertEqual(response.status_code, 200)
        self.assertEqual([item["id"] for item in response.json()["variants"]], [self.record["id"], "other"])
        load.assert_called_once_with(self.db, "Silk, blue")

    def test_no_group_name_does_not_use_website_serial(self):
        self.query.limit.return_value.execute.return_value.data = [{**self.record, "website_serial": "old-serial"}]
        with patch.object(products, "load_product_group_members") as load:
            response = self.client.get("/api/products/test-dress")
        self.assertEqual(response.json()["variants"], [])
        load.assert_not_called()

    def test_vendor_variants_use_vendor_request_not_zoho_group(self):
        self.query.limit.return_value.execute.return_value.data = [
            {**self.record, "vendor_id": "vendor", "creator_request_id": "request", "zoho_group_name": "other"}
        ]
        siblings = [self.record, {**self.record, "id": "other", "slug": "other", "size": "large", "color": "red"}]
        with patch.object(products, "load_vendor_product_group_members", return_value=siblings) as vendor_load, \
             patch.object(products, "load_product_group_members") as inventory_load:
            response = self.client.get("/api/products/test-dress")
        self.assertEqual(response.status_code, 200)
        self.assertEqual([item["id"] for item in response.json()["variants"]], [self.record["id"], "other"])
        vendor_load.assert_called_once_with(self.db, "vendor", "request")
        inventory_load.assert_not_called()


if __name__ == "__main__":
    unittest.main()
