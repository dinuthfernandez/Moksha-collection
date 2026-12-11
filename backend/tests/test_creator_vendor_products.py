import io
import json
import unittest
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlsplit

from PIL import Image

from app.services import creator_vendor_products as products
from app.services.vendor_creator_stock import CreatorStockError


class CreatorVendorProductTests(unittest.TestCase):
    def setUp(self):
        self.db = MagicMock()
        self.tables = {name: MagicMock() for name in (
            "vendor_creator_stock_jobs", "vendor_product_requests", "products",
        )}
        self.db.table.side_effect = lambda name: self.tables[name]
        self.tables["vendor_creator_stock_jobs"].select.return_value.eq.return_value.eq.return_value.execute.return_value.data = [
            {"request_id": "request", "variant_index": 0}
        ]
        self.tables["vendor_product_requests"].select.return_value.eq.return_value.limit.return_value.execute.return_value.data = [
            {"id": "request", "vendor_id": "vendor", "status": "approved"}
        ]
        self.image_ref = "/report/image/download?filepath=one.jpg"
        self.tables["products"].select.return_value.eq.return_value.limit.return_value.execute.return_value.data = [
            {"creator_image_ref": self.image_ref, "image_url": "https://example.test/one.jpg"}
        ]
        self.record = {
            "ID": "123", "Vendor_ID": "vendor", "Product_Request_ID": "request",
            "Stock_Sync_Key": "request:0", "Product_Name": "Silk top", "Category": "clothing",
            "Description": "Description", "Material": "Silk", "Colour": "Red", "Size": "M",
            "SKU": "SKU", "Cost_Price": "4.000", "Selling_Price": "8.500",
            "Stock_Quantity": "3", "Stock_Status": "Active", "Product_Image": [self.image_ref],
        }

    def test_approved_product_maps_fields_without_redownloading_unchanged_image(self):
        with patch.object(products, "_download_image") as download:
            result = products.prepare_creator_vendor_product(self.db, self.record)
        self.assertEqual((result["name"], result["price"], result["stock"]), ("Silk top", "8.500", 3))
        self.assertEqual(result["image_url"], "https://example.test/one.jpg")
        download.assert_not_called()

    def test_unknown_record_is_snapshot_only(self):
        self.tables["vendor_creator_stock_jobs"].select.return_value.eq.return_value.eq.return_value.execute.return_value.data = []
        self.assertIsNone(products.prepare_creator_vendor_product(self.db, self.record))
        self.tables["products"].select.assert_not_called()

    def test_mismatched_vendor_and_invalid_price_fail_before_image_upload(self):
        for field, value in (("Vendor_ID", "other"), ("Selling_Price", "NaN"), ("Stock_Quantity", "-1")):
            with self.subTest(field=field), patch.object(products, "store_product_image") as store:
                record = {**self.record, field: value}
                with self.assertRaises(CreatorStockError):
                    products.prepare_creator_vendor_product(self.db, record)
                store.assert_not_called()

    def test_image_download_uses_configured_creator_host_not_image_url_host(self):
        image_bytes = io.BytesIO()
        Image.new("RGB", (2, 2)).save(image_bytes, format="PNG")
        response = MagicMock()
        response.read.return_value = image_bytes.getvalue()
        context = MagicMock()
        context.__enter__.return_value = response
        with patch.object(products, "_base_url", return_value="https://creator.example.test/data"), \
             patch.object(products, "_token", return_value="token"), \
             patch.object(products.request, "urlopen", return_value=context) as open_url:
            result = products._download_image("123", "https://untrusted.example/path?filepath=photo.png")
        url = open_url.call_args.args[0].full_url
        self.assertEqual(urlsplit(url).netloc, "creator.example.test")
        self.assertEqual(parse_qs(urlsplit(url).query)["filepath"], ["photo.png"])
        self.assertEqual(result, image_bytes.getvalue())

    def test_website_product_id_is_written_without_triggering_workflows(self):
        with patch.object(products, "_base_url", return_value="https://creator.example.test"), \
             patch.object(products, "_request", return_value={"data": {"ID": "123"}}) as send:
            self.assertTrue(products.write_creator_website_product_id({"ID": "123", "Website_Product_ID": ""}, "product"))
        self.assertEqual(json.loads(send.call_args.kwargs["data"]), {
            "data": {"Website_Product_ID": "product"}, "skip_workflow": ["all"],
        })

    def test_existing_different_website_product_id_is_not_overwritten(self):
        with patch.object(products, "_request") as send, self.assertRaises(CreatorStockError):
            products.write_creator_website_product_id({"ID": "123", "Website_Product_ID": "different"}, "product")
        send.assert_not_called()


if __name__ == "__main__":
    unittest.main()
