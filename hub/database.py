"""SQLite document store with versioned schema and v1.1 JSON compatibility."""
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import threading

FILES = {
    "models.json": "accounts",
    "projects.json": "projects",
    "projects.runtime.json": None,
    "assets.index.json": "items",
    "assets.cleanup-log.json": "entries",
    "assets.json": None,
    "clis.json": None,
    "envs.json": None,
    "ai_tools.json": None,
}


def validate(name, data):
    field = FILES[name]
    if not isinstance(data, dict) and not (
            name in ("models.json", "projects.json") and isinstance(data, list)):
        raise ValueError(f"{name} 的顶层类型不正确")
    if field:
        rows = data if isinstance(data, list) else data.get(field)
        if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
            raise ValueError(f"{name} 缺少有效的 {field} 列表")
        if name == "models.json" and any(
                r.get(k) for r in rows for k in ("key", "api_key", "apiKey")):
            raise ValueError("models.json 含明文密钥，无法导入，请先迁移到钥匙串")


def encode(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


class Database:
    def __init__(self, root):
        self.root = Path(root)
        self.paths = {str(self.root / name): name for name in FILES}
        self.lock = threading.RLock()
        folder = self.root / ".aihub-data"
        folder.mkdir(mode=0o700, exist_ok=True)
        os.chmod(folder, 0o700)
        self.path = folder / "hub.sqlite3"
        self.db = sqlite3.connect(self.path, timeout=10, check_same_thread=False)
        try:
            os.chmod(self.path, 0o600)
            if self.db.execute("PRAGMA user_version").fetchone()[0] not in (0, 1):
                raise RuntimeError("数据库版本较新，已停止启动以保护数据")
            if self.db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise RuntimeError("SQLite 校验失败")
            self.db.execute("PRAGMA journal_mode=WAL")
            self._migrate()
        except Exception:
            self.db.close()
            raise

    def _migrate(self):
        # Import only changed files. Startup reconciles edits made by v1.1.
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            self.db.execute("""CREATE TABLE IF NOT EXISTS documents(
                name TEXT PRIMARY KEY, body TEXT NOT NULL, digest TEXT NOT NULL)""")
            self.db.execute("""CREATE TABLE IF NOT EXISTS scan_history(
                id INTEGER PRIMARY KEY, scanned REAL NOT NULL, summary TEXT NOT NULL)""")
            self.db.execute("""CREATE TABLE IF NOT EXISTS initial_backup(
                name TEXT PRIMARY KEY, original BLOB NOT NULL)""")
            first = self.db.execute("PRAGMA user_version").fetchone()[0] == 0
            for name in FILES:
                path = self.root / name
                existing = self.db.execute(
                    "SELECT digest FROM documents WHERE name=?", (name,)).fetchone()
                if not path.exists():
                    if existing:
                        raise RuntimeError(f"{name} 缺失，已保留数据库，请先恢复文件")
                    continue
                raw = path.read_bytes()
                digest = hashlib.sha256(raw).hexdigest()
                if existing == (digest,):
                    continue
                try:
                    data = json.loads(raw)
                    validate(name, data)
                except ValueError as exc:
                    raise ValueError(f"{name} 导入失败：{exc}") from exc
                if first:
                    self.db.execute("INSERT INTO initial_backup VALUES(?,?)", (name, raw))
                self._put(name, data, digest)
                if self.read(name, None) != data:
                    raise RuntimeError(f"{name} 迁移核对失败")
            self.db.execute("PRAGMA user_version=1")

    def _put(self, name, data, digest):
        self.db.execute("INSERT OR REPLACE INTO documents VALUES(?,?,?)",
                        (name, encode(data), digest))
        if name == "assets.index.json" and data.get("updated") and data.get("summary"):
            latest = self.db.execute(
                "SELECT scanned FROM scan_history ORDER BY id DESC LIMIT 1").fetchone()
            if latest != (data["updated"],):
                self.db.execute("INSERT INTO scan_history(scanned,summary) VALUES(?,?)",
                                (data["updated"], encode(data["summary"])))
                self.db.execute("DELETE FROM scan_history WHERE id <= (SELECT max(id)-100 FROM scan_history)")

    def history(self):
        with self.lock:
            rows = self.db.execute("SELECT scanned,summary FROM scan_history ORDER BY id DESC").fetchall()
        return [{"updated": ts, "summary": json.loads(body)} for ts, body in rows]

    def read(self, name, default):
        with self.lock:
            row = self.db.execute("SELECT body FROM documents WHERE name=?", (name,)).fetchone()
        return json.loads(row[0]) if row else default

    def write(self, name, data, mirror):
        validate(name, data)
        raw = json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False).encode()
        with self.lock, self.db:
            self._put(name, data, hashlib.sha256(raw).hexdigest())
            # If replace fails, roll back SQLite. If interrupted after replace,
            # the digest mismatch triggers reconciliation on next startup.
            mirror(self.root / name, raw)

    def close(self):
        with self.lock:
            self.db.close()


def export_initial(root, directory):
    path = (Path(root) / ".aihub-data/hub.sqlite3").resolve()
    db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
    try:
        directory = Path(directory)
        directory.mkdir(mode=0o700, exist_ok=False)
        for name, raw in db.execute("SELECT name,original FROM initial_backup"):
            if name in FILES:
                (directory / name).write_bytes(raw)
    finally:
        db.close()
