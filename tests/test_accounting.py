import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from hub.accounting import measure


class AccountingTests(unittest.TestCase):
    def test_nested_links(self):
        with TemporaryDirectory() as root:
            parent = Path(root)
            child = parent / "deps"
            child.mkdir()
            (child / "file").write_bytes(b"123")
            (parent / "src").write_bytes(b"12")
            os.link(child / "file", parent / "link")
            (child / "cycle").symlink_to(parent)
            a, b = (dict(real_path=str(p)) for p in (parent, child))
            measure([a, b])
            self.assertEqual((a["total_size"], a["size"], b["size"]), (5, 2, 3))
            self.assertEqual((b["shared_size"], b["exclusive_size"]), (3, 0))
            self.assertTrue(a["nested_assets"])
            self.assertEqual(a["file_count"] + b["file_count"], 2)
            measure([a], max_files=1)
            self.assertEqual(a["scan_state"], "partial")

    def test_missing_virtual(self):
        items = [dict(real_path=p) for p in ("", "/does-not-exist-aihub")]
        measure(items)
        self.assertEqual([i["scan_state"] for i in items], ["virtual", "failed"])
