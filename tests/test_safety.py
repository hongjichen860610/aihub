import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from hub import safety, projects


class SafetyTests(unittest.TestCase):
    def test_stale_pid(self):
        with patch.object(safety, "leader_stamp", return_value="new"), \
             patch.object(os, "killpg") as kill:
            for entry in ({"pid": 123}, {"pid": 123, "directory": "/", "stamp": "old"}):
                self.assertFalse(safety.terminate(entry, {"path": "/"}))
            kill.assert_not_called()

    def test_group_probe_permission_error(self):
        for groups, expected in (("1 2", True), ("", False), ("123", False)):
            with patch.object(safety, "owned", return_value=True), \
                 patch.object(os, "killpg", side_effect=lambda pid, sig: None if sig else self.denied()), \
                 patch.object(subprocess, "check_output", return_value=groups), \
                 patch.object(safety.time, "sleep"):
                self.assertEqual(safety.terminate({"pid": 123}, {}), expected)

    @staticmethod
    def denied():
        raise PermissionError()

    def test_managed_group(self):
        with tempfile.TemporaryDirectory() as root, subprocess.Popen(
                ["sleep", "30"], cwd=root, start_new_session=True) as child:
            try:
                entry = safety.remember(child, root, "sleep 30")
                self.assertTrue(projects.ps_table()[child.pid]["stamp"])
                self.assertFalse(safety.owned(entry, {"path": "/"}))
                self.assertTrue(safety.terminate(entry, {"path": root}))
            finally:
                if child.poll() is None:
                    child.terminate()

    def test_same_names(self):
        with tempfile.TemporaryDirectory() as root:
            for key in ("a", "b"):
                src = Path(root, key, "node_modules")
                src.mkdir(parents=True)
                dst = Path(root, key + "-node_modules")
                ident = safety.identity(src)
                self.assertTrue(safety.move_exact(src, dst, ident)[0])
            self.assertFalse(safety.move_exact(Path(root, "a-node_modules"), src, ident)[0])
            src.mkdir()
            self.assertFalse(safety.move_exact(dst, src, ident)[0])
            src.rmdir()
            self.assertTrue(safety.move_exact(dst, src, ident)[0])
            self.assertEqual(ident, safety.identity(src))
