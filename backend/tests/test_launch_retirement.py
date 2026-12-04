import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from app import database

with patch.object(database, "get_supabase") as startup_supabase:
    startup_supabase.return_value.table.return_value.select.return_value.eq.return_value.limit.return_value.execute.return_value.data = []
    from app.main import app
    from app.services import superadmin_state


class LaunchRetirementTests(unittest.TestCase):
    def test_launch_api_endpoints_are_unavailable(self):
        with patch.object(superadmin_state, "_maintenance", {"enabled": False, "message": "", "eta": "", "since": None}):
            client = TestClient(app)
            self.assertEqual(client.get("/api/launch/status").status_code, 404)
            self.assertIn(client.post("/api/launch/trigger").status_code, (404, 405))
