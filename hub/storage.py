import json
import os
import tempfile
from .core import PROJECTS_FILE, RUNTIME_FILE


# ---------------- 项目管理 ----------------

def load_json_file(path, default):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def write_json_file(path, obj):
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8",
                                     dir=os.path.dirname(path), delete=False) as f:
        try:
            json.dump(obj, f, ensure_ascii=False, indent=2)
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
