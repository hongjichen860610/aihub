import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from hub import assets, storage
from hub.database import Database, export_initial


class StorageTests(TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.path = self.root / "projects.json"
        self.path.write_text('[{"id":"one","path":"/test"}]')

    def open(self):
        db = Database(self.root)
        self.addCleanup(db.close)
        return db

    def test_roundtrip_restart_and_backup(self):
        original = self.path.read_bytes()
        db = self.open()
        self.assertEqual(db.path.stat().st_mode & 0o777, 0o600)
        with patch.object(storage, "_store", db), patch.object(storage, "PROJECTS_FILE", self.path):
            rows = storage.load_projects()
            self.assertEqual(rows[0]["id"], "one")
            rows[0]["name"] = "试验"
            storage.save_projects(rows)
            self.assertEqual(json.loads(self.path.read_text()), rows)
        db.close()
        self.assertEqual(self.open().read(self.path.name, []), rows)
        self.path.write_text("[]")
        other = self.open()
        self.assertEqual(other.read(self.path.name, None), [])
        export_initial(self.root, self.root / "backup")
        self.assertEqual((self.root / "backup/projects.json").read_bytes(), original)

    def test_failed_mirror_rolls_back(self):
        db = self.open()
        with patch.object(storage, "_store", db), patch.object(
                storage, "_atomic_write", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                storage.write_json_file(self.path, [])
        self.assertEqual(db.read(self.path.name, []), json.loads(self.path.read_text()))

    def test_validation_and_transaction(self):
        db = self.open()
        self.path.write_text("[]")
        invalid = self.root / "assets.index.json"
        invalid.write_text("{bad")
        with self.assertRaises(ValueError):
            Database(self.root)
        self.assertEqual(db.read(self.path.name, [])[0]["id"], "one")
        invalid.write_text('{"items":{}}')
        with self.assertRaises(ValueError):
            Database(self.root)
        with self.assertRaises(ValueError):
            db.write("models.json", [{"key": "dummy"}], storage._atomic_write)

    def test_newer_schema_refused(self):
        db = self.open()
        db.db.execute("PRAGMA user_version=99")
        with self.assertRaises(RuntimeError):
            Database(self.root)

    def test_parallel_notes_without_index_rewrite(self):
        db = self.open()
        with patch.object(storage, "_store", db), patch.object(
                assets, "ASSETS_FILE", str(self.root / "assets.json")), patch.object(
                assets, "_load_assets_index", side_effect=AssertionError):
            with ThreadPoolExecutor(max_workers=6) as pool:
                list(pool.map(lambda n: assets.handle_assets_note(
                    {"id": str(n), "note": "test"}), range(20)))
            self.assertEqual(len(assets.load_assets_config()["notes"]), 20)

    def test_scan_history_no_duplicates(self):
        db = self.open()
        data = {"updated": 1, "items": [], "summary": {"count": 1}}
        for ts in (1, 1, 2):
            data["updated"] = ts
            db.write("assets.index.json", data, storage._atomic_write)
        self.assertEqual([s["updated"] for s in db.history()], [2, 1])
        self.assertEqual(self.open().history(), db.history())
