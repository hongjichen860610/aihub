from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from hub import projects, status_cache, storage


class PerformanceTests(TestCase):
    def test_shared_probe_expiry_and_invalidation(self):
        probe = status_cache.Probe(5)
        collect = Mock(return_value={"ok": True})
        with patch.object(status_cache, "monotonic", return_value=1) as clock:
            with ThreadPoolExecutor(max_workers=8) as pool:
                list(pool.map(lambda _: probe.read(collect), range(20)))
            self.assertEqual(collect.call_count, 1)
            clock.return_value = 6
            probe.read(collect)
            self.assertEqual(collect.call_count, 2)
            with TemporaryDirectory() as tmp:
                storage.write_json_file(Path(tmp) / "example.json", {})
            probe.read(collect)
            self.assertEqual(collect.call_count, 3)

    def test_failed_probe_retries(self):
        probe = status_cache.Probe(5)
        collect = Mock(side_effect=[RuntimeError(), 5])
        with self.assertRaises(RuntimeError):
            probe.read(collect)
        self.assertEqual(probe.read(collect), 5)

    def test_log_revision(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "demo.log"
            with patch.object(projects, "log_path_for", return_value=str(path)):
                path.write_text("first")
                revision = projects.read_log({})["revision"]
                self.assertTrue(projects.read_log({}, previous=revision)["unchanged"])
                path.write_text("second")
                self.assertEqual(projects.read_log({}, previous=revision)["lines"], ["second"])
