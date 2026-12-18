from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from hub import (accounting, assets, cleanup, core, pages, projects,
                 server, snapshots, verification, __version__)


class IntegrationTests(TestCase):
    def test_pages_and_version(self):
        self.assertEqual(Path(core.BASE_DIR), Path(__file__).resolve().parents[1])
        for name in ("projects", "models", "tools", "assets", "api/version"):
            request = object.__new__(server.Handler)
            request.path = "/" + name
            request.headers = {"Host": f"127.0.0.1:{core.PORT}"}
            request.requestline = f"GET /{name} HTTP/1.1"
            request.request_version = "HTTP/1.1"
            request.wfile = BytesIO()
            request.do_GET()
            response = request.wfile.getvalue().decode()
            self.assertIn("200 OK", response)
            if name == "api/version":
                self.assertIn(__version__, response)
            else:
                self.assertIn(pages.render(name), response)
                self.assertNotIn("{{js}}", response)
                self.assertNotIn("{{css}}", response)

    def test_restart_requires_successful_stop(self):
        with patch.object(projects, "project_by_id", return_value={"id": "test"}), \
             patch.object(projects, "load_runtime", return_value={}), \
             patch.object(projects, "start_project") as start:
            self.assertFalse(projects.handle_project_action({"action": "restart"})["ok"])
            start.assert_not_called()

    def test_stale_listener(self):
        with patch.object(projects, "list_listeners", return_value=[
                {"pid": 123456, "port": 8765}]), \
             patch.object(projects, "ps_table", return_value={123456: {"stamp": "new"}}), \
             patch.object(projects.os, "kill") as kill:
            self.assertFalse(projects.kill_listener_process(123456, "old", 8765)["ok"])
            kill.assert_not_called()

    def test_scan_is_static_by_default(self):
        with TemporaryDirectory() as root, \
             patch.object(verification, "detect_project", return_value={"start": "dummy"}), \
             patch.object(verification, "env_report", return_value={}), \
             patch.object(verification, "detect_admin_paths", return_value=[]), \
             patch.object(verification, "mark_ai_services", side_effect=lambda data: data), \
             patch.object(verification, "auto_verify_services") as run:
            self.assertTrue(verification.rules_analyze(root)["ok"])
            run.assert_not_called()
            verification.rules_analyze(root, True)
            run.assert_called_once()

    def test_cleanup_and_undo(self):
        with TemporaryDirectory(dir="/private/tmp") as tmp:
            root = Path(tmp).resolve()
            (root / ".Trash").mkdir()
            path = root / "node_modules"
            path.mkdir()
            (path / "marker").write_text("saved")
            item = assets._asset_record(str(path), "deps", "dependency", "test", {})
            accounting.measure([item])
            assets.ensure_reclaim(item)
            with patch.object(cleanup, "HOME", str(root)), \
                 patch.object(cleanup, "ASSETS_CLEANUP_LOG_FILE", str(root / "history.json")), \
                 patch.object(cleanup, "_load_assets_index", return_value={"items": [item]}), \
                 patch.object(cleanup, "load_assets_config", return_value={}), \
                 patch.object(cleanup, "handle_assets_scan"):
                self.assertFalse(cleanup._cleanup_asset_check(dict(item, status="running"))[0])
                self.assertFalse(cleanup._cleanup_asset_check(dict(item, identity=None))[0])
                result = cleanup.handle_assets_cleanup({"ids": [item["id"]]})
                self.assertTrue(result["ok"], result)
                self.assertFalse(path.exists())
                entry = cleanup.assets_cleanup_log_payload()["entries"][0]
                self.assertTrue(cleanup.handle_assets_undo(entry)["ok"])
                self.assertEqual((path / "marker").read_text(), "saved")
                self.assertFalse(cleanup.handle_assets_undo(entry)["ok"])

    def test_active_parent(self):
        with patch.object(cleanup, "load_runtime", return_value={}), \
             patch.object(cleanup, "list_listeners", return_value=[{"pid": 101}]), \
             patch.object(cleanup, "pids_cwd", return_value={101: "/project/web"}):
            self.assertTrue(cleanup.project_active("/project"))
            self.assertFalse(cleanup.project_active("/project-two"))

    def test_summary_and_snapshots(self):
        old = {"id": "a", "size": 42, "exclusive_size": 0, "shared_size": 42,
               "scan_state": "complete", "exclusive_allocated": 0}
        new = dict(old, size=56)
        self.assertEqual(assets.assets_summary([old])["total_size"], 42)
        with patch.object(snapshots, "_snapshot_items", side_effect=[([old], 1), ([new], 2)]):
            self.assertEqual(snapshots.assets_diff_payload("a", "b")["summary"]["size_delta"], 14)
        with patch.object(snapshots, "_snapshot_items", side_effect=[([{}], 1), ([new], 2)]):
            self.assertFalse(snapshots.assets_diff_payload("a", "b")["ok"])
