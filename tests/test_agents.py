import json
import plistlib
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from hub import agents, cli


class AgentTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.settings = self.root / ".claude/settings.json"
        self.settings.parent.mkdir()
        self.settings.write_text('{"env":{"ANTHROPIC_MODEL":"other","ANTHROPIC_AUTH_TOKEN":"private-value"}}')
        self.state = {"claude": {"active": {"account": "test", "model": "demo"},
                                 "backup": {"existed": True, "content": {}}}}
        for ctx in (patch.multiple(agents, HOME=tmp.name, APP_DIRS=(self.root,), ENV={"PATH": tmp.name}),
                    patch.multiple(cli, HOME=tmp.name, CLAUDE_SETTINGS_FILE=str(self.settings)),
                    patch.object(cli, "load_cli_state", return_value=self.state),
                    patch.object(cli, "save_cli_state"),
                    patch.object(agents, "load_projects", return_value=[{"id": "test", "linked_tools": ["codex"]}])):
            ctx.start()
            self.addCleanup(ctx.stop)

    def test_inventory(self):
        (self.root / ".zshrc").write_text("export ANTHROPIC_API_KEY=private-value")
        exe = self.root / "codex"
        exe.write_text("#!/bin/sh\nexit 1")
        exe.chmod(0o700)
        (self.root / "package.json").write_text('{"name":"@openai/codex","version":"1.2.3"}')
        with patch.object(agents, "processes", return_value=[("42", str(exe)), ("43", "codex-helper")]), \
                patch("subprocess.Popen", side_effect=AssertionError):
            result = agents.inventory()
        rows = {a["id"]: a for a in result["agents"]}
        self.assertEqual(rows["codex"]["version"], "1.2.3")
        self.assertEqual(rows["codex"]["pids"], ["42"])
        self.assertEqual(rows["codex"]["projects"][0]["id"], "test")
        self.assertEqual(rows["claude"]["config_state"], "文件存在")
        self.assertFalse(rows["claude"]["cli"])
        self.assertEqual(result["drift"]["keys"], ["ANTHROPIC_MODEL"])
        self.assertEqual(result["conflicts"][0]["keys"], ["ANTHROPIC_API_KEY"])
        self.assertNotIn("private-value", json.dumps(result))

    def test_switch(self):
        self.assertFalse(agents.open_switch()["ok"])
        app = self.root / "CC Switch.app"
        info = app / "Contents/Info.plist"
        info.parent.mkdir(parents=True)
        info.write_bytes(plistlib.dumps([]))
        self.assertEqual(agents.version_of(app, None), "")
        info.write_bytes(plistlib.dumps({"CFBundleShortVersionString": "4.0.57"}))
        row = agents.describe(agents.SWITCH, None, [])
        self.assertIsNone(row["pids"])
        self.assertEqual(row["version"], "4.0.57")
        with patch("subprocess.run") as run:
            self.assertTrue(agents.open_switch()["ok"])
            self.assertEqual(run.call_args.args[0], ["/usr/bin/open", str(app)])

    def test_external(self):
        before = self.settings.read_bytes()
        active = cli.claude_binding()
        self.assertFalse(cli.set_management({"mode": "invalid"})["ok"])
        self.assertFalse(cli.external_management())
        self.assertTrue(cli.set_management({"mode": "external"})["ok"])
        with patch.object(cli, "get_secret", side_effect=AssertionError):
            self.assertIsNone(cli.claude_binding())
            self.assertIsNone(cli.claude_call_config()[1])
            self.assertFalse(cli.apply_claude_binding("test", "demo")["ok"])
            self.assertFalse(cli.verify_claude_binding()["ok"])
            self.assertFalse(cli.restore_claude_binding()["ok"])
        self.assertTrue(cli.set_management({"mode": "aihub"})["ok"])
        self.assertEqual(cli.claude_binding(), active)
        self.assertEqual(self.settings.read_bytes(), before)

    def test_missing_or_invalid_backup(self):
        before = self.settings.read_bytes()
        for backup in (None, {"existed": True}):
            self.state["claude"]["backup"] = backup
            self.assertFalse(cli.restore_claude_binding()["ok"])
            self.assertEqual(self.settings.read_bytes(), before)
