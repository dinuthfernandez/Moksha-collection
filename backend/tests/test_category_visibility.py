import unittest
from types import SimpleNamespace
from unittest.mock import patch

from app.routers import categories
from app.services.product_visibility import is_storefront_product


class Query:
    def __init__(self, rows):
        self.rows = list(rows)
        self.start = 0
        self.end = None

    def select(self, *_args):
        return self

    def eq(self, field, value):
        self.rows = [row for row in self.rows if row.get(field) == value]
        return self

    def or_(self, _expression):
        self.rows = [row for row in self.rows if is_storefront_product(row.get("zoho_sku"))]
        return self

    def order(self, field):
        self.rows.sort(key=lambda row: row[field])
        return self

    def range(self, start, end):
        self.start, self.end = start, end + 1
        return self

    def execute(self):
        return SimpleNamespace(data=self.rows[self.start:self.end])


class CategoryVisibilityTests(unittest.TestCase):
    def setUp(self):
        self.category_rows = [
            {"type": section, "slug": f"{section}-{suffix}", "is_active": True, "display_order": order}
            for section in ("clothing", "accessories", "saree")
            for order, suffix in enumerate(("one", "empty", "wrong", "invalid", "test"))
        ]
        self.product_rows = []
        database = SimpleNamespace(table=lambda name: Query(
            self.category_rows if name == "categories" else self.product_rows
        ))
        db_patch = patch.object(categories, "get_supabase", return_value=database)
        cache_patch = patch.object(categories, "cached", side_effect=lambda key, ttl, loader: loader())
        db_patch.start()
        cache_patch.start()
        self.addCleanup(db_patch.stop)
        self.addCleanup(cache_patch.stop)

    def test_subcategory_appears_with_one_eligible_product_for_each_section(self):
        for section in ("clothing", "accessories", "saree"):
            with self.subTest(section=section):
                self.assertEqual(categories.list_categories(section), [])
                self.product_rows.append({
                    "category_slug": section, "subcategory_slug": f"{section}-one",
                    "is_active": True, "category_hierarchy_valid": True, "stock_quantity": 0,
                })
                rows = categories.list_categories(section)
                self.assertEqual([row["slug"] for row in rows], [f"{section}-one"])

    def test_inactive_invalid_test_and_wrong_parent_products_do_not_show_category(self):
        section = "clothing"
        self.product_rows.extend([
            {"category_slug": section, "subcategory_slug": "clothing-empty",
             "is_active": False, "category_hierarchy_valid": True},
            {"category_slug": "accessories", "subcategory_slug": "clothing-wrong",
             "is_active": True, "category_hierarchy_valid": True},
            {"category_slug": section, "subcategory_slug": "clothing-invalid",
             "is_active": True, "category_hierarchy_valid": False},
            {"category_slug": section, "subcategory_slug": "clothing-test",
             "is_active": True, "category_hierarchy_valid": True, "zoho_sku": "TEST-001"},
        ])
        self.assertEqual(categories.list_categories(section), [])

    def test_product_after_first_page_still_makes_category_visible(self):
        self.product_rows.extend([
            {"category_slug": "accessories", "subcategory_slug": "accessories-empty",
             "is_active": True, "category_hierarchy_valid": True}
            for _ in range(1000)
        ])
        self.product_rows.append({
            "category_slug": "accessories", "subcategory_slug": "accessories-one",
            "is_active": True, "category_hierarchy_valid": True,
        })
        self.assertEqual(
            [row["slug"] for row in categories.list_categories("accessories")],
            ["accessories-one", "accessories-empty"],
        )

    def test_unfiltered_category_api_remains_unchanged(self):
        self.assertEqual(len(categories.list_categories(None)), len(self.category_rows))


if __name__ == "__main__":
    unittest.main()
