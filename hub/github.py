from . import safety
from concurrent.futures import ThreadPoolExecutor
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import Request
from urllib.request import urlopen
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import uuid
from .core import ENV, HOME, LOGS_DIR, shell_args
from .environment import _ver_tuple, local_versions, read_text, version_satisfies
from .projects import (
    _RUNTIME_CHECK,
    clean_port,
    exec_capture,
    invalidate_ports_cache,
    normalize_path,
    project_by_id,
    project_process_env,
)
from .storage import load_projects, save_projects


# ---------------- GitHub 导入 ----------------

GITHUB_API = "https://api.github.com"
GITHUB_RAW = "https://raw.githubusercontent.com"
GITHUB_CDN = "https://cdn.jsdelivr.net/gh"
GITHUB_UA = "AIHub/1.0"
GITHUB_FILE_LIMIT = 200 * 1024
GITHUB_FILES = ("README.md", "README_zh.md", "README.rst", "readme.md",
                "pyproject.toml", "setup.py", "requirements.txt", "package.json",
                "Pipfile", "Pipfile.lock", "poetry.lock",
                "Dockerfile", "Makefile", "install.sh", "runtime.txt",
                ".python-version", ".tool-versions", ".nvmrc", ".node-version")
_GH_TOKEN = {"loaded": False, "value": ""}
_GH_JOBS = {}
_GH_JOBS_LOCK = threading.Lock()
_PY_CANDS = {"at": 0.0, "items": []}


def parse_github_url(raw):
    """支持完整 URL、git@ 形式、tree 分支路径和 owner/repo 简写。"""
    text = str(raw or "").strip()
    if not text:
        return None
    text = re.sub(r"[?#].*$", "", text).rstrip("/")
    text = re.sub(r"^git@github\.com:", "", text)
    text = re.sub(r"^(?:https?://)?(?:www\.)?github\.com/", "", text)
    text = re.sub(r"\.git$", "", text)
    parts = [p for p in text.split("/") if p]
    if len(parts) < 2:
        return None
    owner, repo = parts[0], parts[1]
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", owner) or not re.fullmatch(r"[A-Za-z0-9_.-]+", repo):
        return None
    ref = parts[3] if len(parts) >= 4 and parts[2] == "tree" else ""
    return {"owner": owner, "repo": repo, "ref": ref,
            "slug": "%s/%s" % (owner, repo),
            "url": "https://github.com/%s/%s" % (owner, repo)}


def default_github_dir(parsed):
    return os.path.join(HOME, "Projects", "%s__%s" % (parsed["owner"], parsed["repo"]))


def github_token():
    """优先环境变量，其次 gh 的登录态；只在本进程内使用，不落盘。"""
    if _GH_TOKEN["loaded"]:
        return _GH_TOKEN["value"]
    token = (os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or "").strip()
    if not token and shutil.which("gh", path=ENV.get("PATH")):
        token = exec_capture(["gh", "auth", "token"], timeout=6).strip()
    _GH_TOKEN.update({"loaded": True, "value": token})
    return token


def github_api(path, timeout=15):
    headers = {"User-Agent": GITHUB_UA, "Accept": "application/vnd.github+json"}
    token = github_token()
    if token:
        headers["Authorization"] = "Bearer " + token
    try:
        with urlopen(Request(GITHUB_API + path, headers=headers), timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8", "replace"))
    except HTTPError as exc:
        if exc.code == 404:
            raise RuntimeError("仓库不存在或没有访问权限（私有仓库请先 gh auth login）")
        if exc.code in (403, 429):
            raise RuntimeError("GitHub API 已限流，配置 GITHUB_TOKEN 或稍后再试")
        raise RuntimeError("GitHub 返回 %s" % exc.code)
    except Exception as exc:
        raise RuntimeError("无法访问 GitHub：%s" % str(exc)[:120])


def _http_text(url, timeout, token="", budget=10, partial_ok=False):
    """带总时长预算的读取：慢速链路上避免单个文件卡住整次分析。"""
    headers = {"User-Agent": GITHUB_UA}
    if token:
        headers["Authorization"] = "Bearer " + token
    start = time.time()
    buf = []
    size = 0
    with urlopen(Request(url, headers=headers), timeout=timeout) as resp:
        while True:
            chunk = resp.read(16384)
            if not chunk:
                break
            buf.append(chunk)
            size += len(chunk)
            if size > GITHUB_FILE_LIMIT:
                return ""
            if time.time() - start > budget:
                if not partial_ok:
                    return ""
                break
    text = b"".join(buf).decode("utf-8", "ignore")
    if text.count("```") % 2:
        text += "\n```\n"
    return text


def github_raw(owner, repo, ref, name, timeout=8, cdn=True):
    """优先 jsDelivr（快且稳），私有仓库或 CDN 不可用时回源 raw。"""
    sources = []
    if cdn:
        sources.append(("%s/%s/%s@%s/%s" % (GITHUB_CDN, owner, repo, quote(ref), name), ""))
    sources.append(("%s/%s/%s/%s/%s" % (GITHUB_RAW, owner, repo, quote(ref), name),
                    github_token()))
    partial_ok = name.lower().startswith("readme")
    for url, token in sources:
        for attempt in range(2):
            try:
                return _http_text(url, timeout, token, partial_ok=partial_ok)
            except HTTPError as exc:
                if exc.code == 404:
                    return ""
                if exc.code in (403, 429, 451):
                    break
            except Exception:
                pass
            time.sleep(0.15)
    return ""


def github_collect(parsed):
    """只读仓库：拿元信息与关键文件，不落盘。"""
    owner, repo = parsed["owner"], parsed["repo"]
    meta, warnings = {}, []
    try:
        meta = github_api("/repos/%s/%s" % (owner, repo))
    except RuntimeError as exc:
        warnings.append(str(exc))
    ref = parsed.get("ref") or meta.get("default_branch") or "main"

    files = {}
    use_cdn = not bool(meta.get("private"))

    def grab(name):
        text = github_raw(owner, repo, ref, name, cdn=use_cdn)
        if text:
            files[name] = text

    with ThreadPoolExecutor(max_workers=5) as pool:
        list(pool.map(grab, GITHUB_FILES))

    if not any(k.lower().startswith("readme") for k in files) and not parsed.get("ref"):
        for alt in ("master", "main"):
            if alt == ref:
                continue
            text = github_raw(owner, repo, alt, "README.md", cdn=use_cdn)
            if text:
                files["README.md"] = text
                break
    if not files and not meta:
        raise RuntimeError(warnings[0] if warnings else "仓库里没有可读取的文件")
    return meta, files, ref, warnings


_GH_CACHE = {}


def github_collect_cached(parsed):
    """分析结果缓存 5 分钟：导入时不必再把同样的文件重拉一遍。"""
    key = (parsed["owner"], parsed["repo"], parsed.get("ref") or "")
    hit = _GH_CACHE.get(key)
    if hit and time.time() - hit[0] < 300:
        return hit[1]
    data = github_collect(parsed)
    _GH_CACHE[key] = (time.time(), data)
    return data


def github_readme(files):
    for name in ("README.md", "README_zh.md", "readme.md", "README.rst"):
        if files.get(name):
            return files[name]
    return ""


def readme_commands(text, limit=20):
    """从 README 的代码块里提取命令行候选。"""
    out = []
    for block in re.findall(r"```[A-Za-z0-9_+.-]*\s*\n(.*?)```", text or "", re.S):
        for line in block.splitlines():
            line = line.strip()
            if line.startswith("$"):
                line = line.lstrip("$").strip()
            line = re.sub(r"\s+#.*$", "", line).strip()
            if not line or line.startswith(("#", "//")) or len(line) > 160:
                continue
            if not re.match(r"^[A-Za-z0-9_./-]+(\s|$)", line):
                continue
            if line not in out:
                out.append(line)
            if len(out) >= limit:
                return out
    return out


def _pyproject_scripts(text):
    scripts = {}
    for header in ("project.scripts", "tool.poetry.scripts"):
        m = re.search(r"(?ms)^\[%s\](.*?)(?=^\[|\Z)" % re.escape(header), text)
        if not m:
            continue
        for line in m.group(1).splitlines():
            line = line.split("#", 1)[0].strip()
            mm = (re.match(r'([\w.-]+)\s*=\s*"([^"]+)"', line)
                  or re.match(r'([\w.-]+)\s*=\s*\{[^}]*callable\s*=\s*"([^"]+)"', line))
            if mm:
                scripts.setdefault(mm.group(1), mm.group(2))
    return scripts


def _pkg_json(text):
    try:
        data = json.loads(text) if (text or "").strip() else {}
    except Exception:
        return {}, {}, ""
    if not isinstance(data, dict):
        return {}, {}, ""
    bins = data.get("bin") or {}
    if isinstance(bins, str):
        bins = {str(data.get("name") or "cli"): bins}
    scripts = data.get("scripts") if isinstance(data.get("scripts"), dict) else {}
    return ({k: v for k, v in bins.items() if isinstance(v, str)},
            {k: v for k, v in scripts.items() if isinstance(v, str)},
            str(data.get("packageManager") or ""))


def python_candidates():
    """本机可用的 Python 解释器，按版本从高到低。"""
    if time.time() - _PY_CANDS["at"] < 120:
        return list(_PY_CANDS["items"])
    seen, items = set(), []
    for name in ("python3.13", "python3.12", "python3.11", "python3.10", "python3", "python"):
        path = shutil.which(name, path=ENV.get("PATH"))
        if not path:
            continue
        real = os.path.realpath(path)
        if real in seen:
            continue
        seen.add(real)
        try:
            out = subprocess.run([path, "--version"], capture_output=True, text=True,
                                 timeout=4, env=ENV).stdout
        except Exception:
            continue
        m = re.search(r"(\d+\.\d+\.\d+)", out)
        if m:
            items.append({"name": name, "path": path, "version": m.group(1)})
    items.sort(key=lambda x: _ver_tuple(x["version"]) or (0,), reverse=True)
    _PY_CANDS.update({"at": time.time(), "items": items})
    return list(items)


def pick_python(spec):
    cands = python_candidates()
    if spec:
        for c in cands:
            if version_satisfies(c["version"], spec):
                return c
    return cands[0] if cands else None


def _next_lower_python(pyver, py):
    """版本不兼容时，找一个比当前版本低的最高可用版本（cands 已按版本降序）。"""
    cur = _ver_tuple(pyver)
    if not cur:
        return None
    for c in python_candidates():  # 降序：3.15, 3.12, 3.11 ...
        cv = _ver_tuple(c["version"])
        if cv and cv < cur:
            return c
    return None


def _primary_name(candidates, *preferred):
    """优先选与包名/仓库名一致的入口，避免像 copaw 这种别名抢在前面。"""
    names = sorted(candidates or [])
    if not names:
        return ""
    norm = lambda s: re.sub(r"[-_.]+", "-", str(s or "").lower())
    for target in preferred:
        for name in names:
            if target and norm(name) == norm(target):
                return name
    return names[0]


def build_github_plan(parsed, meta, files, ref):
    """把 README 与配置文件归纳成“环境准备 / 一次性初始化 / 启动”三段。"""
    pyproject = files.get("pyproject.toml") or ""
    pkg_text = files.get("package.json") or ""
    req_text = files.get("requirements.txt") or ""
    readme = github_readme(files)
    venv_bin = ".venv/bin"

    py_name, py_spec, scripts = "", "", {}
    if pyproject:
        m = re.search(r'(?m)^\s*name\s*=\s*"([^"]+)"', pyproject)
        py_name = m.group(1) if m else ""
        m = re.search(r'requires-python\s*=\s*"([^"]+)"', pyproject)
        py_spec = m.group(1).strip() if m else ""
        scripts = _pyproject_scripts(pyproject)
    if not py_spec:
        py_spec = (files.get(".python-version") or "").strip()
    # 其他常见 Python 版本声明源（按优先级）
    if not py_spec:
        # asdf / rtx 的 .tool-versions，取 python 行
        m = re.search(r"(?m)^\s*python\s+(\d+(?:\.\d+){0,2})", files.get(".tool-versions") or "")
        if m:
            py_spec = m.group(1).strip()
    if not py_spec:
        # Pipfile 的 [requires] python_version
        m = re.search(r"(?mi)^\s*python_version\s*=\s*[\"'](\d+(?:\.\d+){0,2})", files.get("Pipfile") or "")
        if m:
            py_spec = m.group(1).strip()
    if not py_spec:
        # poetry / pdm 在 pyproject 里可能有 [tool.poetry.dependencies] python = ...
        m = re.search(r'(?mi)^\s*python\s*=\s*["\']([^"\']+)["\']', pyproject)
        if m:
            py_spec = m.group(1).strip()
    if not py_spec:
        # runtime.txt（Heroku 风格 python-3.11.2）
        m = re.search(r"(?i)^python-(\d+(?:\.\d+){0,2})", (files.get("runtime.txt") or "").strip())
        if m:
            py_spec = m.group(1).strip()
    setup_py = files.get("setup.py") or ""
    classifiers_cap = ""
    if not py_spec and setup_py:
        m = re.search(r'python_requires\s*=\s*["\']([^"\']+)', setup_py)
        if m:
            py_spec = m.group(1).strip()
    if setup_py:
        caps = re.findall(r"Programming Language :: Python :: (\d+\.\d+)", setup_py)
        if caps:
            def _cv(s):
                return tuple(int(x) for x in s.split("."))
            classifiers_cap = max(caps, key=_cv)
    # setup.py 的 classifiers 是作者实测兼容上限：收紧 spec，避免选中过新的解释器
    if classifiers_cap:
        # classifiers 上限是 major.minor（如 3.11），应理解为 <下一个 minor（<3.12），
        # 才能包含 3.11.x；若写成 <=3.11 会被补零成 <=3.11.0 而错误排除 3.11.12。
        cap_parts = classifiers_cap.split(".")
        upper = ("%s.%d" % (cap_parts[0], int(cap_parts[1]) + 1)) if len(cap_parts) >= 2 else classifiers_cap
        cap_constraint = "<%s" % upper
        if not py_spec:
            py_spec = cap_constraint
        elif cap_constraint not in py_spec:
            py_spec = "%s,%s" % (py_spec, cap_constraint)
    # Dockerfile 的 FROM python:X 作为最后兜底
    if not py_spec:
        m = re.search(r"(?mi)^\s*FROM\s+python:(\d+(?:\.\d+)*)", files.get("Dockerfile") or "")
        if m:
            py_spec = m.group(1).strip()

    bins, node_scripts, pm = _pkg_json(pkg_text)
    is_py = bool(pyproject or req_text or files.get("setup.py") or files.get("Pipfile"))
    is_node = bool(pkg_text)
    entry_name = (_primary_name(scripts, py_name, parsed["repo"]) if scripts
                  else _primary_name(bins, parsed["repo"]))
    entry = ("%s/%s" % (venv_bin, entry_name)) if (entry_name and is_py) else ""

    setup, init, start, warnings, notes = [], [], "", [], []
    if is_py:
        if pyproject:
            setup.append("%s/python -m pip install -e ." % venv_bin)
        else:
            setup.append("%s/python -m pip install -r requirements.txt" % venv_bin)

    pm_name = pm.split("@")[0] if "@" in pm else "npm"
    node_manager = pm_name if pm_name in ("npm", "pnpm", "yarn", "bun") else "npm"
    if is_node and not is_py:
        setup.append("%s install" % node_manager)

    # README 里同一入口的子命令：init 类只跑一次，启动类取第一个
    if entry:
        base = os.path.basename(entry).lower()
        for cmd in readme_commands(readme):
            low = cmd.lower()
            if not low.startswith(base):
                continue
            rest = cmd[len(base):].strip()
            sub = (rest.split() or [""])[0].lower()
            if not sub:
                continue
            renamed = entry + " " + rest
            if sub in ("init", "setup", "config", "configure", "bootstrap"):
                if renamed not in init:
                    init.append(renamed)
            elif sub in ("app", "start", "serve", "web", "ui", "run", "server", "gui", "console"):
                if not start:
                    start = renamed

    if not start and is_node and node_scripts:
        key = next((k for k in ("dev", "start", "serve", "develop") if k in node_scripts), "")
        if key:
            start = ("%s %s" % (node_manager, key) if key == "start"
                     else "%s run %s" % (node_manager, key))
    if not start and entry:
        start = entry

    # Python 项目兜底：从 Dockerfile CMD、Makefile、常见入口推断启动命令
    if not start and is_py:
        dockerfile = files.get("Dockerfile") or ""
        # 兼容 shell 形式 CMD python -m mod 与 JSON 数组形式 CMD ["python","-m","mod"]
        m = re.search(r"(?mi)^\s*(?:CMD|ENTRYPOINT)\s+(.+)$", dockerfile)
        if m:
            cmdline = m.group(1)
            if "[" in cmdline:
                # JSON 数组：提取引号内的 token
                toks = re.findall(r'["\']([^"\']+)["\']', cmdline)
            else:
                toks = cmdline.split()
            if toks:
                pi = next((i for i, t in enumerate(toks) if re.match(r"^python3?$", t.strip())), -1)
                if pi >= 0:
                    after = [t.strip() for t in toks[pi + 1:] if t.strip()]
                    if after:
                        if after[0] in ("-m",):
                            mod = after[1] if len(after) > 1 else ""
                            if mod:
                                start = "%s/python -m %s" % (venv_bin, mod)
                        else:
                            start = "%s/python %s" % (venv_bin, after[0])
        if not start:
            makefile = files.get("Makefile") or ""
            m = re.search(r"(?m)^(?:start|run|up):\s*\n\s+(.+python[^\n]*)", makefile)
            if m:
                start = m.group(1).strip()
        if not start:
            # 通用入口推导：常见入口文件 + 从仓库名推导的包目录 __main__.py
            repo_leaf = re.split(r"[-_]", parsed["repo"].split("/")[-1].lower())[0]
            candidates = ("main.py", "app.py", "bot.py", "run.py", "server.py")
            pkg_main = [
                rel for rel in files
                if rel.endswith("/__main__.py") and repo_leaf and repo_leaf in os.path.basename(os.path.dirname(rel)).lower()
            ]
            for rel in list(candidates) + pkg_main + [r for r in files if r.endswith("/__main__.py")]:
                if rel in files:
                    start = "%s/python %s" % (venv_bin, rel)
                    break
        if start and not start.startswith(venv_bin) and "python" in start.lower():
            # Makefile 里的命令可能用全局 python，改用 venv
            start = re.sub(r"\bpython3?\b", "%s/python" % venv_bin, start, count=1)

    port = None
    m = re.search(r"(?:127\.0\.0\.1|localhost):(\d{2,5})", readme)
    if m:
        port = clean_port(m.group(1))

    if is_py and is_node:
        kind = "mixed"
        notes.append("仓库里同时有 Node 工程，若启动依赖前端资源，请按 README 先构建")
    elif is_node:
        kind = "web"
    elif is_py:
        kind = "web" if port else "cli"
    else:
        kind = "unknown"

    pick = pick_python(py_spec) if is_py else None
    py_ok = None
    if is_py and py_spec and pick:
        py_ok = version_satisfies(pick["version"], py_spec)
        if py_ok is False:
            warnings.append("本机没有满足 %s 的 Python，建议先装对应版本" % py_spec)
    elif is_py and not pick:
        warnings.append("本机未找到 Python 解释器")

    engines = {}
    try:
        data = json.loads(pkg_text) if pkg_text else {}
        if isinstance(data, dict) and isinstance(data.get("engines"), dict):
            engines = data["engines"]
    except Exception:
        engines = {}
    node_spec = str(engines.get("node") or "").strip()
    for name in (".nvmrc", ".node-version"):
        if (files.get(name) or "").strip():
            node_spec = (files[name] or "").strip()
            break
    node_current = local_versions().get("node") or ""
    node_ok = None
    if node_spec and node_current:
        node_ok = version_satisfies(node_current, node_spec)
        if node_ok is False:
            warnings.append("依赖要求 Node %s，本机是 %s" % (node_spec, node_current))

    if not start:
        warnings.append("没有推断出启动命令，导入后需要手动补填")

    return {
        "name": py_name or parsed["repo"],
        "slug": parsed["slug"],
        "url": parsed["url"],
        "ref": ref,
        "kind": kind,
        "type": ("Python + Node" if (is_py and is_node)
                 else "Python" if is_py else "Node" if is_node else ""),
        "setup": setup,
        "init": init,
        "start": start,
        "entry": entry,
        "port": port,
        "python": {"spec": py_spec, "pick": pick, "ok": py_ok},
        "node": {"spec": node_spec, "current": node_current, "ok": node_ok},
        "warnings": warnings,
        "notes": notes,
        "files": sorted(files),
        "readme": readme[:6000],
        "dir": default_github_dir(parsed),
    }


def github_repo_public(meta, parsed):
    license_info = meta.get("license") if isinstance(meta.get("license"), dict) else {}
    return {
        "slug": parsed["slug"],
        "description": str(meta.get("description") or "")[:300],
        "stars": meta.get("stargazers_count") or 0,
        "language": meta.get("language") or "",
        "license": license_info.get("spdx_id") or "",
        "archived": bool(meta.get("archived")),
        "private": bool(meta.get("private")),
        "defaultBranch": meta.get("default_branch") or "",
        "pushedAt": meta.get("pushed_at") or "",
    }


def handle_github_inspect(payload):
    parsed = parse_github_url(payload.get("url"))
    if not parsed:
        return {"ok": False, "message": "无法识别仓库地址，示例：https://github.com/owner/repo"}
    try:
        meta, files, ref, warnings = github_collect_cached(parsed)
    except RuntimeError as exc:
        return {"ok": False, "message": str(exc)}
    except Exception as exc:
        return {"ok": False, "message": "读取仓库失败：%s" % str(exc)[:160]}
    plan = build_github_plan(parsed, meta, files, ref)
    if warnings:
        plan["warnings"] = warnings + plan["warnings"]
    return {"ok": True, "repo": github_repo_public(meta, parsed), "plan": plan,
            "warnings": warnings}


# ---- 后台任务：克隆 + 环境准备 ----

def _job_new(kind, title):
    job = {"id": "j-" + uuid.uuid4().hex[:8], "kind": kind, "title": title,
           "status": "running", "step": "准备中", "message": "",
           "log": [], "result": {}, "started": time.time()}
    with _GH_JOBS_LOCK:
        _GH_JOBS[job["id"]] = job
        for old in sorted(_GH_JOBS.values(), key=lambda x: x["started"])[:-20]:
            _GH_JOBS.pop(old["id"], None)
    return job


def _job_log(job, text):
    job["log"].append(str(text)[:600])
    if len(job["log"]) > 500:
        del job["log"][:200]


def github_job_status(job_id):
    with _GH_JOBS_LOCK:
        if job_id:
            job = _GH_JOBS.get(job_id)
        else:
            running = [j for j in _GH_JOBS.values()
                       if j["status"] == "running" and j["kind"] == "import"]
            job = max(running, key=lambda x: x["started"]) if running else None
        if not job:
            return {"ok": False, "message": "没有进行中的任务"}
        return {"ok": True, "id": job["id"], "kind": job["kind"], "title": job["title"],
                "status": job["status"], "step": job["step"], "message": job["message"],
                "result": job["result"], "log": job["log"][-160:]}


def _run_step(job, args, cwd, env=None, timeout=1800):
    shown = str(args[-1]) if args and args[0] == "/bin/zsh" else " ".join(args)
    _job_log(job, "$ " + shown)
    try:
        proc = subprocess.Popen(args, cwd=cwd, env=env or ENV,
                                stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, errors="replace", start_new_session=True)
    except Exception as exc:
        _job_log(job, "无法执行：%s" % exc)
        return 127

    def pump():
        try:
            for line in proc.stdout:
                line = line.rstrip()
                if line:
                    _job_log(job, line)
        except Exception:
            pass

    threading.Thread(target=pump, daemon=True).start()
    try:
        return proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        _job_log(job, "超时（%d 秒），已终止" % timeout)
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
        except OSError:
            pass
        try:
            proc.wait(timeout=8)
        except Exception:
            pass
        return 124


def _clone_matches(target, url):
    """只认完整克隆：remote 一致且 HEAD 可解析，避免把中断的 clone 当成可复用。"""
    remote = exec_capture(["git", "-C", target, "config", "--get", "remote.origin.url"],
                          timeout=6).strip()
    norm = lambda s: re.sub(r"\.git$", "", str(s or "").rstrip("/")).lower()
    if not remote or norm(remote) != norm(url):
        return False
    head = exec_capture(["git", "-C", target, "rev-parse", "--verify", "HEAD"], timeout=6).strip()
    return bool(head)


def _relax_failed_pin(target, err_text):
    """把 requirements.txt 中已下架的精确版本（from versions: none）改为不锁定版本。

    返回被放宽的包名；若不是"版本不存在"类错误则不做修改。
    只放宽明确报错的那一行，保留其余 pin，降低引入不兼容新版本的风险。
    """
    m = re.search(r"No matching distribution found for\s+([\w.-]+)\s*==\s*([\w.]+)", err_text or "", re.I)
    if not m or not re.search(r"from versions:\s*none", err_text, re.I):
        return ""
    pkg = m.group(1)
    req = os.path.join(target, "requirements.txt")
    if not os.path.exists(req):
        return ""
    try:
        lines = read_text(req).splitlines(True)
        out, changed = [], False
        for line in lines:
            if re.match(r"^\s*%s\s*==" % re.escape(pkg), line, re.I):
                newline = re.sub(r"(==)\s*[\w.]+", "", line, count=1)
                if newline != line:
                    changed = True
            else:
                newline = line
            out.append(newline)
        if changed:
            open(req, "w").write("".join(out))
            return pkg
    except Exception:
        pass
    return ""


def _run_github_import(job, parsed, target):
    from .verification import _verify_once
    try:
        job["step"] = "读取仓库信息"
        meta, files, ref, warnings = github_collect_cached(parsed)
        plan = build_github_plan(parsed, meta, files, ref)
        for w in warnings:
            _job_log(job, "提示：" + w)

        os.makedirs(os.path.dirname(target) or HOME, exist_ok=True)
        if os.path.isdir(target) and os.listdir(target):
            if not _clone_matches(target, parsed["url"]):
                raise RuntimeError("目标目录已有内容：%s" % target)
            _job_log(job, "复用已有克隆：" + target)
        else:
            job["step"] = "克隆仓库"
            args = ["git", "clone", "--depth", "1"]
            if parsed.get("ref"):
                args += ["--branch", parsed["ref"]]
            clone_url = parsed["url"] + ".git"
            mirror = (os.environ.get("AIHUB_GIT_MIRROR") or "").strip().rstrip("/")
            if mirror:
                clone_url = mirror + "/" + clone_url
                _job_log(job, "使用镜像：" + mirror)
            args += [clone_url, target]
            code = _run_step(job, args, HOME, timeout=600)
            if code != 0:
                raise RuntimeError(
                    "git clone 失败（退出码 %s）。私有仓库请先 gh auth login；"
                    "网络慢时可设置 AIHUB_GIT_MIRROR（如 https://ghfast.top）后重试" % code)
        sha = exec_capture(["git", "-C", target, "rev-parse", "--short", "HEAD"], timeout=10).strip()
        branch = exec_capture(["git", "-C", target, "rev-parse", "--abbrev-ref", "HEAD"], timeout=10).strip()
        if not branch or branch == "HEAD":
            branch = parsed.get("ref") or ""

        venv_dir = os.path.join(target, ".venv")
        runtime = {"venv": "", "python": "", "pythonVersion": "",
                   "node": shutil.which("node", path=ENV.get("PATH")) or ""}
        pick = (plan.get("python") or {}).get("pick") or {}
        env = None
        retry_state = {"lower_py": False, "relaxed_pin": False}

        def make_venv_and_setup(py, pyver, rebuild=False):
            """建 venv + 跑 setup；失败时按策略自愈重试（降级 Python / 放宽失效 pin）。"""
            nonlocal env, runtime
            job["step"] = "创建虚拟环境"
            if rebuild:
                import shutil as _sh
                _sh.rmtree(venv_dir, ignore_errors=True)
            _job_log(job, "解释器：" + py + ("（%s）" % pyver if pyver else ""))
            code = _run_step(job, [py, "-m", "venv", venv_dir], target, timeout=300)
            if code != 0:
                raise RuntimeError("创建虚拟环境失败（退出码 %s）" % code)
            runtime.update({"venv": venv_dir,
                            "python": os.path.join(venv_dir, "bin", "python"),
                            "pythonVersion": pyver or ""})
            env = project_process_env({"runtime": runtime})
            for cmd in plan.get("setup") or []:
                job["step"] = "安装依赖"
                before = len(job.get("log") or [])
                code = _run_step(job, ["/bin/zsh"] + shell_args() + [cmd], target, env)
                if code == 0:
                    continue
                err_lines = [ln for ln in (job.get("log") or [])[before:]
                             if re.search(r"(?i)error|no matching distribution|could not find", ln)]
                key = err_lines[-1][:300] if err_lines else ""
                # 策略一：包版本已从索引下架（from versions: none）→ 放宽该行 pin 后重试
                relaxed = _relax_failed_pin(target, "\n".join(err_lines))
                if relaxed and not retry_state["relaxed_pin"]:
                    retry_state["relaxed_pin"] = True
                    _job_log(job, "依赖 %s 的指定版本已下架，已改为安装可用版本后重试…" % relaxed)
                    return make_venv_and_setup(py, pyver, rebuild=False)
                # 策略二：版本不兼容 → 降一个 Python 版本重试
                if re.search(r"(?i)no matching distribution|requires a different python|not a supported wheel", key or cmd):
                    lower = _next_lower_python(pyver, py)
                    if lower and not retry_state["lower_py"]:
                        retry_state["lower_py"] = True
                        _job_log(job, "检测到版本不兼容，自动降级到 Python %s 重试…" % lower["version"])
                        return make_venv_and_setup(lower["path"], lower["version"], rebuild=True)
                raise RuntimeError(
                    "依赖安装失败（退出码 %s）：%s%s" %
                    (code, cmd, ("\n关键错误：" + key) if key else ""))
            return True

        if plan.get("setup"):
            py = pick.get("path") or shutil.which("python3", path=ENV.get("PATH"))
            if not py:
                raise RuntimeError("本机没有可用的 Python 解释器")
            make_venv_and_setup(py, pick.get("version") or "")
        else:
            env = project_process_env({"runtime": runtime})

        for cmd in plan.get("init") or []:
            job["step"] = "首次初始化"
            code = _run_step(job, ["/bin/zsh"] + shell_args() + [cmd], target, env, timeout=600)
            if code != 0:
                _job_log(job, "初始化命令未成功，可稍后手动执行：" + cmd)

        entry = plan.get("entry") or ""
        if entry and not os.path.exists(os.path.join(target, entry)):
            _job_log(job, "警告：没有生成入口 %s" % entry)
            plan["warnings"].append("入口 %s 未生成，请检查启动命令" % entry)

        job["step"] = "试运行探测端口"
        port, verified, verify_message = clean_port(plan.get("port")), False, ""
        if plan.get("start"):
            os.makedirs(LOGS_DIR, exist_ok=True)
            log_file = os.path.join(LOGS_DIR, "import-%s.log" % job["id"])
            res = _verify_once(target, plan["start"], 25, log_file, env)
            if res.get("ports"):
                port, verified = res["ports"][0], True
                verify_message = "试运行成功，监听端口 %s" % port
            elif res.get("exited") and res.get("code") == 0:
                verified, verify_message = True, "命令执行完成，未监听端口"
            else:
                verify_message = ("试运行未通过" if not res.get("exited")
                                  else "试运行退出码 %s" % res.get("code"))
            _job_log(job, verify_message)
            for line in (res.get("output") or [])[-12:]:
                _job_log(job, "  " + line)

        project = {
            "id": "p-" + uuid.uuid4().hex[:8],
            "name": plan.get("name") or parsed["repo"],
            "path": target,
            "start": plan.get("start") or "",
            "port": port,
            "admin": "",
            "type": plan.get("type") or "",
            "kind": plan.get("kind") or "",
            "source": parsed["url"],
            "commit": sha,
            "branch": branch,
            "setup": plan.get("setup") or [],
            "init": plan.get("init") or [],
            "runtime": runtime,
        }
        with safety.project_lock:
            projects = load_projects()
            real = os.path.realpath(target)
            projects = [p for p in projects
                        if os.path.realpath(normalize_path(p.get("path") or "")) != real]
            projects.append(project)
            save_projects(projects)
        _RUNTIME_CHECK.pop(project["id"], None)
        invalidate_ports_cache()
        job["result"] = {"projectId": project["id"], "port": port, "verified": verified,
                         "verifyMessage": verify_message,
                         "message": "已导入 %s%s" % (project["name"],
                                                   "（端口 %s）" % port if port else "")}
        job["step"] = "完成"
        job["status"] = "done"
    except Exception as exc:
        job["message"] = str(exc)[:300]
        job["step"] = "失败"
        job["status"] = "error"
        _job_log(job, "失败：" + job["message"])


def _git_run(path, args, timeout=120):
    """执行 git 子命令，返回 (退出码, stdout, stderr)。"""
    try:
        proc = subprocess.run(["git", "-C", path] + args, capture_output=True,
                              text=True, errors="replace", timeout=timeout, env=ENV)
    except subprocess.TimeoutExpired:
        return 124, "", "超时（%d 秒）" % timeout
    except Exception as exc:
        return 127, "", str(exc)[:200]
    return proc.returncode, (proc.stdout or "").strip(), (proc.stderr or "").strip()


def _git_branch(path, fallback=""):
    if fallback:
        return fallback
    code, out, _ = _git_run(path, ["rev-parse", "--abbrev-ref", "HEAD"], timeout=10)
    return out if code == 0 and out and out != "HEAD" else ""


def _imported_project(payload):
    """校验项目存在且来自 GitHub 导入，返回 (项目, 错误响应)。"""
    p = project_by_id(payload.get("id"))
    if not p:
        return None, {"ok": False, "message": "项目不存在"}
    path = normalize_path(p.get("path") or "")
    if not p.get("source") or not os.path.isdir(os.path.join(path, ".git")):
        return None, {"ok": False, "message": "该项目不是从 GitHub 导入的，无法检查更新"}
    return p, None


def github_check_update(payload):
    """用 git ls-remote 比对远端分支尖端，只读 refs，速度快且不受 API 限流影响。"""
    p, err = _imported_project(payload)
    if err:
        return err
    path = normalize_path(p.get("path") or "")
    parsed = parse_github_url(p.get("source"))
    if not parsed:
        return {"ok": False, "message": "无法解析仓库地址"}
    branch = _git_branch(path, p.get("branch")) or parsed.get("ref") or ""
    head = _git_run(path, ["rev-parse", "HEAD"])[1]
    if not head:
        return {"ok": False, "message": "本地仓库没有提交，无法检查更新"}
    if branch:
        args = ["ls-remote", "--heads", "origin", branch]
    else:
        args = ["ls-remote", "origin", "HEAD"]
    code, out, err_text = _git_run(path, args, timeout=25)
    if code != 0 or not out.strip():
        tail = (err_text or "").splitlines()[-1] if err_text else "退出码 %s" % code
        return {"ok": False, "message": "无法读取远端：" + tail[:160]}
    remote = out.split()[0]
    return {"ok": True, "branch": branch or "HEAD", "head": head[:7],
            "remote": remote[:7], "behind": 0 if remote == head else 1, "dirty": -1}


SETUP_TRIGGERS = ("pyproject.toml", "setup.py", "setup.cfg", "requirements.txt",
                  "package.json", "package-lock.json", "pnpm-lock.yaml", "yarn.lock",
                  "uv.lock", "poetry.lock")


def _run_github_update(job, p):
    try:
        path = normalize_path(p.get("path") or "")
        branch = _git_branch(path, p.get("branch"))
        if not branch:
            raise RuntimeError("无法确定当前分支")
        job["step"] = "拉取远端"
        fetch_from = "origin"
        mirror = (os.environ.get("AIHUB_GIT_MIRROR") or "").strip().rstrip("/")
        if mirror and p.get("source"):
            fetch_from = mirror + "/" + str(p["source"]).rstrip("/") + ".git"
            _job_log(job, "使用镜像：" + mirror)
        code, _, err = _git_run(path, ["fetch", "--depth", "1", fetch_from, branch], timeout=600)
        if code != 0:
            lines = (err or "").splitlines() or ["退出码 %s" % code]
            raise RuntimeError("git fetch 失败：" + lines[-1][:200])
        old = _git_run(path, ["rev-parse", "HEAD"])[1]
        remote = _git_run(path, ["rev-parse", "FETCH_HEAD"])[1]
        st_code, st_out, _ = _git_run(path, ["status", "--porcelain", "-uno"], timeout=20)
        if st_code == 0:
            dirty = [l for l in st_out.splitlines() if l.strip()]
            if dirty:
                raise RuntimeError("本地有 %d 个未提交改动，已停止更新（请先提交或还原）" % len(dirty))
        else:
            _job_log(job, "本地改动检查跳过（超时或不可用），直接以远端覆盖")
        if not remote or remote == old:
            job["result"] = {"message": "已是最新（%s）" % old[:7]}
            job["step"] = "完成"
            job["status"] = "done"
            return
        job["step"] = "切换到 " + remote[:7]
        code, _, err = _git_run(path, ["reset", "--hard", "FETCH_HEAD"], timeout=120)
        if code != 0:
            raise RuntimeError("git reset 失败：%s" % (err or "")[:160])
        _job_log(job, "已更新 %s → %s" % (old[:7], remote[:7]))
        changed = _git_run(path, ["diff", "--name-only", old, remote])[1].splitlines()
        need_setup = [c for c in changed if os.path.basename(c) in SETUP_TRIGGERS]
        if need_setup and p.get("setup"):
            job["step"] = "重装依赖"
            _job_log(job, "依赖文件有变化：" + ", ".join(need_setup[:6]))
            for cmd in p["setup"]:
                code = _run_step(job, ["/bin/zsh"] + shell_args() + [cmd], path, timeout=1200)
                if code != 0:
                    raise RuntimeError("依赖重装失败（退出码 %s），可点「修复环境」重试" % code)
        with safety.project_lock:
            projects = load_projects()
            for item in projects:
                if item.get("id") == p.get("id"):
                    item["commit"] = remote[:7]
                    item["branch"] = branch
            save_projects(projects)
        job["result"] = {"message": "已更新到 %s，重启项目后生效" % remote[:7]}
        job["step"] = "完成"
        job["status"] = "done"
    except Exception as exc:
        job["message"] = str(exc)[:300]
        job["step"] = "失败"
        job["status"] = "error"
        _job_log(job, "失败：" + job["message"])


def handle_github_update(payload):
    p, err = _imported_project(payload)
    if err:
        return err
    with _GH_JOBS_LOCK:
        if any(j["status"] == "running" and j["kind"] == "update"
               and j.get("projectId") == p.get("id") for j in _GH_JOBS.values()):
            return {"ok": False, "message": "该项目正在更新，请稍候"}
    job = _job_new("update", "更新 " + str(p.get("name") or p.get("id")))
    job["projectId"] = p.get("id")
    threading.Thread(target=_run_github_update, args=(job, p), daemon=True).start()
    return {"ok": True, "id": job["id"]}


def handle_github_import(payload):
    parsed = parse_github_url(payload.get("url"))
    if not parsed:
        return {"ok": False, "message": "无法识别仓库地址"}
    raw_dir = str(payload.get("dir") or "").strip()
    if raw_dir:
        target = normalize_path(raw_dir)
        if not target or not os.path.isabs(target):
            return {"ok": False, "message": "安装目录需要是绝对路径，例如 ~/Projects/owner__repo"}
    else:
        target = default_github_dir(parsed)
    if target in ("/", HOME):
        return {"ok": False, "message": "安装目录不能是主目录或根目录"}
    if os.path.exists(target) and not os.path.isdir(target):
        return {"ok": False, "message": "目标路径已存在且不是目录"}
    if os.path.isdir(target) and os.listdir(target) and not _clone_matches(target, parsed["url"]):
        return {"ok": False, "message": "目标目录已有内容（可能是不完整的克隆），请先删除该目录再重试"}
    with _GH_JOBS_LOCK:
        if any(j["status"] == "running" and j["kind"] == "import"
               for j in _GH_JOBS.values()):
            return {"ok": False, "message": "已有导入任务在进行，请稍候"}
    job = _job_new("import", "导入 " + parsed["slug"])
    threading.Thread(target=_run_github_import, args=(job, parsed, target),
                     daemon=True).start()
    return {"ok": True, "job": job["id"], "dir": target, "message": "已开始导入"}


def pick_folder(payload):
    """调起 macOS 原生目录选择框（可在其中新建文件夹）。"""
    if sys.platform != "darwin":
        return {"ok": False, "message": "原生目录选择仅支持 macOS，请手动填写路径"}
    prompt = str(payload.get("title") or "选择文件夹")[:60]
    default = normalize_path(payload.get("default") or "")
    if not default or not os.path.isdir(default):
        default = HOME
    script = (
        "on run argv\n"
        "  set thePrompt to item 1 of argv\n"
        "  set theDefault to item 2 of argv\n"
        "  set theFolder to choose folder with prompt thePrompt "
        "default location (POSIX file theDefault)\n"
        "  return POSIX path of theFolder\n"
        "end run"
    )
    try:
        proc = subprocess.run(["osascript", "-e", script, "--", prompt, default],
                              capture_output=True, text=True, timeout=180)
    except subprocess.TimeoutExpired:
        return {"ok": False, "canceled": True}
    except Exception as exc:
        return {"ok": False, "message": "无法打开选择窗口：%s" % str(exc)[:120]}
    if proc.returncode != 0:
        if "User canceled" in (proc.stderr or ""):
            return {"ok": False, "canceled": True}
        return {"ok": False, "message": (proc.stderr or "选择失败").strip()[:160]}
    path = (proc.stdout or "").strip().rstrip("/") or "/"
    if not path.startswith("/"):
        return {"ok": False, "message": "选择窗口没有返回有效路径"}
    empty = True
    try:
        empty = not os.listdir(path)
    except OSError:
        pass
    return {"ok": True, "path": path, "empty": empty}


def prepare_project(p):
    """重装依赖：venv 丢失或 Python 升级后使用。"""
    setup = p.get("setup") or []
    rt = p.get("runtime") if isinstance(p.get("runtime"), dict) else {}
    venv_dir = rt.get("venv") or os.path.join(os.path.expanduser(p.get("path") or ""), ".venv")
    if not setup and not os.path.exists(os.path.join(venv_dir, "bin", "python")):
        return {"ok": False, "message": "该项目没有记录环境准备步骤"}
    job = _job_new("prepare", "准备 " + (p.get("name") or ""))
    threading.Thread(target=_run_prepare, args=(job, p, venv_dir), daemon=True).start()
    return {"ok": True, "job": job["id"], "message": "正在重新准备环境…"}


def _run_prepare(job, p, venv_dir):
    try:
        target = os.path.expanduser(p.get("path") or "")
        if not os.path.isdir(target):
            raise RuntimeError("项目目录不存在：%s" % target)
        rt = p.get("runtime") if isinstance(p.get("runtime"), dict) else {}
        if not os.path.exists(os.path.join(venv_dir, "bin", "python")):
            job["step"] = "重建虚拟环境"
            want = str(rt.get("pythonVersion") or "")
            major = ".".join(want.split(".")[:2])
            pick = None
            if major:
                pick = next((c for c in python_candidates()
                             if c["version"].startswith(major + ".")), None)
            pick = pick or pick_python("") or {}
            py = pick.get("path") or shutil.which("python3", path=ENV.get("PATH"))
            if not py:
                raise RuntimeError("本机没有可用的 Python 解释器")
            code = _run_step(job, [py, "-m", "venv", venv_dir], target, timeout=300)
            if code != 0:
                raise RuntimeError("创建虚拟环境失败（退出码 %s）" % code)
            rt.update({"venv": venv_dir, "python": os.path.join(venv_dir, "bin", "python"),
                       "pythonVersion": pick.get("version") or ""})
        env = project_process_env({"runtime": rt})
        for cmd in p.get("setup") or []:
            job["step"] = "安装依赖"
            code = _run_step(job, ["/bin/zsh"] + shell_args() + [cmd], target, env)
            if code != 0:
                raise RuntimeError("依赖安装失败（退出码 %s）：%s" % (code, cmd))
        for cmd in p.get("init") or []:
            job["step"] = "首次初始化"
            code = _run_step(job, ["/bin/zsh"] + shell_args() + [cmd], target, env, timeout=600)
            if code != 0:
                _job_log(job, "初始化命令未成功：" + cmd)

        with safety.project_lock:
            projects = load_projects()
            for item in projects:
                if item.get("id") == p.get("id"):
                    item["runtime"] = rt
                    break
            save_projects(projects)
        _RUNTIME_CHECK.pop(p.get("id"), None)
        job["result"] = {"message": "环境已就绪"}
        job["step"] = "完成"
        job["status"] = "done"
    except Exception as exc:
        job["message"] = str(exc)[:300]
        job["step"] = "失败"
        job["status"] = "error"
        _job_log(job, "失败：" + job["message"])
