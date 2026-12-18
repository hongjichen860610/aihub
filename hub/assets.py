from hub import accounting
from hub import safety
import fnmatch
import os
import re
import shutil
import threading
import time
import uuid
from .core import (
    ASSETS_FILE,
    ASSETS_INDEX_FILE,
    BASE_DIR,
    DEFAULT_SCAN_ROOTS,
    ENV,
    HOME,
    OPENCLAW_PORT,
    PORT,
    port_open,
    run_cmd,
)
from .environment import scan_projects
from .projects import normalize_path
from .storage import load_json_file, load_projects, write_json_file
from .tools import ai_tools_payload, env_tools_payload


# ---------------- 本机资产清单（只读扫描） ----------------

ASSET_CATEGORY_LABELS = {
    "project": "项目", "cli": "CLI 工具", "runtime": "运行时", "dependency": "依赖",
    "model": "模型缓存", "container": "容器", "service": "后台服务", "other": "其他",
}
AI_KEYWORDS = (
    "workbuddy", "codebuddy", "claude", "ollama", "openclaw", "huggingface",
    "modelscope", "lm studio", "aihub", "ailearning", "cursor", "aider",
    "langchain", "embedding", "chatgpt", "openai", "gemini",
)
DEFAULT_ASSET_EXCLUDES = ["*/__pycache__/*", "*/.git/*", "*.log"]


def load_assets_config():
    cfg = load_json_file(ASSETS_FILE, {})
    if not isinstance(cfg, dict):
        cfg = {}
    roots = cfg.get("roots") or list(DEFAULT_SCAN_ROOTS)
    if isinstance(roots, str):
        roots = roots.splitlines()
    roots = [normalize_path(r) for r in roots if str(r).strip()]
    cfg["roots"] = [r for r in roots if r] or list(DEFAULT_SCAN_ROOTS)
    excl = cfg.get("exclude") or list(DEFAULT_ASSET_EXCLUDES)
    if isinstance(excl, str):
        excl = excl.splitlines()
    cfg["exclude"] = [str(x).strip() for x in excl if str(x).strip()]
    if not isinstance(cfg.get("ignored"), dict):
        cfg["ignored"] = {}
    if not isinstance(cfg.get("tags"), dict):
        cfg["tags"] = {}
    if not isinstance(cfg.get("notes"), dict):
        cfg["notes"] = {}
    return cfg


def save_assets_config(cfg):
    write_json_file(ASSETS_FILE, cfg)


def _asset_excluded(path, cfg):
    p = normalize_path(path)
    if not p:
        return False
    for pat in cfg.get("exclude") or []:
        if fnmatch.fnmatch(p, pat) or fnmatch.fnmatch(os.path.basename(p), pat):
            return True
    return False


def _fmt_asset_time(ts):
    if not ts:
        return ""
    try:
        return time.strftime("%Y-%m-%d %H:%M", time.localtime(ts))
    except Exception:
        return ""


# ---- 来源证据链与脱敏（FR-13）----

CONFIDENCE_LABELS = {"high": "高", "medium": "中", "low": "低", "unknown": "未知"}
CONFIDENCE_REASONS = {
    "high": "来自 aihub 自身记录或明确的 AI 工具数据源，安装来源明确",
    "medium": "来自包管理器或版本管理工具的安装记录，安装途径明确",
    "low": "由目录扫描或端口探测发现，只能定位路径，无法确认安装者",
    "unknown": "缺少可用的来源线索，不做推断",
}
_CONFIDENCE_SOURCES = {
    "high": {"aihub 项目", "aihub 工具", "aihub", "Ollama", "WorkBuddy", "CodeBuddy",
             "WorkBuddy 内置"},
    "medium": {"Homebrew", "Homebrew Cask", "npm 全局", "npm npx", "npm", "pipx", "pyenv",
               "uv", "rustup", "SDKMAN", "版本管理工具", "本机运行时", "Maven", "Gradle",
               "corepack", "Hugging Face", "ModelScope", "LM Studio"},
    "low": {"目录扫描", "launchd", "Docker", "OrbStack", "Colima", "Ollama 模型"},
}
SENSITIVE_ASSIGNMENT_RE = re.compile(
    r"(?i)\b(token|secret|password|passwd|api[_-]?key|apikey|authorization|credential|"
    r"access[_-]?key|private[_-]?key)(\s*[:=]\s*)([\"']?)([^\s,;\"'}]+)")
TOKEN_RE = re.compile(
    r"\b(?:sk-[A-Za-z0-9_-]{8,}|gh[pousr]_[A-Za-z0-9]{16,}|github_pat_[A-Za-z0-9_]{20,})\b")
HOME_PATH_RE = re.compile(r"/(?:Users|home)/[^/\s]+/")


def redact_text(value, limit=500):
    """展示与导出前脱敏：密钥赋值、常见 token 格式、私有路径的用户名片段。"""
    s = str(value or "")
    if not s:
        return ""
    s = SENSITIVE_ASSIGNMENT_RE.sub(lambda m: m.group(1) + m.group(2) + m.group(3) + "***", s)
    s = TOKEN_RE.sub("***", s)
    s = HOME_PATH_RE.sub("~/", s)
    return s[:limit]


def source_confidence(source="", evidence="", path=""):
    src = str(source or "")
    for level in ("high", "medium", "low"):
        if src in _CONFIDENCE_SOURCES[level]:
            return level
    if src or evidence or path:
        return "low"
    return "unknown"


def build_evidence_items(source="", evidence="", path="", rec=None):
    items = []
    if source:
        items.append({"label": "发现来源", "value": redact_text(source, 160)})
    if evidence:
        items.append({"label": "判定依据", "value": redact_text(evidence, 240)})
    if path:
        items.append({"label": "路径线索", "value": redact_text(path, 240)})
    rec = rec or {}
    if rec.get("in_aihub"):
        link = " / ".join([x for x in (rec.get("aihub_page"), rec.get("entity_id")) if x])
        if link:
            items.append({"label": "aihub 关联", "value": redact_text(link, 160)})
    conf = rec.get("confidence") or source_confidence(source, evidence, path)
    items.append({"label": "置信度说明", "value": CONFIDENCE_REASONS.get(
        conf, CONFIDENCE_REASONS["unknown"])})
    return items


def ensure_evidence(rec):
    """给旧索引/旧快照记录补齐证据链字段，避免升级后详情为空。"""
    if not isinstance(rec, dict):
        return rec
    conf = rec.get("confidence")
    if conf not in CONFIDENCE_LABELS:
        conf = source_confidence(rec.get("source"), rec.get("evidence"), rec.get("path"))
        rec["confidence"] = conf
    rec["confidence_label"] = CONFIDENCE_LABELS[conf]
    if not isinstance(rec.get("evidence_items"), list) or not rec.get("evidence_items"):
        rec["evidence_items"] = build_evidence_items(
            rec.get("source"), rec.get("evidence"), rec.get("path"), rec)
    if rec.get("ai_state") not in ("yes", "no", "unknown"):
        rec["ai_state"] = "yes" if rec.get("ai_related") else "no"
    return ensure_reclaim(rec)


# ---- 可回收建议（P1：只给建议，不执行清理）----

RECLAIM_LEVELS = {
    "safe": "可回收", "caution": "谨慎回收", "keep": "不建议回收", "unknown": "待确认",
}
_RECLAIM_SAFE_HINTS = ("_cacache", "_npx", "npx 缓存", ".gradle/caches", "corepack")
_RECLAIM_CAUTION_HINTS = (
    "node_modules", "/.venv", "/venv", "/target", "/build", "/dist", "/.gradle",
    "/.m2/repository",
)
_RECLAIM_KEEP_SOURCES = {
    "WorkBuddy", "WorkBuddy 内置", "CodeBuddy", "Claude", "aihub", "aihub 项目",
    "aihub 工具", "Ollama", "Homebrew", "Homebrew Cask", "npm 全局", "pipx",
    "pyenv", "uv", "rustup", "SDKMAN", "本机运行时", "版本管理工具",
}
_RECLAIM_MODEL_SOURCES = {"Ollama", "Hugging Face", "ModelScope", "LM Studio"}


def _reclaim_rule(rec):
    """按来源、类别、路径推断回收建议；只读，不产生任何清理动作。"""
    name = str(rec.get("name") or "").lower()
    path = str(rec.get("path") or "").lower()
    category = str(rec.get("category") or "other")
    source = str(rec.get("source") or "")
    status = str(rec.get("status") or "")
    text = name + " " + path
    if status == "running":
        return "keep", "正在运行，回收可能影响当前服务（P2 也会禁止清理）", "high"
    if rec.get("in_aihub") and category != "dependency":
        return "keep", "aihub 已登记，建议到对应页面管理，不要直接删除目录", "high"
    if source in ("WorkBuddy 内置", "WorkBuddy", "CodeBuddy", "Claude", "aihub", "aihub 项目"):
        return "keep", "AI 工具运行时或数据目录，删除可能导致工具无法启动", "high"
    if any(h in text for h in _RECLAIM_SAFE_HINTS):
        return "safe", "包管理器缓存，删除后会在下次使用时自动重建", "low"
    if category == "model" or source in _RECLAIM_MODEL_SOURCES:
        return "caution", "模型文件重新下载成本高，确认不再使用后再回收", "medium"
    if any(h in text for h in _RECLAIM_CAUTION_HINTS):
        if "/.m2/repository" in text:
            return "caution", "Maven 本地仓库可能含私有构件，删除后不一定能重新下载", "medium"
        return "caution", "项目依赖产物，删除后需重新安装或重新构建", "medium"
    if category == "dependency":
        return "caution", "依赖目录，确认项目不再需要后再回收", "medium"
    if source in _RECLAIM_KEEP_SOURCES:
        return "keep", "通过包管理器或版本工具安装，建议用对应工具卸载", "high"
    if category == "container":
        return "keep", "容器运行时数据，请在容器工具内清理镜像与卷", "high"
    if category == "service":
        return "caution", "已停止的后台服务，回收前确认不再需要自启", "medium"
    if status == "missing":
        return "unknown", "配置引用已失效，但目录本身不存在，请先核实残留配置", "low"
    if category == "project":
        return "keep", "项目源码目录，需人工确认，不建议自动回收", "high"
    return "unknown", "用途不明，仅扫描到路径，建议先人工确认", "low"


def ensure_reclaim(rec):
    """给新旧记录补齐回收建议字段；可回收大小按建议等级计算。"""
    if not isinstance(rec, dict):
        return rec
    level = rec.get("reclaim_level")
    if level not in RECLAIM_LEVELS:
        level, reason, risk = _reclaim_rule(rec)
        rec["reclaim_level"] = level
        rec["reclaim_reason"] = reason
        rec["reclaim_risk"] = risk
    elif not rec.get("reclaim_reason") or not rec.get("reclaim_risk"):
        _, reason, risk = _reclaim_rule(rec)
        rec["reclaim_reason"] = rec.get("reclaim_reason") or reason
        rec["reclaim_risk"] = rec.get("reclaim_risk") or risk
    rec["reclaim_label"] = RECLAIM_LEVELS[level]
    rec["reclaim"] = {
        "level": level, "label": RECLAIM_LEVELS[level],
        "reason": str(rec.get("reclaim_reason") or ""),
        "risk": str(rec.get("reclaim_risk") or "low"),
    }
    eligible = (level in ("safe", "caution") and rec.get("scan_state") == "complete"
                and not rec.get("nested_assets") and not rec.get("parents")
                and rec.get("status") != "running")
    rec["reclaimable_size"] = rec.get("exclusive_allocated", 0) if eligible else 0
    return rec


def _ai_flag(text):
    low = str(text or "").lower()
    for kw in AI_KEYWORDS:
        if kw in low:
            return True, kw
    return False, ""


def _apply_user_meta(rec, cfg):
    rid = rec.get("id") or ""
    ignored = cfg.get("ignored") or {}
    rec["ignored"] = bool(ignored.get(rid))
    tags = cfg.get("tags") or {}
    value = tags.get(rid) or []
    rec["tags"] = list(value) if isinstance(value, list) else [str(value)]
    notes = cfg.get("notes") or {}
    rec["note"] = str(notes.get(rid) or "")
    return rec


def _asset_record(path, name, category, source, cfg, evidence="", ai=None,
                  virtual=False, **extra):
    path = normalize_path(path)
    if not path and not virtual:
        return None
    if path and _asset_excluded(path, cfg):
        return None
    real = os.path.realpath(path) if path else ""
    rid = real or ("v-" + category + ":" + str(name or "unknown"))
    if ai is None:
        hit_name, kw_name = _ai_flag(str(name or ""))
        hit_other, kw = _ai_flag(" ".join([path, source, evidence]))
        kw = kw or kw_name
        ai = bool(hit_name or hit_other)
        ai_state = "yes" if hit_name else ("unknown" if hit_other else "no")
    else:
        kw = evidence or source
        ai_state = "yes" if ai else "no"
    rec = {
        "id": rid,
        "name": name or (os.path.basename(real.rstrip(os.sep)) if real else rid),
        "category": category,
        "path": path,
        "real_path": real,
        "identity": safety.identity(real) if real else None,
        "shared_size": 0,
        "shared_with": 0,
        "parents": [],
        "source": source,
        "ai_related": bool(ai),
        "ai_state": ai_state,
        "confidence": source_confidence(source, evidence, path),
        "confidence_label": "",
        "evidence_items": [],
        "evidence": evidence or kw,
        "in_aihub": False,
        "aihub_page": "",
        "entity_id": "",
        "status": "unknown",
        "parent": "",
        "risk": "low",
    }
    rec.update(extra)
    ensure_evidence(rec)
    return _apply_user_meta(rec, cfg)


def _cmd_text(args, timeout=8):
    try:
        code, out, err = run_cmd(args, timeout=timeout)
        return out if code == 0 else ""
    except Exception:
        return ""


def _iter_dirs(base):
    result = []
    try:
        with os.scandir(base) as entries:
            for ent in entries:
                try:
                    if ent.is_dir(follow_symlinks=False):
                        result.append(ent.path)
                except OSError:
                    continue
    except OSError:
        pass
    return result


def collect_assets(cfg=None):
    """只读收集本机资产；任何单项失败都不影响其他项。"""
    cfg = cfg or load_assets_config()
    assets = []
    seen = set()

    def add(rec):
        if rec and rec.get("id") and rec["id"] not in seen:
            seen.add(rec["id"])
            assets.append(rec)

    # 1. aihub 已注册项目
    registered = {}
    for p in load_projects():
        path = normalize_path(p.get("path"))
        if not path:
            continue
        real = os.path.realpath(path)
        registered[real] = p
        add(_asset_record(path, p.get("name") or os.path.basename(path), "project",
                          "aihub 项目", cfg, evidence="projects.json",
                          status="missing" if not os.path.isdir(path) else "unknown",
                          in_aihub=True, aihub_page="projects", entity_id=p.get("id", "")))

    # 2. 配置根目录下发现的项目（复用项目扫描，不重复实现识别）
    try:
        found = scan_projects(cfg["roots"], depth=2, limit=120)
    except Exception:
        found = []
    project_paths = []
    for it in found:
        path = normalize_path(it.get("path"))
        if not path or os.path.realpath(path) in registered:
            continue
        project_paths.append(path)
        add(_asset_record(path, it.get("name") or os.path.basename(path), "project",
                          "目录扫描", cfg, evidence="发现于配置根目录", status="unknown"))
    for p in load_projects():
        path = normalize_path(p.get("path"))
        if path and path not in project_paths:
            project_paths.append(path)

    # 3. 项目内依赖产物（同一目录被多项目引用时只收录一次，并标记共享）
    dep_parents = {}
    for project_path in project_paths:
        for sub in ("node_modules", ".venv", "venv", "target", "build", "dist", ".gradle"):
            dep = os.path.join(project_path, sub)
            if not os.path.isdir(dep):
                continue
            dep_real = os.path.realpath(dep)
            parent_real = os.path.realpath(project_path)
            dep_parents.setdefault(dep_real, [])
            if parent_real not in dep_parents[dep_real]:
                dep_parents[dep_real].append(parent_real)
            add(_asset_record(dep, os.path.basename(project_path) + " / " + sub,
                              "dependency", "项目依赖", cfg, evidence="项目内依赖目录",
                              parent=parent_real, risk="medium"))

    # 4. aihub 已识别工具
    try:
        tools = ai_tools_payload().get("tools") or []
    except Exception:
        tools = []
    for t in tools:
        if not t.get("available"):
            continue
        tid = str(t.get("id") or "")
        detail = str(t.get("detail") or "")
        exe = detail if os.path.exists(detail) else (shutil.which(tid) or "")
        source = "aihub 工具"
        if tid == "ollama":
            source = "Ollama"
        add(_asset_record(exe, t.get("label") or tid, "cli", source, cfg,
                          evidence="工具页探测", ai=True,
                          status="running" if t.get("kind") == "http" else "available",
                          in_aihub=True, aihub_page="tools", entity_id=tid,
                          virtual=not bool(exe)))

    # 5. 运行时与版本管理
    try:
        env = env_tools_payload()
    except Exception:
        env = {"managers": [], "runtimes": []}
    for m in env.get("managers") or []:
        if not m.get("available"):
            continue
        detail = str(m.get("detail") or "")
        exe = detail if os.path.exists(detail) else ""
        add(_asset_record(exe, m.get("label") or m.get("id") or "", "cli",
                          "版本管理工具", cfg, evidence="工具页探测",
                          in_aihub=True, aihub_page="tools", entity_id=m.get("id", ""),
                          virtual=not bool(exe)))
    runtimes = {"node": "node", "java": "java", "go": "go", "rustc": "rustc",
                "python3": "python3"}
    for r in env.get("runtimes") or []:
        version = str(r.get("version") or "").strip()
        if not version:
            continue
        exe = shutil.which(runtimes.get(r.get("id"), ""), path=ENV.get("PATH")) or ""
        add(_asset_record(exe, "%s %s" % (r.get("label") or r.get("id"), version),
                          "runtime", "本机运行时", cfg, evidence="本机版本探测",
                          in_aihub=True, aihub_page="tools", entity_id=r.get("id", ""),
                          virtual=not bool(exe)))

    # 6. Homebrew 安装记录
    brew_prefix = _cmd_text(["brew", "--prefix"], 8)
    if brew_prefix and os.path.isdir(brew_prefix):
        for flag, sub, category, src in (
                ("--formula", "Cellar", "cli", "Homebrew"),
                ("--cask", "Caskroom", "other", "Homebrew Cask")):
            names = _cmd_text(["brew", "list", flag, "-1"], 20)
            for line in (names or "").splitlines():
                name = line.strip()
                if not name:
                    continue
                add(_asset_record(os.path.join(brew_prefix, sub, name), name,
                                  category, src, cfg, evidence="brew list " + flag))

    # 7. 版本管理器里的多版本
    version_sources = (
        (os.path.join(HOME, ".pyenv", "versions"), "Python", "runtime", "pyenv"),
        (os.path.join(HOME, ".local", "share", "uv", "python"), "Python", "runtime", "uv"),
        (os.path.join(HOME, ".workbuddy", "binaries", "python", "versions"),
         "Python", "runtime", "WorkBuddy 内置"),
        (os.path.join(HOME, ".rustup", "toolchains"), "Rust", "runtime", "rustup"),
        (os.path.join(HOME, ".sdkman", "candidates", "java"), "JDK", "runtime", "SDKMAN"),
    )
    for base, label, category, source in version_sources:
        for item in _iter_dirs(base):
            add(_asset_record(item, "%s %s" % (label, os.path.basename(item)),
                              category, source, cfg, evidence=base,
                              risk="high" if source == "WorkBuddy 内置" else "low",
                              ai=source == "WorkBuddy 内置"))

    # 8. npm / pipx / npx 安装记录
    npm_root = _cmd_text(["npm", "root", "-g"], 12)
    if npm_root and os.path.isdir(npm_root):
        for item in _iter_dirs(npm_root):
            if os.path.basename(item).startswith("@"):
                for pkg in _iter_dirs(item):
                    add(_asset_record(pkg, os.path.basename(pkg), "cli", "npm 全局", cfg,
                                      evidence="npm root -g"))
            else:
                add(_asset_record(item, os.path.basename(item), "cli", "npm 全局", cfg,
                                  evidence="npm root -g"))
    npx_root = os.path.join(HOME, ".npm", "_npx")
    for item in _iter_dirs(npx_root):
        add(_asset_record(item, "npx 缓存 " + os.path.basename(item), "dependency",
                          "npm npx", cfg, evidence="~/.npm/_npx"))
    pipx_root = os.path.join(HOME, ".local", "share", "pipx", "venvs")
    for item in _iter_dirs(pipx_root):
        add(_asset_record(item, os.path.basename(item), "cli", "pipx", cfg,
                          evidence="pipx venv"))

    # 9. 已知缓存 / 模型 / 工具数据目录
    known_dirs = (
        (os.path.join(HOME, ".m2", "repository"), "Maven 仓库", "dependency", "Maven", False, "low"),
        (os.path.join(HOME, ".npm", "_cacache"), "npm 缓存", "dependency", "npm", False, "low"),
        (os.path.join(HOME, ".gradle", "caches"), "Gradle 缓存", "dependency", "Gradle", False, "low"),
        (os.path.join(HOME, ".cache", "node", "corepack"), "corepack 缓存", "dependency", "corepack", False, "low"),
        (os.path.join(HOME, ".ollama", "models"), "Ollama 模型", "model", "Ollama", True, "medium"),
        (os.path.join(HOME, ".cache", "huggingface"), "Hugging Face 缓存", "model", "Hugging Face", True, "medium"),
        (os.path.join(HOME, ".cache", "modelscope"), "ModelScope 缓存", "model", "ModelScope", True, "medium"),
        (os.path.join(HOME, ".cache", "lm-studio"), "LM Studio 缓存", "model", "LM Studio", True, "medium"),
        (os.path.join(HOME, ".workbuddy"), "WorkBuddy 数据", "other", "WorkBuddy", True, "high"),
        (os.path.join(HOME, ".codebuddy"), "CodeBuddy 数据", "other", "CodeBuddy", True, "high"),
        (os.path.join(HOME, ".claude"), "Claude 数据", "other", "Claude", True, "high"),
        (os.path.join(BASE_DIR, ".cli-backups"), "aihub CLI 备份", "other", "aihub", True, "high"),
        (os.path.join(BASE_DIR, "logs"), "aihub 日志", "other", "aihub", True, "medium"),
        (os.path.join(HOME, ".docker"), "Docker 配置", "container", "Docker", False, "medium"),
        (os.path.join(HOME, "Library", "Containers", "com.docker.docker"),
         "Docker 数据", "container", "Docker", False, "high"),
        (os.path.join(HOME, ".orbstack"), "OrbStack 数据", "container", "OrbStack", False, "high"),
        (os.path.join(HOME, ".colima"), "Colima 数据", "container", "Colima", False, "high"),
    )
    for path, name, category, source, ai, risk in known_dirs:
        if not os.path.isdir(path):
            continue
        add(_asset_record(path, name, category, source, cfg, evidence=path,
                          ai=ai, risk=risk))

    # 10. 登录项与后台服务
    labels = set()
    launch_out = _cmd_text(["launchctl", "list"], 8)
    for line in (launch_out or "").splitlines()[1:]:
        parts = line.split()
        if len(parts) >= 3:
            labels.add(parts[2])
    agents_dir = os.path.join(HOME, "Library", "LaunchAgents")
    agent_files = sorted(os.listdir(agents_dir)) if os.path.isdir(agents_dir) else []
    for fn in agent_files:
        if not fn.endswith(".plist"):
            continue
        label = fn[:-6]
        add(_asset_record(os.path.join(agents_dir, fn), label, "service", "launchd", cfg,
                          evidence="~/Library/LaunchAgents",
                          status="running" if label in labels else "stopped",
                          risk="high" if label in labels else "low"))
    for name, port, source in (("AI Hub 服务", PORT, "aihub"),
                               ("Ollama 服务", 11434, "Ollama"),
                               ("OpenClaw 网关", OPENCLAW_PORT, "OpenClaw")):
        if port_open(port):
            add(_asset_record("", name, "service", source, cfg,
                              evidence="监听端口 %d" % port, status="running",
                              ai=source != "aihub", virtual=True, risk="high"))

    for rec in assets:
        if rec.get("category") != "dependency":
            continue
        parents = dep_parents.get(rec.get("id") or "", [])
        if len(parents) > 1:
            rec["parents"] = parents
            rec["parent"] = parents[0]
            rec["shared_with"] = len(parents)
            rec["evidence"] = (rec.get("evidence") or "") + "；被 %d 个项目引用" % len(parents)

    accounting.measure(assets)
    for rec in assets:
        rec["created"] = _fmt_asset_time(rec["created_ts"])
        rec["modified"] = _fmt_asset_time(rec["modified_ts"])
        ensure_reclaim(rec)
    return assets


def assets_summary(items):
    visible = [ensure_reclaim(dict(i)) for i in (items or [])
               if isinstance(i, dict) and not i.get("ignored")]
    total = sum(int(i.get("size") or 0) for i in visible)
    file_count = sum(int(i.get("file_count") or 0) for i in visible)
    shared_size = sum(int(i.get("shared_size") or 0) for i in visible)
    by_category = {}
    by_source = {}
    for it in visible:
        cat = it.get("category") or "other"
        src = it.get("source") or "未知"
        by_category[cat] = by_category.get(cat, 0) + int(it.get("size") or 0)
        by_source[src] = by_source.get(src, 0) + int(it.get("size") or 0)
    top = sorted(visible, key=lambda x: int(x.get("size") or 0), reverse=True)[:10]
    now = time.time()
    recent = sum(1 for i in visible if i.get("created_ts") and
                 now - float(i["created_ts"]) <= 7 * 86400)
    reclaim_size = sum(int(i.get("reclaimable_size") or 0) for i in visible)
    reclaim_safe_size = sum(int(i.get("reclaimable_size") or 0) for i in visible
                            if i.get("reclaim_level") == "safe")
    return {
        "count": len(visible),
        "total_size": total,
        "allocated_size": sum(i.get("allocated_size", 0) for i in visible),
        "incomplete": sum(bool(i.get("truncated")) for i in visible),
        "legacy": any("scan_state" not in i for i in visible),
        "file_count": file_count,
        "shared_size": shared_size,
        "by_category": by_category,
        "by_source": by_source,
        "top": [{"id": i.get("id"), "name": i.get("name"), "category": i.get("category"),
                 "size": i.get("size"),
                 "path": i.get("path")} for i in top],
        "recent_count": recent,
        "ai_count": sum(1 for i in visible if i.get("ai_related")),
        "in_aihub_count": sum(1 for i in visible if i.get("in_aihub")),
        "reclaim_count": sum(1 for i in visible if int(i.get("reclaimable_size") or 0) > 0),
        "reclaim_size": reclaim_size,
        "reclaim_safe_size": reclaim_safe_size,
        "reclaim_caution_size": reclaim_size - reclaim_safe_size,
    }


def _load_assets_index():
    idx = load_json_file(ASSETS_INDEX_FILE, {})
    if not isinstance(idx, dict):
        idx = {}
    if not isinstance(idx.get("items"), list):
        idx["items"] = []
    return idx


def assets_payload():
    idx = _load_assets_index()
    cfg = load_assets_config()
    items = [ensure_evidence(_apply_user_meta(dict(i), cfg))
             for i in idx["items"] if isinstance(i, dict)]
    return {"ok": True, "items": items, "summary": assets_summary(items),
            "updated": idx.get("updated") or 0,
            "config": {"roots": cfg["roots"], "exclude": cfg["exclude"]}}


_ASSETS_JOB = {"lock": threading.Lock(), "job": None}


def assets_job_status(job_id=""):
    with _ASSETS_JOB["lock"]:
        job = _ASSETS_JOB["job"]
        if not job:
            return {"ok": True, "status": "idle", "step": "尚未扫描", "message": "", "log": []}
        return {"ok": True, "id": job["id"], "status": job["status"],
                "step": job["step"], "message": job["message"],
                "result": job.get("result") or {}, "log": job["log"][-80:]}


def _run_assets_scan(job, cfg):
    def step(text):
        job["step"] = text
        job["log"].append(text)
        if len(job["log"]) > 200:
            del job["log"][:100]

    try:
        step("正在读取 aihub 数据")
        items = collect_assets(cfg)
        step("正在写入索引")
        write_json_file(ASSETS_INDEX_FILE, {
            "updated": time.time(),
            "items": items,
            "summary": assets_summary(items),
        })
        job["status"] = "done"
        job["step"] = "扫描完成"
        job["message"] = "共收录 %d 项资产" % len(items)
        job["result"] = {"count": len(items)}
    except Exception as exc:
        job["status"] = "error"
        job["step"] = "扫描失败"
        job["message"] = str(exc)[:300]


def handle_assets_scan(payload):
    cfg = load_assets_config()
    roots = payload.get("roots")
    if roots:
        if isinstance(roots, str):
            roots = roots.splitlines()
        cfg["roots"] = [r for r in (normalize_path(x) for x in roots if str(x).strip()) if r]
    with _ASSETS_JOB["lock"]:
        job = _ASSETS_JOB["job"]
        if job and job.get("status") == "running":
            return {"ok": True, "id": job["id"], "message": "扫描已在进行中"}
        job = {"id": "a-" + uuid.uuid4().hex[:8], "status": "running",
               "step": "准备中", "message": "", "log": [], "result": {},
               "started": time.time()}
        _ASSETS_JOB["job"] = job
    threading.Thread(target=_run_assets_scan, args=(job, cfg), daemon=True).start()
    return {"ok": True, "id": job["id"], "message": "已开始扫描"}


def handle_assets_config(payload):
    cfg = load_assets_config()
    if "roots" in payload:
        roots = payload.get("roots")
        if isinstance(roots, str):
            roots = roots.splitlines()
        cfg["roots"] = [r for r in (normalize_path(x) for x in (roots or []) if str(x).strip()) if r] \
            or list(DEFAULT_SCAN_ROOTS)
    if "exclude" in payload:
        excl = payload.get("exclude")
        if isinstance(excl, str):
            excl = excl.splitlines()
        cfg["exclude"] = [str(x).strip() for x in (excl or []) if str(x).strip()]
    save_assets_config(cfg)
    return {"ok": True, "config": {"roots": cfg["roots"], "exclude": cfg["exclude"]}}


def _assets_update_index(asset_id, field, value):
    idx = _load_assets_index()
    changed = False
    for it in idx["items"]:
        if it.get("id") == asset_id:
            it[field] = value
            changed = True
    if changed:
        write_json_file(ASSETS_INDEX_FILE, idx)
    return changed


def handle_assets_ignore(payload):
    asset_id = str(payload.get("id") or "")
    if not asset_id:
        return {"ok": False, "message": "缺少资产 ID"}
    ignored = bool(payload.get("ignored", True))
    cfg = load_assets_config()
    cfg["ignored"][asset_id] = ignored
    save_assets_config(cfg)
    _assets_update_index(asset_id, "ignored", ignored)
    return {"ok": True, "ignored": ignored}


def handle_assets_tag(payload):
    asset_id = str(payload.get("id") or "")
    if not asset_id:
        return {"ok": False, "message": "缺少资产 ID"}
    tags = payload.get("tags") or []
    if isinstance(tags, str):
        tags = [x for x in re.split(r"[,，\s]+", tags) if x.strip()]
    tags = [str(x).strip() for x in tags if str(x).strip()][:20]
    cfg = load_assets_config()
    if tags:
        cfg["tags"][asset_id] = tags
    else:
        cfg["tags"].pop(asset_id, None)
    save_assets_config(cfg)
    _assets_update_index(asset_id, "tags", tags)
    return {"ok": True, "tags": tags}


def handle_assets_note(payload):
    asset_id = str(payload.get("id") or "")
    if not asset_id:
        return {"ok": False, "message": "缺少资产 ID"}
    note = str(payload.get("note") or "")[:500]
    cfg = load_assets_config()
    if note:
        cfg["notes"][asset_id] = note
    else:
        cfg["notes"].pop(asset_id, None)
    save_assets_config(cfg)
    _assets_update_index(asset_id, "note", note)
    return {"ok": True, "note": note}
