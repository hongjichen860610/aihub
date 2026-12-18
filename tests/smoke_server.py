"""Start an isolated copy of the application on an ephemeral loopback port."""
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory


def main():
    source = Path(__file__).resolve().parents[1]
    with TemporaryDirectory() as folder:
        root = Path(folder)
        for name in ("hub", "web"):
            shutil.copytree(source / name, root / name, ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copy(source / "aihub.py", root)
        (root / "assets.json").write_text('{"notes":{}}')
        (root / "assets.index.json").write_text(json.dumps({
            "updated": 10, "items": [{"id": "demo", "name": "Demo", "size": 123}],
            "summary": {"count": 1, "total_size": 123}}))
        (root / "projects.json").write_text(json.dumps([{"id": "demo", "path": str(root)}]))
        for iteration in range(2):
            proc = subprocess.Popen([sys.executable, "-u", "-c", """
import webbrowser
from hub import server, storage
webbrowser.open = lambda url: None
http = server.ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
server.ALLOWED_HOSTS.add("127.0.0.1:%d" % http.server_port)
storage.initialize()
print(http.server_port)
http.serve_forever()
"""], cwd=root, env=dict(os.environ, HOME=str(root)), stdout=subprocess.PIPE, text=True)
            try:
                port = int(proc.stdout.readline())

                def call(path, body=None):
                    conn = HTTPConnection("127.0.0.1", port, timeout=25)
                    try:
                        conn.request("POST" if body else "GET", path,
                                     json.dumps(body) if body else None,
                                     {"Content-Type": "application/json", "X-AIHub": "1"})
                        res = conn.getresponse()
                        assert res.status == 200, (path, res.status)
                        data = res.read()
                        return json.loads(data) if path.startswith("/api/") else data
                    finally:
                        conn.close()

                for name in ("projects", "models", "assets", "tools", "resources", "agents"):
                    assert b"<!DOCTYPE html>" in call("/" + name)
                assert b"<!DOCTYPE html>" in call("/")
                binding = {"project": "demo", "tool": "ollama", "enabled": True}
                if not iteration:
                    assert call("/api/resources/tool", binding)["ok"]
                if not iteration:
                    assert call("/api/models/save", {"vendor": "Example", "alias": "Demo", "kind": "relay",
                               "base_url": "https://test.example/v1", "protocol": "responses",
                               "endpoints": {"openai": "https://test.example/v1"}})["ok"]
                account = call("/api/models")["accounts"][0]
                assert account["kind"] == "relay" and set(account["endpoints"]) == {"responses", "openai"}
                assert not account["key_set"]
                inventory = call("/api/agents")
                assert inventory["external"] == bool(iteration)
                assert next(a for a in inventory["agents"] if a["id"] == "ollama")["projects"][0]["id"] == "demo"
                assert call("/api/agents/management", {"mode": "external"})["external"]
                assert not call("/api/clis/restore", {"cli": "claude"})["ok"]
                links = call("/api/resources")["projects"][0]["links"]
                assert any(e["id"] == "tool:ollama" for e in links)
                if iteration:
                    assert call("/api/resources/tool", dict(binding, enabled=False))["ok"]
                    assert not any(e["kind"] == "工具" for e in call("/api/resources")["projects"][0]["links"])
                assert call("/api/dashboard")["assets"]["count"] == 1
                assert any(row[1] == "Demo" for row in call("/api/search")["rows"])
                assert call("/api/version")["version"]
                assert len(call("/api/assets/history")["history"]) == 1
                assert call("/api/assets/summary")["count"] == 1
                if not iteration:
                    assert call("/api/assets/note", {"id": "demo", "note": "saved"})["ok"]
                assert call("/api/assets")["items"][0]["note"] == "saved"
            finally:
                proc.terminate()
                proc.wait(timeout=5)
                proc.stdout.close()
        subprocess.run([sys.executable, "aihub.py", "--export-initial", "backup"],
                       check=True, cwd=root)
        assert json.loads((root / "backup/assets.json").read_text()) == {"notes": {}}
        print("Isolated HTTP pages, SQLite write, restart and backup export passed")


if __name__ == "__main__":
    main()
