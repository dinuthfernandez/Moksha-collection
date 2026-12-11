import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.config import Settings
from app.routers import webhooks
from app.services import creator_vendor_webhook as worker
from app.services import vendor_creator_stock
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
    def setUp(self):
        readiness = patch.object(worker, "vendor_management_ready", return_value=True)
        readiness.start()
        self.addCleanup(readiness.stop)

    def test_missing_products_are_requeued_without_interrupting_pending_or_failed_jobs(self):
        db = MagicMock()
        tables = {name: MagicMock() for name in (
            "vendor_creator_stock_jobs", "products", "creator_vendor_snapshots",
        )}
        db.table.side_effect = lambda name: tables[name]
        tables["vendor_creator_stock_jobs"].select.return_value.eq.return_value.not_.is_.return_value.order.return_value.order.return_value.range.return_value.execute.return_value.data = [
            {"creator_record_id": record_id} for record_id in ("1", "2", "3", "4", "5")
        ]
        tables["products"].select.return_value.in_.return_value.execute.return_value.data = [
            {"creator_record_id": "1"}
        ]
        tables["creator_vendor_snapshots"].select.return_value.in_.return_value.execute.return_value.data = [
            {"creator_record_id": "2", "generation": 1, "completed_generation": 1, "lease_token": None, "last_error": None},
            {"creator_record_id": "3", "generation": 2, "completed_generation": 1, "lease_token": None, "last_error": None},
            {"creator_record_id": "4", "generation": 1, "completed_generation": 1, "lease_token": None, "last_error": "retry"},
        ]
        with patch.object(worker, "get_supabase", return_value=db), \
             patch.object(worker, "get_settings", return_value=SimpleNamespace(creator_vendor_product_sync_enabled=True)):
            self.assertEqual(worker.enqueue_missing_creator_vendor_products(), 2)
        self.assertEqual(
            {call.args[1]["p_record_id"] for call in db.rpc.call_args_list},
            {"2", "5"},
        )

    def test_missing_product_recovery_is_disabled_with_product_sync(self):
        with patch.object(worker, "get_supabase") as db, \
             patch.object(worker, "get_settings", return_value=SimpleNamespace(creator_vendor_product_sync_enabled=False)):
            self.assertEqual(worker.enqueue_missing_creator_vendor_products(), 0)
        db.assert_not_called()

    def test_request_passes_and_reads_creator_pagination_cursor(self):
        response = MagicMock()
        response.read.return_value = b'{"code":3000,"data":[]}'
        response.headers = {"record_cursor": "next-cursor"}
        context = MagicMock()
        context.__enter__.return_value = response
        with patch.object(vendor_creator_stock, "_token", return_value="token"), \
             patch.object(vendor_creator_stock.request, "urlopen", return_value=context) as open_url:
            result, cursor = vendor_creator_stock._request_with_cursor(
                "https://example.test/report", cursor="previous-cursor"
            )
        self.assertEqual(result["code"], 3000)
        self.assertEqual(cursor, "next-cursor")
        self.assertEqual(open_url.call_args.args[0].get_header("Record_cursor"), "previous-cursor")

    def test_reconciliation_queues_all_report_pages_once(self):
        db = MagicMock()
        pages = [
            ({"code": 3000, "data": [{"ID": "123"}, {"ID": "456"}]}, "next"),
            ({"code": 3000, "data": [{"ID": "456"}, {"ID": "789"}]}, None),
        ]
        with patch.object(worker, "_base_url", return_value="https://example.test"), \
             patch.object(worker, "_request_with_cursor", side_effect=pages) as fetch, \
             patch.object(worker, "get_supabase", return_value=db), \
             patch.object(worker, "get_settings", return_value=SimpleNamespace(creator_vendor_product_sync_enabled=False)):
            self.assertEqual(worker.enqueue_creator_vendor_reconciliation(), 3)
        self.assertEqual(fetch.call_args_list[1].kwargs["cursor"], "next")
        self.assertEqual(db.rpc.call_count, 3)
        db.rpc.assert_any_call("enqueue_creator_vendor_snapshot", {"p_record_id": "789"})

    def test_reconciliation_rejects_repeated_cursor_without_queueing(self):
        db = MagicMock()
        page = ({"code": 3000, "data": [{"ID": "123"}]}, "same")
        with patch.object(worker, "_base_url", return_value="https://example.test"), \
             patch.object(worker, "_request_with_cursor", side_effect=[page, page]), \
             patch.object(worker, "get_supabase", return_value=db):
            with self.assertRaises(CreatorStockError):
                worker.enqueue_creator_vendor_reconciliation()
        db.rpc.assert_not_called()

    def test_completed_report_reconciles_product_visibility(self):
        db = MagicMock()
        db.rpc.return_value.execute.return_value.data = True
        page = ({"code": 3000, "data": [{"ID": "123"}]}, None)
        with patch.object(worker, "_base_url", return_value="https://example.test"), \
             patch.object(worker, "_request_with_cursor", return_value=page), \
             patch.object(worker, "get_supabase", return_value=db), \
             patch.object(worker, "get_settings", return_value=SimpleNamespace(creator_vendor_product_sync_enabled=True, creator_vendor_stock_operations_enabled=False)), \
             patch.object(worker, "invalidate_catalog") as invalidate:
            self.assertEqual(worker.enqueue_creator_vendor_reconciliation(), 1)
        db.rpc.assert_any_call("reconcile_creator_vendor_report", {"p_record_ids": ["123"]})
        invalidate.assert_called_once()

    def test_reconciliation_rejects_invalid_record_without_queueing(self):
        db = MagicMock()
        page = ({"code": 3000, "data": [{"ID": "../123"}]}, None)
        with patch.object(worker, "_base_url", return_value="https://example.test"), \
             patch.object(worker, "_request_with_cursor", return_value=page), \
             patch.object(worker, "get_supabase", return_value=db):
            with self.assertRaises(CreatorStockError):
                worker.enqueue_creator_vendor_reconciliation()
        db.rpc.assert_not_called()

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
             patch.object(worker, "get_settings", return_value=SimpleNamespace(creator_vendor_product_sync_enabled=False)), \
             patch.object(worker, "fetch_creator_record", return_value={"ID": "123"}):
            self.assertTrue(worker.process_creator_vendor_event())
        db.rpc.assert_any_call("complete_creator_vendor_snapshot", {
            "p_record_id": "123", "p_lease_token": "lease", "p_generation": 2, "p_record": {"ID": "123"}
        })

    def test_worker_commits_approved_product_with_snapshot(self):
        db = MagicMock()
        job = {"creator_record_id": "123", "lease_token": "lease", "generation": 2, "attempts": 1}
        db.rpc.side_effect = lambda name, *args: SimpleNamespace(
            execute=lambda: SimpleNamespace(data=[job] if name == "claim_creator_vendor_snapshot" else True)
        )
        db.table.return_value.select.return_value.eq.return_value.limit.return_value.execute.return_value.data = [{"id": "product"}]
        with patch.dict("os.environ", {}, clear=True):
            settings = Settings(
                _env_file=None, supabase_url="https://example.test", supabase_service_role_key="test",
            )
        with patch.object(worker, "get_supabase", return_value=db), \
             patch.object(worker, "get_settings", return_value=settings), \
             patch.object(worker, "fetch_creator_record", return_value={"ID": "123"}), \
             patch.object(worker, "prepare_creator_vendor_product", return_value={"name": "item"}), \
             patch.object(worker, "write_creator_website_product_id", return_value=False):
            self.assertTrue(worker.process_creator_vendor_event())
        db.rpc.assert_any_call("complete_creator_vendor_product_snapshot", {
            "p_record_id": "123", "p_lease_token": "lease", "p_generation": 2,
            "p_record": {"ID": "123"}, "p_product": {"name": "item"},
        })
        db.rpc.assert_any_call("publish_creator_vendor_product", {
            "p_record_id": "123", "p_product_id": "product", "p_generation": 2,
        })

    def test_failed_website_link_write_requeues_a_committed_snapshot(self):
        db = MagicMock()
        job = {"creator_record_id": "123", "lease_token": "lease", "generation": 2, "attempts": 1}
        db.rpc.side_effect = lambda name, *args: SimpleNamespace(
            execute=lambda: SimpleNamespace(data=[job] if name == "claim_creator_vendor_snapshot" else True)
        )
        db.table.return_value.select.return_value.eq.return_value.limit.return_value.execute.return_value.data = [{"id": "product"}]
        db.table.return_value.update.return_value.eq.return_value.is_.return_value.execute.return_value.data = [{}]
        with patch.object(worker, "get_supabase", return_value=db), \
             patch.object(worker, "get_settings", return_value=SimpleNamespace(creator_vendor_product_sync_enabled=True)), \
             patch.object(worker, "fetch_creator_record", return_value={"ID": "123"}), \
             patch.object(worker, "prepare_creator_vendor_product", return_value={"name": "item"}), \
             patch.object(worker, "write_creator_website_product_id", side_effect=CreatorStockError("update denied")), \
             self.assertLogs(worker.logger, level="ERROR"):
            self.assertTrue(worker.process_creator_vendor_event())
        db.rpc.assert_any_call("enqueue_creator_vendor_snapshot", {"p_record_id": "123"})
        update = db.table.return_value.update.call_args.args[0]
        self.assertEqual(update["last_error"], "update denied")

    def test_fetch_failure_is_saved_and_retried(self):
        db = MagicMock()
        job = {"creator_record_id": "123", "lease_token": "lease", "generation": 1, "attempts": 1}
        db.rpc.side_effect = lambda name, *args: SimpleNamespace(
            execute=lambda: SimpleNamespace(data=[job] if name == "claim_creator_vendor_snapshot" else True)
        )
        db.table.return_value.update.return_value.eq.return_value.eq.return_value.execute.return_value.data = [{}]
        with patch.object(worker, "get_supabase", return_value=db), \
             patch.object(worker, "fetch_creator_record", side_effect=CreatorStockError("unavailable")), \
             self.assertLogs(worker.logger, level="ERROR"):
            self.assertTrue(worker.process_creator_vendor_event())
        update = db.table.return_value.update.call_args.args[0]
        self.assertEqual(update["last_error"], "unavailable")
        self.assertIsNone(update["lease_token"])
