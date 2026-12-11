import unittest
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.routers import products
from app.services.product_visibility import is_storefront_product
from app.services.zoho_inventory import load_product_group_members, load_vendor_product_group_members


class ProductQuery:
    def __init__(self, rows):
        self.rows = rows
        self.start = 0
        self.end = 0

    def select(self, *args, **kwargs):
        return self

    def eq(self, field, value):
        self.rows = [row for row in self.rows if row.get(field, True if field == "category_hierarchy_valid" else None) == value]
        return self

    def gt(self, field, value):
        self.rows = [row for row in self.rows if row[field] > value]
        return self

    def lte(self, field, value):
        self.rows = [row for row in self.rows if row[field] <= value]
        return self

    def gte(self, field, value):
        self.rows = [row for row in self.rows if row[field] >= value]
        return self

    def is_(self, field, value):
        if value == "null":
            self.rows = [row for row in self.rows if row.get(field) is None]
        return self

    def or_(self, expression):
        if expression == "vendor_id.is.null,is_active.eq.true":
            self.rows = [row for row in self.rows if row.get("vendor_id") is None or row.get("is_active") is True]
            return self
        if expression.startswith("zoho_sku.is.null,"):
            self.rows = [row for row in self.rows if is_storefront_product(row.get("zoho_sku"))]
            return self
        token = expression.split(".ilike.%", 1)[1].split("%", 1)[0].lower()
        fields = ("name", "description", "color", "subcategory_name", "category_slug", "product_code", "zoho_sku")
        self.rows = [row for row in self.rows if any(token in str(row.get(field) or "").lower() for field in fields)]
        return self

    def order(self, *args, **kwargs):
        return self

    def range(self, start, end):
        self.start, self.end = start, end
        return self

    def execute(self):
        return SimpleNamespace(data=self.rows[self.start:self.end + 1], count=len(self.rows))


class ProductSearchGroupingTests(unittest.TestCase):
    def setUp(self):
        self.rows = []
        for design in range(26):
            for variant in range(9):
                self.rows.append({
                    "id": f"{design}-{variant}",
                    "slug": f"{design}-{variant}",
                    "name": "3 piece set",
                    "zoho_group_name": f"design-{design}",
                    "website_serial": f"serial-{variant}",
                    "is_active": True,
                    "is_primary_variant": variant == 0,
                    "stock_quantity": 0 if design == 25 else 1,
                    "price": 7 if design == 0 and variant == 3 else 5,
                    "zoho_sku": "special-sku" if design == 0 and variant == 3 else None,
                })
        self.rows.extend([
            {"id": "single-a", "slug": "single-a", "name": "3 piece set", "zoho_group_name": None, "website_serial": "same", "is_active": True, "is_primary_variant": True, "stock_quantity": 1, "price": 5},
            {"id": "single-b", "slug": "single-b", "name": "3 piece set", "zoho_group_name": "", "website_serial": "same", "is_active": True, "is_primary_variant": True, "stock_quantity": 1, "price": 5},
            {"id": "out-of-stock-duplicate", "slug": "out-of-stock-duplicate", "name": "3 piece set", "zoho_group_name": "design-0", "website_serial": "different", "is_active": True, "is_primary_variant": False, "stock_quantity": 0, "price": 5},
        ])
        database = SimpleNamespace(table=lambda name: ProductQuery(self.rows))
        db_patch = patch.object(products, "get_supabase", return_value=database)
        cache_patch = patch.object(products, "cached", side_effect=lambda key, ttl, loader: loader())
        db_patch.start()
        cache_patch.start()
        self.addCleanup(db_patch.stop)
        self.addCleanup(cache_patch.stop)

    def search(self, query, page=1, page_size=24, min_price=None):
        return products.list_products(
            category=None, category_slug=None, active_only=True, page=page,
            page_size=page_size, q=query, min_price=min_price, max_price=None,
            clearance=False, discounted=False,
        )

    def test_grouping_precedes_pagination_across_batches_and_stock_states(self):
        first = self.search("3 piece set")
        second = self.search("3 piece set", page=2)
        self.assertEqual((first.total, first.total_pages, len(first.items)), (28, 2, 24))
        self.assertEqual((second.total, second.total_pages, len(second.items)), (28, 2, 4))
        items = first.items + second.items
        keys = [("group", item.zoho_group_name) if item.zoho_group_name else ("id", item.id) for item in items]
        self.assertEqual(len(keys), len(set(keys)))
        self.assertEqual(items[-1].zoho_group_name, "design-25")

    def test_matching_non_primary_sku_still_finds_design(self):
        result = self.search("special-sku")
        self.assertEqual(result.total, 1)
        self.assertEqual(result.items[0].id, "0-3")

    def test_vendor_variants_are_grouped_by_vendor_and_request_not_zoho_group(self):
        for item_id, vendor, request_id in (("v1", "vendor-a", "request"), ("v2", "vendor-a", "request"),
                                             ("v3", "vendor-b", "request")):
            self.rows.append({
                "id": item_id, "slug": item_id, "name": "3 piece set", "zoho_group_name": "design-0",
                "vendor_id": vendor, "creator_request_id": request_id, "is_active": True,
                "is_primary_variant": True, "stock_quantity": 1, "price": 5,
            })
        result = self.search("3 piece set", page_size=100)
        vendor_ids = {item.id for item in result.items if item.id in ("v1", "v2", "v3")}
        self.assertEqual(result.total, 30)
        self.assertEqual(vendor_ids, {"v1", "v3"})
        self.assertEqual(next(item for item in result.items if item.id == "v1").vendor_id, "vendor-a")

    def test_inactive_vendor_products_remain_hidden_when_active_only_is_false(self):
        self.rows = [
            {"id": "hidden", "slug": "hidden", "name": "Hidden", "vendor_id": "vendor-a",
             "is_active": False, "is_primary_variant": True, "stock_quantity": 1, "price": 5},
            {"id": "own", "slug": "own", "name": "Own", "vendor_id": None,
             "is_active": False, "is_primary_variant": True, "stock_quantity": 1, "price": 5},
        ]
        result = products.list_products(
            category=None, category_slug=None, active_only=False, page=1, page_size=24,
            q=None, min_price=None, max_price=None, clearance=False, discounted=False,
        )
        self.assertEqual([item.id for item in result.items], ["own"])

    def test_store_previews_are_scoped_and_respect_price_filter(self):
        self.rows = [
            {"id": "vendor", "slug": "vendor", "name": "Vendor", "vendor_id": "vendor-a",
             "category_slug": "clothing", "is_active": True, "is_primary_variant": True, "stock_quantity": 2, "price": 7},
            {"id": "other", "slug": "other", "name": "Other", "vendor_id": "vendor-b",
             "category_slug": "clothing", "is_active": True, "is_primary_variant": True, "stock_quantity": 2, "price": 7},
            {"id": "own", "slug": "own", "name": "Own", "vendor_id": None,
             "category_slug": "clothing", "is_active": True, "is_primary_variant": True, "stock_quantity": 2, "price": 7},
            {"id": "cheap", "slug": "cheap", "name": "Cheap", "vendor_id": "vendor-a",
             "category_slug": "clothing", "is_active": True, "is_primary_variant": True, "stock_quantity": 2, "price": 3},
        ]
        def preview(**kwargs):
            return products.list_products(
                category="clothing", category_slug=None, active_only=True, page=1, page_size=4,
                q=None, min_price=5, max_price=None, clearance=False, discounted=False, **kwargs,
            )
        self.assertEqual([item.id for item in preview(vendor_id="vendor-a").items], ["vendor"])
        self.assertEqual([item.id for item in preview(moksha_only=True).items], ["own"])

    def test_store_preview_query_parameters_and_vendor_id_are_exposed(self):
        vendor = "c1be5a0e-bb4f-4efb-96f1-5d177fa93801"
        self.rows = [{
            "id": "p1", "slug": "one", "name": "One", "vendor_id": vendor,
            "is_active": True, "is_primary_variant": True, "stock_quantity": 1, "price": 5,
        }]
        app = FastAPI()
        app.include_router(products.router)
        client = TestClient(app)
        response = client.get("/products", params={"vendor_id": vendor})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["items"][0]["vendor_id"], vendor)
        self.assertEqual(client.get("/products", params={"vendor_id": vendor, "moksha_only": True}).status_code, 422)

    def test_vendor_group_lookup_is_scoped_to_owner_and_request(self):
        rows = [
            {"id": "a", "vendor_id": "vendor-a", "creator_request_id": "request", "is_active": True},
            {"id": "b", "vendor_id": "vendor-b", "creator_request_id": "request", "is_active": True},
            {"id": "c", "vendor_id": "vendor-a", "creator_request_id": "other", "is_active": True},
            {"id": "d", "vendor_id": "vendor-a", "creator_request_id": "request", "is_active": False},
        ]
        database = SimpleNamespace(table=lambda name: ProductQuery(rows))
        self.assertEqual([r["id"] for r in load_vendor_product_group_members(database, "vendor-a", "request")], ["a"])

    def test_group_lookup_fetches_all_pages_and_excludes_other_names(self):
        rows = [
            {"id": str(i), "zoho_group_name": "Silk, blue", "is_active": True}
            for i in range(1001)
        ] + [
            {"id": "other", "zoho_group_name": "Silk", "is_active": True},
            {"id": "inactive", "zoho_group_name": "Silk, blue", "is_active": False},
        ]
        database = SimpleNamespace(table=lambda name: ProductQuery(rows))
        members = load_product_group_members(database, "Silk, blue")
        self.assertEqual(len(members), 1001)
        self.assertFalse(any(row["id"] in {"other", "inactive"} for row in members))

    def test_price_filter_uses_matching_variant(self):
        result = self.search("3 piece set", min_price=7)
        self.assertEqual(result.total, 1)
        self.assertEqual(result.items[0].id, "0-3")

    def test_internal_items_are_excluded_before_count_and_pagination(self):
        for sku in ("DELIVERY", "test-clip"):
            self.rows.append({
                "id": sku, "slug": sku, "name": "3 piece set", "zoho_sku": sku,
                "is_active": True, "is_primary_variant": True, "stock_quantity": 1, "price": 5,
            })
        result = self.search("3 piece set")
        self.assertEqual(result.total, 28)
        self.assertFalse(any(item.id in ("DELIVERY", "test-clip") for item in result.items))
        catalog = self.search(None)
        self.assertEqual(catalog.total, 28)
        self.assertFalse(any(item.id in ("DELIVERY", "test-clip") for item in catalog.items))

    def test_sub_subcategory_filter_groups_matching_nonprimary_variants_and_hides_invalid(self):
        self.rows = [
            {"id": "a", "slug": "a", "name": "Pant", "zoho_group_name": "one", "category_slug": "clothing",
             "subcategory_slug": "pant", "sub_subcategory_slug": "flower", "is_active": True,
             "is_primary_variant": False, "category_hierarchy_valid": True, "stock_quantity": 1, "price": 5},
            {"id": "b", "slug": "b", "name": "Pant", "zoho_group_name": "one", "category_slug": "clothing",
             "subcategory_slug": "pant", "sub_subcategory_slug": "flower", "is_active": True,
             "is_primary_variant": True, "category_hierarchy_valid": True, "stock_quantity": 0, "price": 5},
            {"id": "invalid", "slug": "invalid", "name": "Pant", "category_slug": "clothing",
             "subcategory_slug": "pant", "sub_subcategory_slug": "flower", "is_active": True,
             "is_primary_variant": True, "category_hierarchy_valid": False, "stock_quantity": 1, "price": 5},
        ]
        result = products.list_products(
            category="clothing", category_slug="pant", active_only=True, page=1, page_size=24,
            q=None, min_price=None, max_price=None, clearance=False, discounted=False,
            sub_subcategory_slug="flower",
        )
        self.assertEqual(result.total, 1)
        self.assertEqual(result.items[0].id, "a")

    def test_sub_subcategory_options_require_in_stock_visible_products_in_parent(self):
        self.rows = [
            {"id": "1", "category_slug": "clothing", "subcategory_slug": "pant", "sub_subcategory_name": "Flower",
             "sub_subcategory_slug": "flower", "is_active": True, "stock_quantity": 1},
            {"id": "2", "category_slug": "clothing", "subcategory_slug": "pant", "sub_subcategory_name": "Sold Out",
             "sub_subcategory_slug": "sold-out", "is_active": True, "stock_quantity": 0},
            {"id": "3", "category_slug": "accessories", "subcategory_slug": "pant", "sub_subcategory_name": "Wrong Parent",
             "sub_subcategory_slug": "wrong-parent", "is_active": True, "stock_quantity": 1},
            {"id": "4", "category_slug": "clothing", "subcategory_slug": "pant", "sub_subcategory_name": "Invalid",
             "sub_subcategory_slug": "invalid", "is_active": True, "stock_quantity": 1, "category_hierarchy_valid": False},
        ]
        self.assertEqual(products.list_sub_subcategories("clothing", "pant"), [{"name": "Flower", "slug": "flower"}])

    def test_all_in_subcategory_includes_nonprimary_variant_from_that_subcategory(self):
        self.rows = [
            {"id": "primary", "slug": "primary", "name": "Set", "zoho_group_name": "one",
             "category_slug": "clothing", "subcategory_slug": "top", "is_active": True,
             "is_primary_variant": True, "stock_quantity": 1, "price": 5},
            {"id": "pant", "slug": "pant", "name": "Pant", "zoho_group_name": "one",
             "category_slug": "clothing", "subcategory_slug": "pant", "sub_subcategory_slug": "flower",
             "is_active": True, "is_primary_variant": False, "stock_quantity": 1, "price": 5},
        ]
        result = products.list_products(
            category="clothing", category_slug="pant", active_only=True, page=1, page_size=24,
            q=None, min_price=None, max_price=None, clearance=False, discounted=False,
        )
        self.assertEqual(result.total, 1)
        self.assertEqual(result.items[0].id, "pant")


if __name__ == "__main__":
    unittest.main()
