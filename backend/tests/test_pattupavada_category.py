import unittest
from types import SimpleNamespace

from app.routers.products import _search_tokens
from app.services.zoho_inventory import (
    ALLOWED_SUBCATEGORIES,
    _normalize_sub_subcategory,
    _normalize_subcategory,
    _sync_subcategories_to_categories,
)


class FakeCategoryQuery:
    def __init__(self, rows):
        self.rows = rows
        self.operation = "select"
        self.payload = None
        self.filters = []

    def select(self, *_columns):
        self.operation = "select"
        return self

    def update(self, payload):
        self.operation = "update"
        self.payload = payload
        return self

    def insert(self, payload):
        self.operation = "insert"
        self.payload = payload
        return self

    def delete(self):
        self.operation = "delete"
        return self

    def eq(self, key, value):
        self.filters.append((key, value))
        return self

    def in_(self, key, values):
        self.filters.append((key, set(values)))
        return self

    def execute(self):
        if self.operation == "select":
            return SimpleNamespace(data=[dict(row) for row in self.rows])
        if self.operation == "update":
            for row in self.rows:
                if all(row.get(key) == value for key, value in self.filters):
                    row.update(self.payload)
        elif self.operation == "insert":
            self.rows.extend(self.payload)
        elif self.operation == "delete":
            key, values = self.filters[0]
            self.rows[:] = [row for row in self.rows if row.get(key) not in values]
        return SimpleNamespace(data=[])


class FakeSupabase:
    def __init__(self, categories):
        self.categories = categories

    def table(self, name):
        if name != "categories":
            raise AssertionError(f"Unexpected table: {name}")
        return FakeCategoryQuery(self.categories)


class PattupavadaCategoryTests(unittest.TestCase):
    def test_zoho_values_map_to_image_names(self):
        self.assertEqual(_normalize_subcategory("clothing", "Pavada"), ("Bottom Wear", "bottom-wear"))
        self.assertEqual(_normalize_subcategory("clothing", "Pattupavada"), ("Others", "others"))
        self.assertEqual(_normalize_subcategory("saree", "Georgette"), ("Others", "saree-others"))
        self.assertEqual(_normalize_subcategory("accessories", "Bindi"), ("Other Accessories", "accessories-others"))
        self.assertEqual(_normalize_subcategory("clothing", "Kurti"), ("Tops & Kurties", "tops-kurties"))
        self.assertEqual(_normalize_subcategory("saree", "Mul Cotton"), ("Cotton", "cotton"))
        self.assertEqual(_normalize_subcategory("accessories", "Hair Clip"), ("Hair Accessories", "hair-accessories"))

    def test_sub_subcategory_names_match_image(self):
        self.assertEqual(_normalize_sub_subcategory("necklace", "Long Haram"), ("Haaram", "haaram"))
        self.assertEqual(_normalize_sub_subcategory("necklace", "Oxidised"), ("Oxidized", "oxidized"))
        self.assertEqual(_normalize_sub_subcategory("earrings", "Oxidised"), ("Oxidised", "oxidised"))
        self.assertEqual(_normalize_sub_subcategory("bangles", "Glass Bangles"), ("Glass Bangle", "glass-bangle"))

    def test_legacy_supabase_category_is_renamed_without_losing_tile_fields(self):
        categories = [
            {
                "id": "bw-id",
                "name": "Pavada",
                "slug": "bottom-wear",
                "type": "clothing",
                "image_url": "https://example.com/pavada.jpg",
                "display_order": 7,
                "is_active": True,
            }
        ]

        _sync_subcategories_to_categories(FakeSupabase(categories), {})

        renamed = next(row for row in categories if row["id"] == "bw-id")
        self.assertEqual(renamed["name"], "Bottom Wear")
        self.assertTrue(renamed["is_active"])

    def test_searching_legacy_name_targets_renamed_category(self):
        self.assertEqual(_search_tokens("pavada"), ["pavada"])
        self.assertEqual(_search_tokens("pattupavada"), ["pavada-blouse"])

    def test_all_image_subcategories_are_supported(self):
        image_names = {
            "clothing": {
                "Tops & Kurties", "3 Piece Set", "Co-ord Set", "Frock", "Readymade Blouse", "Dhavani Set",
                "Dupatta", "Bottom Wear", "Kids Wear", "Unstitched Salwar Material",
            },
            "saree": {"Silk", "Cotton", "Set Saree", "Set Mundu", "Fancy"},
            "accessories": {
                "Necklace", "Earrings", "Bangles", "Anklets", "Bracelet", "Hip Chain", "Ear Chains",
                "Hair Accessories", "Nose Pin",
            },
        }
        for section, names in image_names.items():
            self.assertLessEqual(names, set(ALLOWED_SUBCATEGORIES[section].values()))
        self.assertEqual(_normalize_subcategory("accessories", "Nothing Known")[0], "Other Accessories")

    def test_mismatched_zoho_subcategories_only_go_to_others(self):
        self.assertEqual(
            _normalize_subcategory("clothing", "Unexpected Clothing Group"),
            ("Others", "others"),
        )
        self.assertEqual(
            _normalize_subcategory("accessories", "Unexpected Accessory Group"),
            ("Other Accessories", "accessories-others"),
        )

    def test_sync_inserts_every_image_category_and_keeps_stale_rows_inactive(self):
        stale = {
            "id": "studs-id",
            "name": "Studs",
            "slug": "studs",
            "type": "accessories",
            "image_url": "/assets/category-tiles/studs.jpg",
            "display_order": 5,
            "is_active": True,
        }
        categories = [stale]
        _sync_subcategories_to_categories(FakeSupabase(categories), {})

        self.assertFalse(stale["is_active"])
        for slug in ("tops-kurties", "silk", "fancy", "kids-wear", "unstitched-salwar-material", "ear-chains", "accessories-others"):
            self.assertTrue(any(row["slug"] == slug and row["is_active"] and row["image_url"] for row in categories))

    def test_large_images_are_compressed_to_300kb_or_less(self):
        import io
        import os

        from PIL import Image

        from app.services.product_images import MAX_IMAGE_BYTES, compress_image

        noisy = Image.frombytes("RGB", (2000, 2000), os.urandom(2000 * 2000 * 3))
        buffer = io.BytesIO()
        noisy.save(buffer, "PNG")
        compressed = compress_image(buffer.getvalue())
        self.assertLessEqual(len(compressed), MAX_IMAGE_BYTES)
        self.assertEqual(Image.open(io.BytesIO(compressed)).format, "JPEG")


if __name__ == "__main__":
    unittest.main()
