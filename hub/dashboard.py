"""Read-only overview and a small allowlist of search fields."""
import os
import shutil
import time
from urllib.parse import urlencode

from . import __version__, status_cache
from .agents import CATALOG, SWITCH
from .assets import assets_payload
from .core import BASE_DIR
from .models import account_status, clean_models, load_models
from .projects import collect_projects
from .tools import AI_TOOLS, load_custom_tools


def link(page, **params):
    return "/" + page + ("?" + urlencode(params) if params else "")


def overview():
    state = status_cache.projects.read(collect_projects)
    index = status_cache.assets.read(assets_payload)
    accounts = load_models()
    disk = shutil.disk_usage(BASE_DIR)
    issues, projects = [], []
    for p in state["projects"]:
        url = link("projects", id=p["id"])
        env = p.get("env") or {}
        if p.get("envBroken") or (env.get("issues") and not env.get("ignored")):
            issues.append([p["name"], "项目环境待检查", url])
        projects.append({**{k: p[k] for k in ("name", "running", "managed", "ports", "cpu", "mem")},
                         "url": url})
    projects.sort(key=lambda p: (not p["running"], -p["mem"], p["name"]))
    warnings = {"expired": "账号已过期", "low": "额度使用 ≥ 80%", "empty": "额度已用完"}
    for a in accounts:
        status = account_status(a)
        if status in warnings:
            issues.append([a.get("vendor") or "模型账号", warnings[status], link("models", id=a["id"])])
    summary = index["summary"]
    if not index["updated"] or summary.get("legacy"):
        issues.append(["资产索引", "请重新扫描", "/assets"])
    elif summary["incomplete"]:
        issues.append(["资产索引", f'{summary["incomplete"]} 项统计不完整', "/assets"])
    if disk.free < disk.total / 10:
        issues.append(["本机磁盘", "可用空间低于 10%", "/assets"])
    return dict(version=__version__, updated=time.time(), projects=projects,
                ports=len({l["port"] for l in state["listeners"]}),
                accounts=len(accounts), enabled=sum(account_status(a) != "off" for a in accounts),
                models=sum(len(a.get("models") or []) for a in accounts),
                alerts=issues, disk={"total": disk.total, "free": disk.free},
                load=os.getloadavg(), cores=os.cpu_count(), assets=summary, scanned=index["updated"])


def search_index():
    state = status_cache.projects.read(collect_projects)
    rows = []

    def add(kind, name, detail, url):
        rows.append([kind, name, detail, url])

    for p in state["projects"]:
        ports = sorted(set(p["ports"] + ([p["port"]] if p.get("port") else [])))
        add("项目", p["name"], " ".join(f":{n}" for n in ports) + " " + p["path"],
            link("projects", id=p["id"]))
    for l in state["listeners"]:
        add("端口", ":" + str(l["port"]), f'{l["command"]} · PID {l["pid"]} {l["project"]}',
            link("projects", port=l["port"], pid=l["pid"]))
    for a in load_models():
        vendor = a.get("vendor") or "模型账号"
        url = link("models", id=a["id"])
        add("账号", vendor, a.get("protocol", ""), url)
        for m in clean_models(a.get("models")):
            add("模型", m["name"], vendor + " · " + m["model_id"], url)
    for aid, name, *_ in (*CATALOG, SWITCH):
        add("Agent", name, "安装与配置", link("agents", id=aid))
    for t in AI_TOOLS:
        add("工具", t["label"], t["id"], link("tools", id=t["id"]))
    for t in load_custom_tools():
        add("工具", t["label"], "CLI", link("tools", id="custom:" + t["id"]))
    for i in status_cache.assets.read(assets_payload)["items"]:
        if not i.get("ignored"):
            add("资产", i["name"], " ".join([i.get("path") or "", *i.get("tags", [])]),
                link("assets", id=i["id"]))
    return {"rows": rows}
