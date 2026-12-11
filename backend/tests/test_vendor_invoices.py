import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from uuid import uuid4

from app.services import vendor_invoices, zoho_inventory


class VendorInvoiceTests(unittest.TestCase):
    def setUp(self):
        self.db = MagicMock()
        self.client = MagicMock()
        self.order_id = str(uuid4())
        self.number = f"WEB-{self.order_id}"
        self.job = {
            "order_id": self.order_id, "lease_token": "lease", "generation": 1, "attempts": 1,
            "line_items": [{"item_id": "service", "quantity": 1, "rate": 5}],
        }
        self.order = {
            "id": self.order_id, "customer_name": "Test", "phone": "123",
            "email": "customer@example.com", "status": "pending",
        }
        self.db.rpc.side_effect = lambda name, *args: SimpleNamespace(
            execute=lambda: SimpleNamespace(data=[self.job] if name == "claim_vendor_invoice_job" else True)
        )
        self.db.table.return_value.select.return_value.eq.return_value.limit.return_value.execute.return_value.data = [self.order]
        self.db.table.return_value.select.return_value.eq.return_value.execute.return_value.data = [{"return_status": "none"}]
        self.client.find_invoice_by_number.return_value = None
        self.client.get_or_create_vendor_invoice_contact_id.return_value = "contact"
        self.client.create_invoice.return_value = {"invoice_id": "123", "invoice_number": self.number}
        self.settings = SimpleNamespace(zoho_client_id="id", zoho_client_secret="secret",
                                        zoho_refresh_token="token", zoho_organization_id="org")

    def run_job(self):
        with patch.object(vendor_invoices, "get_supabase", return_value=self.db), \
             patch.object(vendor_invoices, "get_settings", return_value=self.settings), \
             patch.object(vendor_invoices, "ZohoInventoryClient", return_value=self.client):
            return vendor_invoices.process_vendor_invoice()

    def test_creates_invoice_with_stable_unique_number(self):
        self.assertTrue(self.run_job())
        self.client.get_or_create_vendor_invoice_contact_id.assert_called_once_with(
            "Online Customer (Test)", self.order_id
        )
        self.assertEqual(self.client.create_invoice.call_args.kwargs["invoice_number"], self.number)
        self.client.email_invoice.assert_called_once_with("123", "customer@example.com")
        finished = self.db.rpc.call_args.args[1]
        self.assertEqual(finished["p_invoice_id"], "123")
        self.assertIsNone(finished["p_error"])

    def test_existing_sent_invoice_is_not_emailed_again(self):
        self.order["zoho_invoice_id"] = "123"
        self.client.fetch_invoice.return_value = {
            "invoice_id": "123", "invoice_number": self.number, "status": "sent",
        }
        self.assertTrue(self.run_job())
        self.client.email_invoice.assert_not_called()

    def test_missing_customer_email_keeps_invoice_job_in_retry_queue(self):
        self.order["email"] = None
        with self.assertLogs(vendor_invoices.logger, level="ERROR"):
            self.assertTrue(self.run_job())
        finished = self.db.rpc.call_args.args[1]
        self.assertIsNotNone(finished["p_error"])
        self.assertIsNotNone(finished["p_retry_at"])
        self.client.create_invoice.assert_not_called()
        self.client.email_invoice.assert_not_called()

    def test_retry_reuses_invoice_created_before_an_ambiguous_failure(self):
        self.client.find_invoice_by_number.return_value = {"invoice_id": "123", "invoice_number": self.number}
        self.assertTrue(self.run_job())
        self.client.create_invoice.assert_not_called()
        self.assertEqual(self.db.rpc.call_args.args[1]["p_invoice_id"], "123")

    def test_inactive_customer_uses_a_separate_order_contact(self):
        client = zoho_inventory.ZohoInventoryClient("id", "secret", "token", "org")
        name = "Online Customer (Test)"
        with patch.object(client, "_request_json", side_effect=[
            {"contacts": [{"contact_name": name, "contact_id": "inactive", "status": "inactive"}]},
            {"contacts": []},
            {"contact": {"contact_id": "replacement"}},
        ]) as request:
            contact_id = client.get_or_create_vendor_invoice_contact_id(name, self.order_id)
        self.assertEqual(contact_id, "replacement")
        self.assertEqual(request.call_args.kwargs["json_body"]["contact_name"], f"Website Order {self.order_id}")

    def test_existing_active_customer_is_reused(self):
        client = zoho_inventory.ZohoInventoryClient("id", "secret", "token", "org")
        name = "Online Customer (Test)"
        with patch.object(client, "_request_json", return_value={
            "contacts": [{"contact_name": name, "contact_id": "active", "status": "active"}],
        }) as request:
            self.assertEqual(client.get_or_create_vendor_invoice_contact_id(name, self.order_id), "active")
        self.assertEqual(request.call_count, 1)

    def test_retry_reuses_active_order_contact(self):
        client = zoho_inventory.ZohoInventoryClient("id", "secret", "token", "org")
        name = "Online Customer (Test)"
        with patch.object(client, "_request_json", side_effect=[
            {"contacts": [{"contact_name": name, "contact_id": "inactive", "status": "inactive"}]},
            {"contacts": [{"contact_name": f"Website Order {self.order_id}", "contact_id": "replacement", "status": "active"}]},
        ]):
            self.assertEqual(client.get_or_create_vendor_invoice_contact_id(name, self.order_id), "replacement")

    def test_inactive_replacement_is_not_used_or_reactivated(self):
        client = zoho_inventory.ZohoInventoryClient("id", "secret", "token", "org")
        name = "Online Customer (Test)"
        with patch.object(client, "_request_json", side_effect=[
            {"contacts": [{"contact_name": name, "contact_id": "inactive", "status": "inactive"}]},
            {"contacts": [{"contact_name": f"Website Order {self.order_id}", "contact_id": "replacement", "status": "inactive"}]},
        ]) as request, self.assertRaises(RuntimeError):
            client.get_or_create_vendor_invoice_contact_id(name, self.order_id)
        self.assertEqual(request.call_count, 2)

    def test_cancelled_order_does_not_create_new_invoice(self):
        self.order["status"] = "cancelled"
        self.assertTrue(self.run_job())
        self.client.create_invoice.assert_not_called()
        self.assertIsNone(self.db.rpc.call_args.args[1]["p_invoice_id"])

    def test_cancelled_order_voids_and_verifies_existing_invoice(self):
        self.order.update(status="cancelled", zoho_invoice_id="123")
        self.client.fetch_invoice.side_effect = [
            {"invoice_id": "123", "invoice_number": self.number, "status": "draft"},
            {"invoice_id": "123", "invoice_number": self.number, "status": "draft"},
            {"invoice_id": "123", "invoice_number": self.number, "status": "void"},
        ]
        self.assertTrue(self.run_job())
        self.client.void_invoice.assert_called_once_with("123")
        self.assertTrue(self.db.rpc.call_args.args[1]["p_voided"])

    def test_unmatched_invoice_is_not_attached_and_is_retried(self):
        self.client.find_invoice_by_number.return_value = {"invoice_id": "123", "invoice_number": "other"}
        with self.assertLogs(vendor_invoices.logger, level="ERROR"):
            self.assertTrue(self.run_job())
        finished = self.db.rpc.call_args.args[1]
        self.assertIsNone(finished["p_invoice_id"])
        self.assertIsNotNone(finished["p_error"])
        self.assertIsNotNone(finished["p_retry_at"])

    def test_service_item_is_created_then_verified(self):
        client = zoho_inventory.ZohoInventoryClient("id", "secret", "token", "org")
        with patch.object(client, "_request_json", side_effect=[
            {"items": []}, {"item": {"item_id": "service"}},
        ]) as request, patch.object(client, "fetch_item", return_value={
            "sku": "MOKSHA-VENDOR-SERVICE", "product_type": "service", "status": "active",
        }):
            self.assertEqual(client.get_or_create_vendor_invoice_item_id(), "service")
        self.assertEqual(request.call_args.kwargs["json_body"]["product_type"], "service")

    def test_service_item_does_not_reuse_wrong_item(self):
        client = zoho_inventory.ZohoInventoryClient("id", "secret", "token", "org")
        with patch.object(client, "_request_json", return_value={
            "items": [{"name": "Moksha Vendor Product", "item_id": "existing"}]
        }), patch.object(client, "fetch_item", return_value={
            "sku": "OTHER", "product_type": "goods", "status": "active",
        }), self.assertRaises(RuntimeError):
            client.get_or_create_vendor_invoice_item_id()

    def test_custom_invoice_number_is_sent_to_zoho(self):
        client = zoho_inventory.ZohoInventoryClient("id", "secret", "token", "org")
        with patch.object(client, "_request_json", return_value={"invoice": {"invoice_id": "123"}}) as request:
            client.create_invoice("contact", [], "Test", "123", None, None, None, None, invoice_number=self.number)
        self.assertEqual(request.call_args.args[1]["ignore_auto_number_generation"], "true")
        self.assertEqual(request.call_args.kwargs["json_body"]["invoice_number"], self.number)

    def test_email_invoice_sends_attachment_to_explicit_recipient(self):
        client = zoho_inventory.ZohoInventoryClient("id", "secret", "token", "org")
        with patch.object(client, "_request_json", return_value={"code": 0}) as request:
            client.email_invoice("123", " customer@example.com ")
        self.assertEqual(request.call_args.args[0], "/invoices/123/email")
        self.assertEqual(request.call_args.args[1]["send_attachment"], "true")
        self.assertEqual(request.call_args.kwargs["json_body"], {"to_mail_ids": ["customer@example.com"]})

    def test_email_invoice_requires_zoho_delivery_confirmation(self):
        client = zoho_inventory.ZohoInventoryClient("id", "secret", "token", "org")
        with patch.object(client, "_request_json", return_value={"code": 1, "message": "failed"}), \
             self.assertRaises(RuntimeError):
            client.email_invoice("123", "customer@example.com")


if __name__ == "__main__":
    unittest.main()
