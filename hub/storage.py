from . import status_cache
import json
import os
import tempfile
from .core import BASE_DIR, PROJECTS_FILE, RUNTIME_FILE
from .database import Database

_store = None


def initialize(root=BASE_DIR):
    global _store
    _store = Database(root)
    return _store


def scan_history():
    return _store.history() if _store else []


# ---------------- 项目管理 ----------------

def load_json_file(path, default):
    if _store and str(path) in _store.paths:
        return _store.read(_store.paths[str(path)], default)
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def write_json_file(path, obj):
    if _store and str(path) in _store.paths:
        _store.write(_store.paths[str(path)], obj, _atomic_write)
    else:
        _atomic_write(path, json.dumps(obj, ensure_ascii=False, indent=2).encode())
    status_cache.invalidate()


def _atomic_write(path, raw):
    with tempfile.NamedTemporaryFile(dir=os.path.dirname(path), delete=False) as f:
        try:
            f.write(raw)
            f.flush()
            os.fsync(f.fileno())
            f.close()
            os.replace(f.name, path)
        finally:
            if os.path.exists(f.name):
                os.unlink(f.name)


def load_projects():
    data = load_json_file(PROJECTS_FILE, [])
    if isinstance(data, dict):
        data = data.get("projects") or []
    if not isinstance(data, list):
        return []
    return [p for p in data if isinstance(p, dict) and p.get("id") and p.get("path")]


def save_projects(projects):
    write_json_file(PROJECTS_FILE, projects)


def load_runtime():
    data = load_json_file(RUNTIME_FILE, {})
    return data if isinstance(data, dict) else {}


def save_runtime(runtime):
    write_json_file(RUNTIME_FILE, runtime)
