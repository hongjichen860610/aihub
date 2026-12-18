from copy import deepcopy
from datetime import date, timedelta
import io
import json
from unittest import TestCase
from unittest.mock import patch
from urllib.error import HTTPError

from hub import models, protocols, tools


class ProviderTests(TestCase):
    def setUp(self):
        self.rows = []
        self.base = "https://vendor.example/v1"
        self.secret = "demo-not-a-real-key"
        self.patch(models, "load_models", side_effect=lambda: deepcopy(self.rows))
        self.patch(models, "save_models", side_effect=lambda a: self.rows.__setitem__(slice(None), deepcopy(a)))
        self.write = self.patch(models, "set_secret", return_value=(True, ""))
        self.read = self.patch(models, "get_secret", return_value=self.secret)
        self.patch(tools, "load_models", side_effect=lambda: deepcopy(self.rows))
        self.patch(tools, "get_secret", return_value=self.secret)
        self.net = self.patch(protocols, "open_api", side_effect=AssertionError("unexpected network"))
        self.payload = dict(vendor="Example", alias="Work", kind="relay", models="demo",
                            protocol="openai", base_url=self.base, key=self.secret,
                            endpoints={"responses": self.base, "anthropic": "https://vendor.example/anthropic"})

    def patch(self, obj, name, **kwargs):
        ctx = patch.object(obj, name, **kwargs)
        self.addCleanup(ctx.stop)
        return ctx.start()

    def save(self, **changes):
        result = models.handle_model_save(dict(self.payload, **changes))
        self.assertTrue(result["ok"], result)
        self.assertNotIn(self.secret, json.dumps([self.rows, result]))
        return result["account"]

    def test_accounts(self):
        first = self.save()
        second = self.save(alias="Personal", kind="coding")
        self.assertNotEqual(first["key_ref"], second["key_ref"])
        self.assertFalse(models.handle_model_save(self.payload)["ok"])
        self.assertEqual(self.write.call_count, 2)
        self.assertEqual({a["vendor"] for a in tools.http_tool_accounts()}, {"Example · Work", "Example · Personal"})
        sub = self.save(alias="Plan", kind="subscription", key="", base_url="", endpoints={})
        self.assertFalse(sub["key_set"])
        self.assertEqual(self.write.call_count, 2)

    def test_legacy_read_without_write(self):
        self.rows.append(dict(id="old", vendor="Kimi", base_url=self.base, anthropic_base_url="https://other.example"))
        old = models.collect_models()["accounts"][0]
        self.assertEqual(old["kind"], "unknown")
        self.assertEqual(old["endpoints"]["openai"], self.base)
        self.assertEqual(models.anthropic_base(old), "https://other.example")
        self.assertNotIn("kind", self.rows[0])
        self.read.assert_not_called()
        self.write.assert_not_called()

    def test_bad_endpoint_and_changed_target(self):
        for invalid in ("https://test.example?key=fake", "ftp://test.example", "https://user@test.example",
                        "https://test.example/v1/responses"):
            self.assertFalse(models.handle_model_save(dict(self.payload, base_url=invalid))["ok"])
        self.write.assert_not_called()
        a = self.save()
        for fn in (models.handle_model_fetch, models.handle_model_test):
            self.assertFalse(fn(dict(id=a["id"], base_url="https://other.example", probe=True))["ok"])
        self.read.assert_not_called()
        self.net.assert_not_called()

    def test_wire_formats_and_results(self):
        account = self.save()
        cases = [
            ("openai", "/v1/chat/completions", {"choices": [{"message": {"content": "OK"}}]}),
            ("anthropic", "/anthropic/v1/messages", {"content": [{"type": "text", "text": "OK"}]}),
            ("responses", "/v1/responses", {"output": [{"type": "message", "content": [
                {"type": "output_text", "text": "OK"}]}]}),
        ]
        for protocol, suffix, response in cases:
            self.net.side_effect = lambda *a, **k: io.BytesIO(json.dumps(response).encode())
            result = models.handle_model_test(dict(id=account["id"], protocol=protocol, probe=True))
            self.assertTrue(result["ok"], result)
            self.assertTrue(result["persisted"])
            req = self.net.call_args.args[0]
            self.assertEqual(req.full_url, "https://vendor.example" + suffix)
            body = json.loads(req.data)
            self.assertEqual(body.get("max_tokens", body.get("max_output_tokens")), 32)
            self.assertIn("input" if protocol == "responses" else "messages", body)
            self.assertEqual(req.get_header("X-api-key" if protocol == "anthropic" else "Authorization"),
                             self.secret if protocol == "anthropic" else "Bearer " + self.secret)
            self.rows[0].update(protocol=protocol, base_url=account["endpoints"][protocol])
            self.assertEqual(tools.call_http_model(account["id"], "demo", "hi", "sys")[0], "OK")
        self.assertEqual(set(self.rows[0]["checks"]), set(protocols.PATHS))
        updated = self.save(id=account["id"], key="", endpoints={"responses": "https://other.example"})
        self.assertEqual(set(updated["checks"]), {"openai"})
        self.assertEqual(self.save(id=account["id"], key="new-fake-key")["checks"], {})

    def test_reject_non_protocol_success_and_hide_details(self):
        a = self.save()
        self.net.side_effect = lambda *args, **kw: io.BytesIO(b'{"data":[{"id":"demo"}]}')
        args = dict(id=a["id"], probe=True)
        self.assertFalse(models.handle_model_test(args)["ok"])
        self.net.side_effect = HTTPError(self.base, 401, self.secret, {}, None)
        r = models.handle_model_test(args)
        self.assertIn("401", r["message"])
        self.assertNotIn(self.secret, json.dumps([r, self.rows]))
        self.assertFalse(models.handle_model_test(dict(args, key="trial"))["persisted"])

    def test_concurrent_edit(self):
        a = self.save()
        def change(*args, **kwargs):
            self.rows[0]["alias"] = "Updated"
            return "OK"
        with patch.object(models, "generate", side_effect=change):
            r = models.handle_model_test(dict(id=a["id"], probe=True))
        self.assertFalse(r["ok"])
        self.assertFalse(self.rows[0]["checks"])
        self.assertEqual(self.rows[0]["alias"], "Updated")

    def test_alerts(self):
        a = dict(quota=dict(limit=100, used=80), balance=5, balance_floor=5,
                 expire_at=(date.today()+timedelta(days=7)).isoformat())
        self.assertEqual(set(models.account_alerts(a)), {"soon", "low", "balance"})
        self.assertEqual(models.account_alerts(dict(a, enabled=False)), {})
        self.assertNotIn("balance", models.account_alerts(dict(a, balance=None)))
        self.assertEqual(models.account_status(dict(a, expire_at="2000-01-01")), "expired")
        self.assertEqual(models.account_status(dict(a, quota=dict(limit=100, used=100))), "empty")

    def test_claude_base_and_disabled(self):
        a = self.save(enabled=False, endpoints={"anthropic": self.base})
        self.assertEqual(models.anthropic_base(a), "https://vendor.example")
        self.assertFalse(models.handle_model_test(dict(id=a["id"], probe=True))["ok"])
        self.read.assert_not_called()

    def test_legacy_connection_check_is_not_a_probe(self):
        a = self.save()
        with patch.object(models, "open_api", return_value=io.BytesIO(b'{"data":[{"id":"demo"}]}')) as get:
            r = models.handle_model_test(dict(id=a["id"]))
        self.assertTrue(r["ok"])
        self.assertEqual(get.call_args.args[0].get_method(), "GET")
        self.assertFalse(self.rows[0]["checks"])
        self.net.assert_not_called()

    def test_kimi_probe(self):
        base = "https://api.moonshot.cn/v1"
        a = self.save(base_url=base, endpoints={"anthropic": base, "responses": base})
        self.assertEqual(a["endpoints"]["anthropic"], "https://api.moonshot.cn/anthropic")
        self.assertEqual(models.anthropic_base(a), "https://api.moonshot.cn/anthropic")
        for protocol, path, data in (
            ("openai", "v1/chat/completions", {"choices": [{"message": {"content": "OK"}}]}),
            ("responses", "v1/responses", {"output_text": "OK"}),
            ("anthropic", "anthropic/v1/messages", {"content": [{"type": "thinking"}, {"text": "OK"}]}),
        ):
            self.net.side_effect = lambda *args, **kw: io.BytesIO(json.dumps(data).encode())
            r = models.handle_model_test(dict(id=a["id"], probe=True, protocol=protocol, base_url=base))
            self.assertTrue(r["ok"])
            req = self.net.call_args.args[0]
            self.assertEqual(req.full_url, "https://api.moonshot.cn/" + path)
            self.assertIn(256, json.loads(req.data).values())
        self.assertEqual(protocols.api_root("https://other.example/v1", "anthropic"), "https://other.example/v1")

    def test_incomplete_probe(self):
        a = self.save()
        for protocol, data in (
            ("responses", {"incomplete_details": {"reason": "max_output_tokens"}}),
            ("openai", {"choices": [{"finish_reason": "length", "message": {"reasoning_content": "private"}}]}),
            ("anthropic", {"stop_reason": "max_tokens", "content": [{"type": "thinking"}]}),
        ):
            self.net.side_effect = lambda *args, **kw: io.BytesIO(json.dumps(data).encode())
            r = models.handle_model_test(dict(id=a["id"], probe=True, protocol=protocol))
            self.assertFalse(r["ok"])
            self.assertIn("上限", r["message"])
            self.assertNotIn("private", json.dumps(r))

    def test_parallel_protocols(self):
        a = self.save()
        def change(*args, **kwargs):
            self.rows[0]["checks"]["responses"] = {"ok": True}
            return "OK"
        with patch.object(models, "generate", side_effect=change):
            r = models.handle_model_test(dict(id=a["id"], probe=True))
        self.assertTrue(r["ok"])
        self.assertEqual(set(self.rows[0]["checks"]), {"openai", "responses"})

    def test_paths(self):
        self.assertEqual(protocols.api_root("https://test.example", "responses"), "https://test.example/v1")
        for path in ("/v1", "/api/paas/v4", "/v3"):
            url = "https://test.example" + path
            self.assertEqual(protocols.api_root(url + "/", "openai"), url)
        self.assertEqual(protocols.api_root(self.base, "anthropic"), self.base)
