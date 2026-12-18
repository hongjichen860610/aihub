from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
import json

from hub import resources


class ResourceTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.projects = []
        self.saved = []
        for name in ("a", "b"):
            root = self.root / name
            root.mkdir()
            self.projects.append(dict(id=name, name=name, path=str(root), env={}, running=False,
                                      pids=[], start="TOKEN=marker_not_for_api python3 demo.py"))
            self.saved.append(dict(id=name, path=str(root)))
        self.index = {"items": [], "updated": 12}
        self.state = {"projects": self.projects, "listeners": []}
        for obj, method, value in [
            (resources.status_cache.projects, "read", self.state),
            (resources.status_cache.assets, "read", self.index),
            (resources, "load_env_prefs", {str(self.root / "a"): {"python": "3.13"}}),
            (resources, "load_projects", self.saved),
            (resources, "local_versions", {"python3": "3.9.1"}),
            (resources, "tool_labels", {"claude": "Claude Code"})
        ]:
            mock = patch.object(obj, method, return_value=value)
            mock.start()
            self.addCleanup(mock.stop)

    def test_shared_dependency(self):
        dep = self.root / "a/node_modules"
        dep.mkdir()
        (self.root / "b/node_modules").symlink_to(dep)
        self.index["items"].append(dict(id="asset", real_path=str(dep), size=500))
        links = [next(e for e in p["links"] if e["kind"] == "依赖")
                 for p in resources.resources()["projects"]]
        self.assertEqual(links[0]["id"], links[1]["id"])
        self.assertEqual(links[1]["source"], "符号链接")
        self.assertEqual(links[1]["asset"], "asset")

    def test_default_and_binding(self):
        self.projects[0]["env"] = {"requirements": {"python": {"spec": ">=3.12", "source": ".python-version"}}}
        result = resources.resources()
        self.assertNotIn("marker_not_for_api", json.dumps(result))
        a, b = result["projects"]
        self.assertFalse(a["links"][0]["matches"])
        self.assertEqual(a["links"][0]["binding"], "3.13")
        self.assertEqual(b["links"][0]["source"], "启动命令推断")

    def test_process_evidence(self):
        self.projects[0].update(pids=[41, 42], managed_pids=[41, 43])
        self.state["listeners"].append({"pid": 42, "port": 8888})
        links = {e["pid"]: e for e in resources.resources()["projects"][0]["links"] if "pid" in e}
        self.assertEqual(links[41]["source"], "托管进程组")
        self.assertEqual(links[42]["ports"], [8888])
        self.assertEqual(links[43]["ports"], [])

    @patch("hub.resources.save_projects")
    def test_binding_validation(self, save):
        request = dict(project="a", tool="claude", enabled=True)
        for key, value in (("project", "gone"), ("tool", "unknown"), ("enabled", "false")):
            self.assertFalse(resources.set_tool({**request, key: value})["ok"])
        save.assert_not_called()
        for _ in range(2):
            self.assertTrue(resources.set_tool(request)["ok"])
        self.assertEqual(self.saved[0]["linked_tools"], ["claude"])
        self.assertNotIn("linked_tools", self.saved[1])
        self.assertTrue(resources.set_tool(dict(request, enabled=False))["ok"])
        self.assertNotIn("linked_tools", self.saved[0])
