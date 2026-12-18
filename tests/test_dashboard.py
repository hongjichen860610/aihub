import json
from unittest import TestCase
from unittest.mock import patch

from hub import dashboard, pages


class DashboardTests(TestCase):
    def setUp(self):
        state = {"projects": [{"id": "project", "name": "App", "path": "/tmp/demo",
                               "running": True, "managed": False, "ports": [1234],
                               "cpu": 3, "mem": 40, "start": "PRIVATE", "envBroken": True}],
                 "listeners": [{"port": 1234, "pid": 22, "command": "node", "project": "App"}]}
        index = {"summary": {"incomplete": 0}, "updated": 1,
                 "items": [{"id": "/tmp/a&b", "name": "demo", "note": "PRIVATE"},
                           {"id": "hidden", "name": "PRIVATE", "ignored": True}]}
        accounts = [{"id": "acct", "vendor": "Example", "key_ref": "PRIVATE",
                     "expire_at": "2000-01-01", "models": [{"model_id": "test-model"}]}]
        for obj, name, value in (
            (dashboard.status_cache.projects, "read", state),
            (dashboard.status_cache.assets, "read", index),
            (dashboard, "load_models", accounts),
            (dashboard, "load_custom_tools", [{"id": "one", "label": "Demo", "command": "PRIVATE"}])
        ):
            mock = patch.object(obj, name, return_value=value)
            mock.start()
            self.addCleanup(mock.stop)

    def test_catalog(self):
        rows = dashboard.search_index()["rows"]
        self.assertNotIn("PRIVATE", json.dumps(rows))
        self.assertEqual({r[0] for r in rows}, {"项目", "工具", "端口", "模型", "账号", "资产", "Agent"})
        self.assertIn("/assets?id=%2Ftmp%2Fa%26b", [r[-1] for r in rows])
        self.assertIn("/projects?port=1234&pid=22", [r[-1] for r in rows])

    def test_overview(self):
        data = dashboard.overview()
        self.assertEqual(data["ports"], 1)
        self.assertTrue(data["projects"][0]["running"])
        self.assertIn("账号已过期", [row[1] for row in data["alerts"]])
        self.assertNotIn("PRIVATE", json.dumps(data))

    def test_navigation(self):
        for page in ("dashboard", "projects", "tools", "models", "assets", "resources", "agents"):
            html = pages.render(page)
            self.assertEqual(html.count('aria-current="page"'), 1)
            self.assertIn('id="hub-search"', html)
            self.assertNotIn("{{nav}}", html)
