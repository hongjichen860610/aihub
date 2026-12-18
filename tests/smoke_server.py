"""Start an isolated copy of the application on an ephemeral loopback port."""
from http.client import HTTPConnection
import json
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
"""], cwd=root, stdout=subprocess.PIPE, text=True)
            try:
                port = int(proc.stdout.readline())

                def call(path, body=None):
                    conn = HTTPConnection("127.0.0.1", port, timeout=5)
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

                for name in ("projects", "models", "assets", "tools"):
                    assert b"<!DOCTYPE html>" in call("/" + name)
                assert b"<!DOCTYPE html>" in call("/")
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
