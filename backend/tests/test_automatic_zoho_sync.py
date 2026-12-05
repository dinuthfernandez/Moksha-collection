import asyncio
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from fastapi.testclient import TestClient

from app import database, deps

with patch.object(database, "get_supabase") as startup_supabase:
    startup_supabase.return_value.table.return_value.select.return_value.eq.return_value.limit.return_value.execute.return_value.data = []
    from app.main import app
    from app.services import superadmin_state, zoho_inventory


class AutomaticZohoSyncTests(unittest.TestCase):
    def test_setting_is_persisted_and_invalid_data_fails_closed(self):
        table = Mock()
        read = table.select.return_value.eq.return_value.limit.return_value.execute
        read.return_value.data = []
        with patch.object(zoho_inventory, "get_supabase") as client:
            client.return_value.table.return_value = table
            self.assertTrue(zoho_inventory.get_automatic_sync_enabled())
            zoho_inventory.set_automatic_sync_enabled(False)
            table.upsert.assert_called_once_with({"key": "zoho_automatic_sync", "value": {"enabled": False}})
            read.return_value.data = [{"value": {"enabled": False}}]
            self.assertFalse(zoho_inventory.get_automatic_sync_enabled())
            for bad in (None, [{"value": {"enabled": "false"}}]):
                read.return_value.data = bad
                with self.assertRaises(ValueError):
                    zoho_inventory.get_automatic_sync_enabled()

    def test_loop_runs_only_when_setting_is_enabled(self):
        async def run(enabled=None, error=None):
            sync = AsyncMock()
            with (
                patch.object(zoho_inventory, "get_settings", return_value=SimpleNamespace(zoho_inventory_sync_interval_seconds=3600)),
                patch.object(zoho_inventory, "get_automatic_sync_enabled", return_value=enabled, side_effect=error),
                patch.object(zoho_inventory, "sync_products_to_supabase", sync),
                patch.object(zoho_inventory.asyncio, "sleep", new_callable=AsyncMock, side_effect=asyncio.CancelledError),
            ):
                with self.assertRaises(asyncio.CancelledError):
                    await zoho_inventory.sync_loop()
                self.assertFalse(zoho_inventory._automatic_checking)
                remaining = (zoho_inventory._automatic_next_check - datetime.now(timezone.utc)).total_seconds()
                self.assertGreater(remaining, 3590)
                self.assertLessEqual(remaining, 3600)
            return sync.await_count

        self.assertEqual(asyncio.run(run(True)), 1)
        self.assertEqual(asyncio.run(run(False)), 0)
        self.assertEqual(asyncio.run(run(error=RuntimeError("database unavailable"))), 0)

    def test_shared_schedule_requires_a_fresh_heartbeat(self):
        table = Mock()
        read = table.select.return_value.eq.return_value.limit.return_value.execute
        now = datetime.now(timezone.utc)
        next_check = (now + timedelta(minutes=45)).isoformat()
        with patch.object(zoho_inventory, "get_supabase") as client:
            client.return_value.table.return_value = table
            read.return_value.data = []
            self.assertFalse(zoho_inventory.automatic_sync_schedule()["scheduler_online"])
            read.return_value.data = [{"value": {
                "checking": False, "next_check_at": next_check, "heartbeat_at": now.isoformat(),
            }}]
            schedule = zoho_inventory.automatic_sync_schedule()
            self.assertTrue(schedule["scheduler_online"])
            self.assertEqual(schedule["next_check_at"], next_check)
            read.return_value.data[0]["value"]["heartbeat_at"] = (now - timedelta(minutes=2)).isoformat()
            schedule = zoho_inventory.automatic_sync_schedule()
            self.assertFalse(schedule["scheduler_online"])
            self.assertIsNone(schedule["next_check_at"])
            read.return_value.data[0]["value"]["checking"] = "false"
            with self.assertRaises(ValueError):
                zoho_inventory.automatic_sync_schedule()

    def test_publisher_stores_schedule_and_heartbeat(self):
        async def run():
            saved = asyncio.Event()
            values = []

            def write(value):
                values.append(value)
                loop.call_soon_threadsafe(saved.set)

            loop = asyncio.get_running_loop()
            next_check = datetime.now(timezone.utc) + timedelta(minutes=45)
            with (
                patch.object(zoho_inventory, "_automatic_next_check", next_check),
                patch.object(zoho_inventory, "_automatic_checking", False),
                patch.object(zoho_inventory, "_write_automatic_schedule", side_effect=write),
            ):
                task = asyncio.create_task(zoho_inventory._publish_automatic_schedule(asyncio.Event()))
                try:
                    await asyncio.wait_for(saved.wait(), 2)
                finally:
                    task.cancel()
                    with self.assertRaises(asyncio.CancelledError):
                        await task
            self.assertEqual(values[0]["next_check_at"], next_check.isoformat())
            self.assertFalse(values[0]["checking"])
            self.assertLess((datetime.now(timezone.utc) - datetime.fromisoformat(values[0]["heartbeat_at"])).total_seconds(), 5)

        asyncio.run(run())

    def test_api_requires_superadmin_and_reports_database_failures(self):
        client = TestClient(app)
        settings = SimpleNamespace(superadmin_password="configured")
        with (
            patch.object(deps, "get_settings", return_value=settings),
            patch.object(deps, "is_valid_superadmin_token", return_value=True),
            patch.object(superadmin_state, "_maintenance", {"enabled": False, "message": "", "eta": "", "since": None}),
            patch.object(zoho_inventory, "get_automatic_sync_enabled", return_value=False) as read,
            patch.object(zoho_inventory, "set_automatic_sync_enabled") as save,
            patch.object(zoho_inventory, "automatic_sync_schedule", return_value={"next_check_at": None, "checking": False, "scheduler_online": False}),
        ):
            self.assertEqual(client.get("/api/superadmin/zoho-sync/automatic").status_code, 401)
            self.assertEqual(client.post("/api/superadmin/zoho-sync/automatic", json={"enabled": False}).status_code, 401)
            headers = {"Authorization": "Bearer test"}
            response = client.get("/api/superadmin/zoho-sync/automatic", headers=headers)
            self.assertEqual(response.json()["enabled"], False)
            self.assertIn("next_check_at", response.json())
            self.assertIn("checking", response.json())
            self.assertIn("scheduler_online", response.json())
            self.assertEqual(response.headers["cache-control"], "no-store")
            self.assertEqual(client.post("/api/superadmin/zoho-sync/automatic", headers=headers, json={"enabled": True}).json(), {"enabled": True})
            save.assert_called_once_with(True)
            self.assertEqual(client.post("/api/superadmin/zoho-sync/automatic", headers=headers, json={"enabled": "false"}).status_code, 422)
            read.side_effect = RuntimeError("database unavailable")
            save.side_effect = RuntimeError("database unavailable")
            self.assertEqual(client.get("/api/superadmin/zoho-sync/automatic", headers=headers).status_code, 503)
            self.assertEqual(client.post("/api/superadmin/zoho-sync/automatic", headers=headers, json={"enabled": False}).status_code, 503)

    def test_manual_sync_is_available_when_automatic_sync_is_off(self):
        client = TestClient(app)
        with (
            patch.object(deps, "get_settings", return_value=SimpleNamespace(superadmin_password="configured")),
            patch.object(deps, "is_valid_superadmin_token", return_value=True),
            patch.object(superadmin_state, "_maintenance", {"enabled": False, "message": "", "eta": "", "since": None}),
            patch.object(zoho_inventory, "get_automatic_sync_enabled", return_value=False),
            patch.object(zoho_inventory, "sync_products_to_supabase", new_callable=AsyncMock, return_value=2) as sync,
        ):
            response = client.post("/api/superadmin/actions/zoho-sync", headers={"Authorization": "Bearer test"})
            self.assertEqual(response.status_code, 200)
            sync.assert_awaited_once_with(full=True)


if __name__ == "__main__":
    unittest.main()
