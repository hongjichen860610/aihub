from urllib.request import Request
from urllib.request import urlopen
import json
import os
import re
import shutil
from .core import DEFAULT_MODELS, ENV, OLLAMA
from .environment import (
    SCAN_SKIP,
    detect_admin_paths,
    detect_project,
    env_report,
    local_versions,
    project_env_requirements,
    read_text,
)
from .projects import clean_port, is_under, normalize_admin, normalize_path
from .storage import load_projects


# ---------------- AI 辅助识别 ----------------

AI_TIMEOUT = 90
AI_PROMPT = """你是本地开发项目的启动配置识别助手。根据下面的项目证据，推断在终端直接启动所需的命令和端口。
要求：
1. 只依据证据，不要编造文件；命令必须是能在对应目录直接执行的单行命令。
2. 支持 monorepo / 多服务：如果项目里包含多个可独立启动的服务（例如 api、frontend），services 中分别列出，不要只给一个。
3. 优先给出本地命令（npm/pnpm/yarn/mvn/go/cargo/python 等）。若证据里有版本声明（.nvmrc、java.version、go.mod 的 go 指令、rust-toolchain、requires-python 等），命令应搭配对应的版本切换方式：Node 用 fnm exec --using=<版本> -- <命令>；Java 优先 ./mvnw 或 ./gradlew（其次 jenv/sdkman 切换到声明的 JDK）；有 rust-toolchain 时直接 cargo run 即可；Go 直接 go run 即可。若证据里的「本机可用版本」不满足要求且无版本管理工具，可在 start 里先写准备步骤（用 && 连接），例如先 source 版本管理器初始化脚本再执行命令。
   3a. Python 项目：优先用项目虚拟环境的解释器（`{venv}/bin/python`，证据里 runtime.venv 会给出路径），不要写全局 `python3`；若项目声明了 requires-python / python_requires / .python-version 且本机版本不匹配，优先用 pyenv 切换（如 `pyenv local 3.11` 或 `pyenv exec python ...`）。若证据显示依赖尚未安装，可在 start 里加前置安装步骤用 && 连接。遇到依赖版本下架（No matching distribution），不要猜新命令，交给导入流程处理。
   3b. 只有证据表明必须依赖 Docker 时才用 docker compose；存在本地启动方式时不要用 Docker。
4. 忽略没有端口的工具进程（如 stdio 型 MCP），除非它确实监听端口。
5. 每个服务的 path 使用绝对路径（都在给定项目目录内），start 在该 path 下执行。
6. 若入口脚本依赖环境变量（如 DATA_DIR），而仓库内有对应目录，请把必要变量写进启动命令，例如 `DATA_DIR=../data npm start`。
7. 端口无法确定时 port 返回 null。
8. 若证据表明该服务有管理后台（如路由里出现 /admin、存在 admin 目录等），在 admin 字段给出入口路径（以 / 开头，如 "/admin"）；没有证据则返回空字符串，不要猜测。
9. 若证据里 packageManager 指定了包管理器版本（如 npm@11.6.2），命令改用 corepack 前缀，例如 `corepack npm run dev`，避免 engine-strict 校验失败；有 .nvmrc/.node-version 时同理优先用 fnm 切换。
10. 只输出 JSON，不要 Markdown，不要解释。格式：
{"services":[{"name":"api","path":"/abs/project/api","start":"npm start","port":3000,"admin":"","reason":"20字以内"}],"reason":"总体判断"}

项目证据：
%s
"""


def script_port_hints(directory, files, limit=6):
    """从入口脚本里提取端口线索，返回形如 'server.js: const PORT = 3000'。"""
    priority = []
    pkg = os.path.join(directory, "package.json")
    if os.path.exists(pkg):
        try:
            main = json.loads(read_text(pkg)).get("main")
            if main and os.path.basename(main) in files:
                priority.append(os.path.basename(main))
        except Exception:
            pass
    for name in ("server.js", "index.js", "app.js", "main.js",
                 "app.py", "main.py", "manage.py", "main.go", "main.ts"):
        if name in files:
            priority.append(name)

    candidates = []
    for name in priority + [f for f in files
                            if f.endswith((".js", ".mjs", ".cjs", ".ts", ".py", ".go", ".java"))]:
        if name not in candidates:
            candidates.append(name)

    pattern = re.compile(r"(?i)(port\s*[=:]\s*[\"']?\d{2,5}"
                         r"|listen\(\s*(?:\d{2,5}|PORT)"
                         r"|PORT\s*\|\|\s*\d{2,5})")
    hints = []
    for name in candidates[:limit * 2]:
        f = os.path.join(directory, name)
        try:
            if not os.path.isfile(f) or os.path.getsize(f) > 300000:
                continue
        except OSError:
            continue
        for line in read_text(f, 40000).splitlines():
            line = line.strip()
            if len(line) > 160 or not pattern.search(line):
                continue
            hints.append("%s: %s" % (name, line))
            break
        if len(hints) >= limit:
            break
    return hints[:limit]


def env_names(directory, files, limit=15):
    """提取入口脚本引用的环境变量名（只返回名称，不读取值）。"""
    pattern = re.compile(
        r"process\.env\.([A-Z][A-Z0-9_]*)"
        r"|\bgetenv\(\s*[\"']([A-Z][A-Z0-9_]*)[\"']"
        r"|environ(?:\.get)?\(\s*[\"']([A-Z][A-Z0-9_]*)[\"']"
        r"|environ\[\s*[\"']([A-Z][A-Z0-9_]*)[\"']"
    )
    names = []
    for name in [f for f in files if f.endswith((".js", ".mjs", ".cjs", ".ts", ".py", ".go"))][:15]:
        f = os.path.join(directory, name)
        try:
            if not os.path.isfile(f) or os.path.getsize(f) > 300000:
                continue
        except OSError:
            continue
        for m in pattern.finditer(read_text(f, 40000)):
            value = next((g for g in m.groups() if g), "")
            if value and value not in names:
                names.append(value)
            if len(names) >= limit:
                return names
    return names


def ollama_model():
    try:
        with urlopen(OLLAMA + "/api/tags", timeout=2) as r:
            models = [m.get("name") or "" for m in json.load(r).get("models", [])]
    except Exception:
        return None
    models = [m for m in models if m]
    preferred = DEFAULT_MODELS.get("ollama", "")
    if preferred in models:
        return preferred
    for m in models:
        if m.startswith("qwen"):
            return m
    return models[0] if models else None


def project_evidence(path):
    """收集用于 AI 判断的精简项目证据，避免发送无关内容和敏感变量。"""
    try:
        entries = sorted(os.listdir(path))
    except Exception:
        return ""
    parts = ["项目目录: %s" % path, "根目录条目: " + ", ".join(entries[:80])]

    def has_marker(name):
        d = os.path.join(path, name)
        return any(os.path.exists(os.path.join(d, m)) for m in
                   ("package.json", "pom.xml", "build.gradle", "build.gradle.kts",
                    "manage.py", "go.mod", "Cargo.toml", "composer.json"))

    subdirs = [e for e in entries if not e.startswith(".") and e not in SCAN_SKIP
               and os.path.isdir(os.path.join(path, e))][:40]
    subdirs.sort(key=lambda e: (not has_marker(e), e))
    if subdirs:
        parts.append("一级子目录: " + ", ".join(subdirs[:20]))

    pkg = os.path.join(path, "package.json")
    if os.path.exists(pkg):
        try:
            data = json.loads(read_text(pkg))
            parts.append("package.json name: %s" % data.get("name"))
            parts.append("scripts: " + json.dumps(data.get("scripts") or {}, ensure_ascii=False))
            deps = list((data.get("dependencies") or {}).keys())[:30]
            dev = list((data.get("devDependencies") or {}).keys())[:30]
            if deps:
                parts.append("dependencies: " + ", ".join(deps))
            if dev:
                parts.append("devDependencies: " + ", ".join(dev))
        except Exception:
            pass
        for lock in ("pnpm-lock.yaml", "yarn.lock", "bun.lockb", "bun.lock", "package-lock.json"):
            if os.path.exists(os.path.join(path, lock)):
                parts.append("lockfile: " + lock)
        for rel in (".nvmrc", ".node-version", ".python-version"):
            text = read_text(os.path.join(path, rel)).strip()
            if text:
                parts.append("%s: %s" % (rel, text[:40]))
        env_req = project_env_requirements(path)["requirements"]
        if env_req.get("node") or env_req.get("npm") or env_req.get("packageManager"):
            parts.append("版本约束: " + json.dumps(
                {k: v for k, v in env_req.items() if v}, ensure_ascii=False))
        if "engine-strict" in read_text(os.path.join(path, ".npmrc")).lower():
            parts.append(".npmrc: engine-strict=true")

    for name in ("requirements.txt", "pyproject.toml", "go.mod", "Cargo.toml"):
        f = os.path.join(path, name)
        if os.path.exists(f):
            parts.append("--- %s ---\n%s" % (name, read_text(f, 2000).strip()))

    for name in ("pom.xml", "build.gradle", "build.gradle.kts"):
        f = os.path.join(path, name)
        if os.path.exists(f):
            keys = [ln.strip() for ln in read_text(f, 5000).splitlines()
                    if any(k in ln for k in ("artifactId", "spring-boot", "com.android", "server.port"))][:20]
            parts.append("--- %s 关键行 ---\n%s" % (name, "\n".join(keys)))

    for rel in ("application.properties", "application.yml", "application.yaml",
                "src/main/resources/application.properties",
                "src/main/resources/application.yml",
                "src/main/resources/application.yaml"):
        f = os.path.join(path, rel)
        if os.path.exists(f):
            keep = [ln.strip() for ln in read_text(f, 1500).splitlines() if "port" in ln.lower()][:5]
            if keep:
                parts.append("%s: %s" % (rel, " | ".join(keep)))

    for name in ("docker-compose.yml", "docker-compose.yaml", "compose.yml", "compose.yaml"):
        f = os.path.join(path, name)
        if os.path.exists(f):
            keep = [ln.strip() for ln in read_text(f, 4000).splitlines()
                    if any(k in ln for k in ("services:", "image:", "ports:", "command:", "container_name:"))
                    or re.match(r"^\s{2}[A-Za-z0-9_-]+:\s*$", ln)][:40]
            parts.append("--- %s 摘要 ---\n%s" % (name, "\n".join(keep)))

    env = os.path.join(path, ".env")
    if os.path.exists(env):
        env_text = read_text(env, 4000)
        keep = [ln.strip() for ln in env_text.splitlines()
                if re.match(r"^\s*[A-Za-z0-9_]*PORT[A-Za-z0-9_]*\s*=", ln)]
        if keep:
            parts.append(".env 端口配置: " + " | ".join(keep[:5]))
        keys = [m.group(1) for ln in env_text.splitlines()
                for m in [re.match(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=", ln)] if m]
        if keys:
            parts.append(".env 键名（值已省略）: " + ", ".join(keys[:20]))

    for name in ("README.md", "README.rst", "readme.md"):
        f = os.path.join(path, name)
        if os.path.exists(f):
            parts.append("--- %s 摘要 ---\n%s" %
                         (name, "\n".join(read_text(f, 3000).splitlines()[:40])))
            break

    # 根目录入口脚本的端口线索
    root_hints = script_port_hints(path, entries, 12)
    if root_hints:
        parts.append("根目录端口线索: " + " | ".join(root_hints))
    root_envs = env_names(path, entries)
    if root_envs:
        parts.append("根目录脚本引用的环境变量: " + ", ".join(root_envs))
    root_admins = detect_admin_paths(path)
    if root_admins:
        parts.append("后台入口线索（来自目录/路由）: " + ", ".join(root_admins))

    # monorepo：一级子项目的启动脚本、环境变量与端口
    for sub in subdirs[:10]:
        sd = os.path.join(path, sub)
        try:
            sfiles = sorted(os.listdir(sd))
        except Exception:
            continue
        hint = detect_project(sd, sfiles)
        if not hint:
            continue
        seg = ["[子项目 %s] 类型=%s 初判命令=%s 初判端口=%s" %
               (sub, hint.get("type") or "?", hint.get("start") or "?", hint.get("port"))]
        sub_pkg = os.path.join(sd, "package.json")
        if os.path.exists(sub_pkg):
            try:
                pdata = json.loads(read_text(sub_pkg))
                seg.append("scripts=" + json.dumps(pdata.get("scripts") or {}, ensure_ascii=False)[:500])
            except Exception:
                pass
        for envname in (".env", ".env.local"):
            ef = os.path.join(sd, envname)
            if os.path.exists(ef):
                keep = [ln.strip() for ln in read_text(ef, 3000).splitlines()
                        if re.match(r"^\s*[A-Za-z0-9_]*(PORT|HOST)[A-Za-z0-9_]*\s*=", ln)]
                if keep:
                    seg.append("env=" + " | ".join(keep[:5]))
        sub_hints = script_port_hints(sd, sfiles, 4)
        if sub_hints:
            seg.append("端口线索=" + " | ".join(sub_hints))
        sub_envs = env_names(sd, sfiles)
        if sub_envs:
            seg.append("环境变量=" + ", ".join(sub_envs))
        sub_admins = detect_admin_paths(sd)
        if sub_admins:
            seg.append("后台线索=" + ", ".join(sub_admins))
        parts.append("\n".join(seg))

    makefile = os.path.join(path, "Makefile")
    if os.path.exists(makefile):
        targets = [ln.strip() for ln in read_text(makefile, 3000).splitlines()
                   if re.match(r"^[A-Za-z0-9_.-]+:\s*$", ln)][:15]
        if targets:
            parts.append("Makefile targets: " + ", ".join(targets))

    hint = detect_project(path, entries)
    if hint:
        parts.append("本地规则初判: " + json.dumps(hint, ensure_ascii=False))

    # 环境要求 + 本机可用工具链：让 AI 知道项目要什么、本机有什么，避免给出跑不通的命令
    try:
        env_req = project_env_requirements(path)["requirements"]
        declared = {k: v for k, v in env_req.items() if v}
        if declared:
            parts.append("项目环境要求: " + json.dumps(declared, ensure_ascii=False))
        local_ver = local_versions()
        available = {k: local_ver.get(k) for k in
                     ("node", "java", "go", "rustc", "python3") if local_ver.get(k)}
        mgrs = [m for m in ("fnm", "corepack", "sdk", "jenv", "rustup", "pyenv")
                if shutil.which(m, path=ENV.get("PATH"))]
        if available:
            parts.append("本机可用版本: " + json.dumps(available, ensure_ascii=False))
        if mgrs:
            parts.append("本机版本管理工具: " + ", ".join(mgrs))
        # 已有虚拟环境：告诉 AI 用 venv 解释器（而非全局 python3）
        for vrel in (".venv/bin/python", "venv/bin/python", ".env/bin/python"):
            if os.path.isfile(os.path.join(path, vrel)):
                parts.append("项目虚拟环境: " + os.path.join(path, vrel))
                break
    except Exception:
        pass

    return "\n".join(parts)[:8000]


def parse_ai_result(text, root):
    if not text:
        return None
    m = re.search(r"\{[\s\S]*\}", text)
    if not m:
        return None
    try:
        data = json.loads(m.group(0))
    except Exception:
        return None

    def clean_start(value):
        raw = str(value or "").strip()
        return next((ln.strip() for ln in raw.splitlines() if ln.strip()), "")[:200]

    services = []
    raw_services = data.get("services")
    if isinstance(raw_services, list):
        for item in raw_services[:10]:
            if not isinstance(item, dict):
                continue
            spath = str(item.get("path") or "").strip()
            if spath and not os.path.isabs(spath):
                spath = os.path.join(root, spath)
            spath = normalize_path(spath or root)
            if not is_under(spath, root):
                spath = root
            start = clean_start(item.get("start"))
            if not start:
                continue
            services.append({
                "name": str(item.get("name") or "").strip()[:40]
                        or os.path.basename(spath.rstrip("/")) or spath,
                "path": spath,
                "start": start,
                "port": clean_port(item.get("port")),
                "admin": normalize_admin(item.get("admin")),
                "reason": str(item.get("reason") or "").strip()[:100],
            })

    if not services:
        start = clean_start(data.get("start"))
        if not start:
            return None
        services = [{
            "name": str(data.get("name") or "").strip()[:40]
                    or os.path.basename(root.rstrip("/")) or root,
            "path": root,
            "start": start,
            "port": clean_port(data.get("port")),
            "admin": normalize_admin(data.get("admin")),
            "reason": str(data.get("reason") or "").strip()[:100],
        }]

    for s in services:
        try:
            s["type"] = (detect_project(s["path"], os.listdir(s["path"])) or {}).get("type", "")
        except Exception:
            s["type"] = ""
        s["env"] = env_report(s["path"])
        if not s.get("admin"):
            try:
                admins = detect_admin_paths(s["path"])
                if admins:
                    s["admin"] = admins[0]
            except Exception:
                pass

    first = services[0]
    return {
        "name": first["name"],
        "start": first["start"],
        "port": first["port"],
        "admin": first.get("admin") or "",
        "reason": str(data.get("reason") or first["reason"] or "").strip()[:120],
        "services": services,
    }


def mark_ai_services(data):
    existing = {os.path.realpath(normalize_path(p["path"])) for p in load_projects()}
    for s in data.get("services", []):
        s["exists"] = os.path.realpath(s["path"]) in existing
    return data


def call_ollama_text(model, prompt):
    body = json.dumps({
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "stream": False,
        "format": "json",
        "options": {"temperature": 0},
    }).encode()
    req = Request(OLLAMA + "/api/chat", data=body, headers={"Content-Type": "application/json"})
    with urlopen(req, timeout=AI_TIMEOUT) as r:
        data = json.load(r)
    return (data.get("message") or {}).get("content") or ""
