"""Project resource relationships, with evidence and explicit tool associations."""
import os
import re
import time

from . import safety, status_cache
from .assets import assets_payload
from .environment import load_env_prefs, local_versions, version_satisfies
from .projects import collect_projects
from .storage import load_projects, save_projects
from .agents import CATALOG
from .tools import load_custom_tools

RUNTIMES = {"python": "Python", "node": "Node.js", "java": "Java", "go": "Go",
            "rust": "Rust", "npm": "npm", "pnpm": "pnpm", "yarn": "Yarn", "bun": "Bun"}
LOCAL = {"python": "python3", "rust": "rustc"}
MARKERS = {"python": ("pyproject.toml", "requirements.txt", "Pipfile", ".venv"),
           "node": ("package.json",), "rust": ("Cargo.toml",), "go": ("go.mod",),
           "java": ("pom.xml", "build.gradle", "build.gradle.kts")}
DEPENDENCIES = ("node_modules", ".venv", "venv", "target", "build", "dist", ".gradle")


def tool_labels():
    labels = {t[0]: t[1] for t in CATALOG}
    labels.update({"custom:" + t["id"]: t["label"] for t in load_custom_tools()})
    return labels


@safety.serialized(safety.project_lock)
def set_tool(payload):
    project, tool, enabled = (payload.get(k) for k in ("project", "tool", "enabled"))
    if type(enabled) is not bool or not isinstance(tool, str) or not tool:
        return {"ok": False, "message": "无效的工具关联"}
    projects = load_projects()
    row = next((p for p in projects if p["id"] == project), None)
    if not row:
        return {"ok": False, "message": "项目已移除，请刷新"}
    linked = set(row.get("linked_tools") or [])
    if enabled:
        if tool not in tool_labels():
            return {"ok": False, "message": "工具已移除，请刷新"}
        linked.add(tool)
    else:
        linked.discard(tool)
    if linked:
        row["linked_tools"] = sorted(linked)
    else:
        row.pop("linked_tools", None)
    save_projects(projects)
    return {"ok": True}


def runtime_links(project, root, binding, local):
    req = project["env"].get("requirements") or {}
    pm = req.get("packageManager") or {}
    rt = project.get("runtime") or {}
    for key, label in RUNTIMES.items():
        decl = req.get(key) or {}
        spec = decl.get("spec") or ""
        source = decl.get("source") or ("package.json" if spec else "")
        if key == pm.get("name"):
            spec, source = pm.get("version", ""), "package.json"
        target = binding.get(key) or ""
        path = binding.get(key + "Path") or ""
        if key in ("python", "node"):
            path = path or rt.get("venv" if key == "python" else "node") or ""
        if not source:
            source = next((m for m in MARKERS.get(key, ()) if os.path.exists(os.path.join(root, m))), "")
        if not source and not spec and not target and not path:
            # Only inspect the executable, never return the full command or its arguments.
            match = re.match(r"^(?:[\w]+=[^\s]+\s+)*(?:\S*/)?([\w.-]+)(?:\s|$)",
                             (project.get("start") or "").strip())
            program = match.group(1) if match else ""
            if program in (key, LOCAL.get(key)) or (
                    key == "node" and program in ("npm", "yarn", "pnpm", "npx")):
                source = "启动命令推断"
            else:
                continue
        current = local.get(LOCAL.get(key, key)) or ""
        yield {"id": "env:" + key, "kind": "环境", "name": label, "spec": spec,
               "source": source or "项目配置", "binding": target, "path": path,
               "local": current, "matches": version_satisfies(current, spec) if spec else None}


def resources():
    state = status_cache.projects.read(collect_projects)
    index = status_cache.assets.read(assets_payload)
    prefs, local, labels = load_env_prefs(), local_versions(), tool_labels()
    linked = {p["id"]: p.get("linked_tools") or [] for p in load_projects()}
    assets = {i["real_path"]: i for i in index["items"] if i.get("real_path") and not i.get("ignored")}
    listeners = {l["pid"]: [] for l in state["listeners"]}
    for listener in state["listeners"]:
        listeners[listener["pid"]].append(listener["port"])
    projects = []
    for p in state["projects"]:
        root = os.path.realpath(os.path.expanduser(p["path"]))
        edges = list(runtime_links(p, root, prefs.get(root) or {}, local))
        seen = set()
        for name in DEPENDENCIES:
            path = os.path.join(root, name)
            if not os.path.isdir(path):
                continue
            real = os.path.realpath(path)
            if real in seen:
                continue
            seen.add(real)
            asset = assets.get(real, {})
            edges.append(dict(id="dep:" + real, kind="依赖", name=name, path=real,
                              source="符号链接" if os.path.islink(path) else "项目目录",
                              asset=asset.get("id"), size=asset.get("size"),
                              partial=bool(asset.get("truncated"))))
        for pid in sorted(set(p["pids"]) | set(p.get("managed_pids", []))):
            ports = sorted(set(listeners.get(pid, [])))
            edges.append(dict(id="pid:" + str(pid), kind="进程", name=f"PID {pid}",
                              pid=pid, ports=ports, source="托管进程组" if pid in p.get("managed_pids", [])
                              else "监听进程工作目录"))
        for tid in linked.get(p["id"], []):
            edges.append(dict(id="tool:" + tid, kind="工具", name=labels.get(tid, tid),
                              tool=tid, source="手动登记" if tid in labels else "工具已移除"))
        projects.append(dict(id=p["id"], name=p["name"], path=root, running=p["running"],
                             links=edges))
    return {"projects": projects, "tools": labels, "updated": time.time(), "scanned": index["updated"]}
