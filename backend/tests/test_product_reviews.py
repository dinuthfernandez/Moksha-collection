import unittest
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.routers import reviews, vendors
from app.services.product_reviews import review_summaries


VENDOR = "c1be5a0e-bb4f-4efb-96f1-5d177fa93801"
OTHER_VENDOR = "b1be5a0e-bb4f-4efb-96f1-5d177fa93802"


class Query:
    def __init__(self, rows):
        self.rows = list(rows)
        self.start = 0
        self.end = None

    def select(self, *args, **kwargs):
        return self

    def eq(self, field, value):
        self.rows = [row for row in self.rows if row.get(field) == value]
        return self

    def in_(self, field, values):
        self.rows = [row for row in self.rows if row.get(field) in values]
        return self

    def order(self, field, desc=False):
        self.rows.sort(key=lambda row: row[field], reverse=desc)
        return self

    def range(self, start, end):
        self.start, self.end = start, end + 1
        return self

    def limit(self, value):
        self.end = value
        return self

    def execute(self):
        return SimpleNamespace(data=[row.copy() for row in self.rows[self.start:self.end]])


class Database:
    def __init__(self, tables):
        self.tables = tables

    def table(self, name):
        return Query(self.tables[name])


class ProductReviewTests(unittest.TestCase):
    def setUp(self):
        self.products = [
            {"id": "primary", "vendor_id": VENDOR, "creator_request_id": "request", "is_active": True, "is_primary_variant": True, "created_at": "1"},
            {"id": "sibling", "vendor_id": VENDOR, "creator_request_id": "request", "is_active": False, "is_primary_variant": False, "created_at": "2"},
            {"id": "different", "vendor_id": VENDOR, "creator_request_id": "other", "is_active": True, "is_primary_variant": True, "created_at": "3"},
            {"id": "other-vendor", "vendor_id": OTHER_VENDOR, "creator_request_id": "request", "is_active": True, "is_primary_variant": True, "created_at": "4"},
            {"id": "normal", "vendor_id": None, "creator_request_id": None},
        ]
        self.reviews = [
            {"id": "1", "product_id": "primary", "rating": 3, "reviewer_name": "A", "comment": None, "created_at": "2025-01-01"},
            {"id": "2", "product_id": "sibling", "rating": 5, "reviewer_name": "B", "comment": None, "created_at": "2025-01-02"},
            {"id": "3", "product_id": "different", "rating": 1, "reviewer_name": "C", "comment": None, "created_at": "2025-01-03"},
            {"id": "4", "product_id": "other-vendor", "rating": 1, "reviewer_name": "D", "comment": None, "created_at": "2025-01-04"},
            {"id": "5", "product_id": "normal", "rating": 4, "reviewer_name": "E", "comment": None, "created_at": "2025-01-05"},
        ]
        self.db = Database({
            "products": self.products,
            "product_reviews": self.reviews,
            "product_review_summaries": [{"product_id": "normal", "total": 1, "average_rating": 4}],
            "vendors": [{"id": VENDOR, "is_active": True}],
        })
        app = FastAPI()
        app.include_router(reviews.router)
        app.include_router(vendors.router)
        self.client = TestClient(app)
        for module in (reviews, vendors):
            mock = patch.object(module, "get_supabase", return_value=self.db)
            mock.start()
            self.addCleanup(mock.stop)

    def test_variant_reviews_are_grouped_scoped_and_paginated(self):
        first = self.client.get("/reviews/product/primary?limit=1&offset=0").json()
        second = self.client.get("/reviews/product/sibling?limit=1&offset=1").json()
        self.assertEqual((first["total"], first["average_rating"]), (2, 4))
        self.assertEqual(first["items"][0]["id"], "2")
        self.assertEqual(second["items"][0]["id"], "1")
        self.assertEqual((second["total"], second["average_rating"]), (2, 4))

    def test_non_vendor_product_keeps_its_own_reviews(self):
        result = self.client.get("/reviews/product/normal").json()
        self.assertEqual((result["total"], result["average_rating"]), (1, 4))
        self.assertEqual(result["items"][0]["id"], "5")

    def test_store_cards_receive_the_same_grouped_summary(self):
        response = self.client.get(f"/stores/{VENDOR}")
        self.assertEqual(response.status_code, 200)
        products = {p["id"]: p for p in response.json()["products"]}
        self.assertEqual(products["primary"]["review_summary"], {"total": 2, "average_rating": 4})
        self.assertEqual(products["different"]["review_summary"], {"total": 1, "average_rating": 1})
        self.assertNotIn("sibling", products)

    def test_summary_reads_all_pages_and_multiple_batches(self):
        rows = [{"id": f"{i:04}", "product_id": "p0", "rating": 5} for i in range(1001)]
        rows.append({"id": "extra", "product_id": "p100", "rating": 1})
        db = Database({"product_reviews": rows})
        groups = {"first": [f"p{i}" for i in range(101)], "empty": ["no-reviews"]}
        result = review_summaries(db, groups)
        self.assertEqual(result["first"], {"total": 1002, "average_rating": round(5006 / 1002, 2)})
        self.assertEqual(result["empty"], {"total": 0, "average_rating": 0})

    def test_summary_rounds_like_existing_database_view(self):
        rows = [{"id": str(i), "product_id": "p", "rating": 5 if i == 0 else 4} for i in range(8)]
        result = review_summaries(Database({"product_reviews": rows}), {"p": ["p"]})
        self.assertEqual(result["p"], {"total": 8, "average_rating": 4.13})


if __name__ == "__main__":
    unittest.main()
