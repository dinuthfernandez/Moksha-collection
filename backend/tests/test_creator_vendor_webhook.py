import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.routers import webhooks
from app.services import creator_vendor_webhook as worker
from app.services.vendor_creator_stock import CreatorStockError


class CreatorVendorWebhookTests(unittest.TestCase):
    def setUp(self):
        app = FastAPI()
        app.include_router(webhooks.router, prefix="/api")
        self.client = TestClient(app)
        self.db = MagicMock()
        self.settings = SimpleNamespace(creator_vendor_webhook_enabled=True, creator_vendor_webhook_secret="test-secret")
        for item in (patch.object(webhooks, "get_settings", return_value=self.settings),
                     patch.object(webhooks, "get_supabase", return_value=self.db)):
            item.start()
            self.addCleanup(item.stop)

    def test_requires_enabled_webhook_and_valid_secret(self):
        path = "/api/webhooks/creator/vendor-stock"
        self.assertEqual(self.client.post(path, json={"record_id": "123"}).status_code, 401)
        self.settings.creator_vendor_webhook_enabled = False
        self.assertEqual(self.client.post(path, headers={"X-Webhook-Secret": "test-secret"}, json={"record_id": "123"}).status_code, 503)
        self.db.rpc.assert_not_called()

    def test_valid_id_is_queued_and_invalid_id_is_rejected(self):
        path = "/api/webhooks/creator/vendor-stock"
        headers = {"X-Webhook-Secret": "test-secret"}
        self.assertEqual(self.client.post(path, headers=headers, json={"record_id": "../123"}).status_code, 422)
        response = self.client.post(path, headers=headers, json={"record_id": "123"})
        self.assertEqual(response.status_code, 202)
        self.db.rpc.assert_called_once_with("enqueue_creator_vendor_snapshot", {"p_record_id": "123"})

    def test_failed_enqueue_is_not_acknowledged(self):
        self.db.rpc.return_value.execute.side_effect = RuntimeError("database unavailable")
        with self.assertRaises(RuntimeError):
            self.client.post("/api/webhooks/creator/vendor-stock", headers={"X-Webhook-Secret": "test-secret"}, json={"record_id": "123"})


class CreatorVendorWorkerTests(unittest.TestCase):
    def test_requires_every_requested_field(self):
        with patch.object(worker, "_base_url", return_value="https://example.test"), \
             patch.object(worker, "_request", return_value={"data": {"ID": "123"}}):
            with self.assertRaises(CreatorStockError):
                worker.fetch_creator_record("123")

    def test_worker_commits_claimed_generation(self):
        db = MagicMock()
        job = {"creator_record_id": "123", "lease_token": "lease", "generation": 2, "attempts": 1}
        db.rpc.side_effect = lambda name, *args: SimpleNamespace(
            execute=lambda: SimpleNamespace(data=[job] if name == "claim_creator_vendor_snapshot" else True)
        )
        with patch.object(worker, "get_supabase", return_value=db), \
             patch.object(worker, "fetch_creator_record", return_value={"ID": "123"}):
            self.assertTrue(worker.process_creator_vendor_event())
        db.rpc.assert_any_call("complete_creator_vendor_snapshot", {
            "p_record_id": "123", "p_lease_token": "lease", "p_generation": 2, "p_record": {"ID": "123"}
        })

    def test_fetch_failure_is_saved_and_retried(self):
        db = MagicMock()
        db.rpc.return_value.execute.return_value.data = [{"creator_record_id": "123", "lease_token": "lease", "generation": 1, "attempts": 1}]
        db.table.return_value.update.return_value.eq.return_value.eq.return_value.execute.return_value.data = [{}]
        with patch.object(worker, "get_supabase", return_value=db), \
             patch.object(worker, "fetch_creator_record", side_effect=CreatorStockError("unavailable")), \
             self.assertLogs(worker.logger, level="ERROR"):
            self.assertTrue(worker.process_creator_vendor_event())
        update = db.table.return_value.update.call_args.args[0]
        self.assertEqual(update["last_error"], "unavailable")
        self.assertIsNone(update["lease_token"])
