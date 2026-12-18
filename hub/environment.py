from . import safety
from urllib.request import Request
from urllib.request import urlopen
import json
import os
import re
import shlex
import shutil
import subprocess
import time
import uuid
from .core import DEFAULT_SCAN_ROOTS, ENV, ENV_FILE
from .projects import clean_port, normalize_admin, normalize_path
from .storage import load_json_file, load_projects, save_projects, write_json_file


# ---------------- 项目扫描 ----------------

SCAN_SKIP = {"node_modules", ".git", ".hg", ".svn", "dist", "build", "target", "out",
             "__pycache__", ".venv", "venv", "env", ".next", ".nuxt", ".turbo",
             ".cache", "coverage", "Pods", "vendor", ".idea", ".vscode", "logs"}


def read_text(path, limit=200000):
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            return f.read(limit)
    except Exception:
        return ""


def detect_env_port(d):
    for name in (".env", ".env.local", ".env.development", ".env.dev"):
        m = re.search(r"^\s*(?:PORT|SERVER_PORT|VITE_PORT|APP_PORT)\s*=\s*[\"']?(\d{2,5})",
                      read_text(os.path.join(d, name)), re.M)
        if m:
            return int(m.group(1))
    return None


def detect_spring_port(d):
    for rel in ("src/main/resources/application.properties",
                "src/main/resources/application.yml",
                "src/main/resources/application.yaml"):
        text = read_text(os.path.join(d, rel))
        if not text:
            continue
        m = (re.search(r"server\.port\s*=\s*(\d{2,5})", text)
             or re.search(r"port\s*:\s*(\d{2,5})", text))
        if m:
            return int(m.group(1))
    return None


def detect_node(d):
    from .analysis import script_port_hints
    try:
        data = json.loads(read_text(os.path.join(d, "package.json")))
    except Exception:
        return None
    scripts = data.get("scripts") or {}
    key = next((k for k in ("dev", "start", "serve", "develop") if k in scripts), None)
    if not key:
        return None

    if os.path.exists(os.path.join(d, "pnpm-lock.yaml")):
        manager = "pnpm"
    elif os.path.exists(os.path.join(d, "yarn.lock")):
        manager = "yarn"
    elif os.path.exists(os.path.join(d, "bun.lockb")) or os.path.exists(os.path.join(d, "bun.lock")):
        manager = "bun"
    else:
        manager = "npm"
    command = "yarn %s" % key if manager == "yarn" else "%s run %s" % (manager, key)

    script = str(scripts.get(key) or "").lower()
    port = None
    if "vite" in script:
        for f in ("vite.config.ts", "vite.config.js", "vite.config.mjs", "vite.config.mts"):
            m = re.search(r"port\s*:\s*(\d{2,5})", read_text(os.path.join(d, f)))
            if m:
                port = int(m.group(1))
                break
        port = port or 5173
    elif "next" in script or "nuxt" in script or "react-scripts" in script:
        port = 3000
    elif "ng serve" in script:
        port = 4200
    if not port:
        for hint in script_port_hints(d, sorted(os.listdir(d)), 3):
            m = re.search(r"(?i)(?:port\s*[=:]\s*[\"']?|listen\(\s*|PORT\s*\|\|\s*)(\d{2,5})", hint)
            if m:
                port = int(m.group(1))
                break
    return {"type": "Node", "start": command, "port": port or detect_env_port(d)}


def detect_project(d, files):
    fs = set(files)
    if "package.json" in fs:
        info = detect_node(d)
        if info:
            return info
    if "pom.xml" in fs:
        text = read_text(os.path.join(d, "pom.xml")).lower()
        if "spring-boot" in text:
            return {"type": "Spring", "start": "mvn spring-boot:run",
                    "port": detect_spring_port(d) or 8080}
    if "build.gradle" in fs or "build.gradle.kts" in fs:
        name = "build.gradle" if "build.gradle" in fs else "build.gradle.kts"
        text = read_text(os.path.join(d, name)).lower()
        if "org.springframework.boot" in text:
            gradlew = "./gradlew" if os.path.exists(os.path.join(d, "gradlew")) else "gradle"
            return {"type": "Spring", "start": gradlew + " bootRun",
                    "port": detect_spring_port(d) or 8080}
    if "manage.py" in fs:
        return {"type": "Django", "start": "python3 manage.py runserver", "port": 8000}
    if "go.mod" in fs:
        return {"type": "Go", "start": "go run .", "port": detect_env_port(d)}
    if "Cargo.toml" in fs:
        return {"type": "Rust", "start": "cargo run", "port": detect_env_port(d)}
    if "composer.json" in fs and "artisan" in fs:
        return {"type": "Laravel", "start": "php artisan serve", "port": 8000}

    if "requirements.txt" in fs:
        req = read_text(os.path.join(d, "requirements.txt")).lower()
        if "fastapi" in req or "uvicorn" in req:
            for rel in ("main.py", "app/main.py", "server.py"):
                if "FastAPI(" in read_text(os.path.join(d, rel)):
                    target = rel[:-3].replace("/", ".") + ":app"
                    return {"type": "FastAPI",
                            "start": "python3 -m uvicorn %s --reload" % target, "port": 8000}
        if "flask" in req:
            for name in [f for f in files if f.endswith(".py")][:30]:
                if "Flask(" in read_text(os.path.join(d, name)):
                    return {"type": "Flask", "start": "python3 %s" % name, "port": 5000}
        if "streamlit" in req and os.path.exists(os.path.join(d, "app.py")):
            return {"type": "Streamlit", "start": "streamlit run app.py", "port": 8501}

    for name in ("docker-compose.yml", "docker-compose.yaml", "compose.yml", "compose.yaml"):
        if name in fs:
            if not shutil.which("docker"):
                return None
            m = re.search(r"-\s*[\"']?(\d{2,5}):\d{2,5}", read_text(os.path.join(d, name)))
            return {"type": "Docker", "start": "docker compose up",
                    "port": int(m.group(1)) if m else None}

    # 没有 package.json 的单文件 Node 服务（server.js / app.js）
    for name in ("server.js", "app.js", "index.js", "main.js"):
        if name in fs:
            text = read_text(os.path.join(d, name), 200000)
            if "listen(" in text or "createServer" in text:
                port = detect_env_port(d)
                if not port:
                    m = re.search(
                        r"(?:\.listen\(\s*|PORT[^\n]{0,40}\|\|\s*)(\d{2,5})", text)
                    port = int(m.group(1)) if m else None
                return {"type": "Node", "start": "node " + name, "port": port}
    return None


# ---------------- 项目环境检测 ----------------

_ENV_REQ_CACHE = {}
_LOCAL_VER_CACHE = {"at": 0.0, "data": {}}
_FNM_VERS_CACHE = {"at": 0.0, "data": []}
_VERSION_CMD = {
    "node": ["node", "-v"], "npm": ["npm", "-v"], "pnpm": ["pnpm", "-v"],
    "yarn": ["yarn", "-v"], "bun": ["bun", "-v"], "python3": ["python3", "--version"],
    "java": ["java", "-version"], "go": ["go", "version"], "rustc": ["rustc", "--version"],
}


def _ver_tuple(text):
    m = re.search(r"(\d+)(?:\.(\d+))?(?:\.(\d+))?", str(text or ""))
    return tuple(int(x or 0) for x in m.groups()) if m else None


def _ver_cmp(cur, base, op):
    if op == ">":
        return cur > base
    if op == ">=":
        return cur >= base
    if op == "<":
        return cur < base
    if op == "<=":
        return cur <= base
    if op == "^":
        if cur < base:
            return False
        if base[0] > 0:
            return cur[0] == base[0]
        if base[1] > 0:
            return cur[0] == 0 and cur[1] == base[1]
        return cur[:2] == base[:2]
    if op == "~":
        return cur >= base and cur[0] == base[0] and cur[1] == base[1]
    return cur == base


def _compatible_release(cur, num, op):
    """PEP 440 兼容版本 ~=X.Y (-> >=X.Y,<X+1) 或 ~=X.Y.Z (-> <X.Y+1)。"""
    if op != "~=":
        return None
    base = _ver_tuple(num)
    if not base or cur < base:
        return False
    parts = num.count(".") + 1
    if parts >= 3:
        return cur[0] == base[0] and cur[1] == base[1]
    return cur[0] == base[0]


def version_satisfies(version, spec):
    """判断版本是否满足 engines / packageManager 约束，无法判断时返回 None。"""
    cur = _ver_tuple(version)
    if not cur or not str(spec or "").strip():
        return None
    for alt in re.split(r"\|\|", str(spec)):
        # 支持 ~= / >= / <= / ^ / ~ / > / < / =，逗号或空格分隔的多个约束
        tokens = re.findall(r"(~=|>=|<=|\^|~|>|<|=)?\s*(\d+(?:\.\d+){0,2})", alt)
        if not tokens:
            continue
        ok = True
        for op, num in tokens:
            base = _ver_tuple(num)
            if op == "~=":
                ok = _compatible_release(cur, num, op)
            elif not op or op == "=":
                # 只写到主版本/次版本时按前缀匹配，例如 .nvmrc 里写 18 或 18.20
                parts = num.count(".") + 1
                ok = cur[:parts] == base[:parts] if parts < 3 else cur == base
            else:
                ok = _ver_cmp(cur, base, op)
            if not ok:
                break
        if ok:
            return True
    return False


def local_versions(force=False):
    now = time.time()
    if not force and now - _LOCAL_VER_CACHE["at"] < 60:
        return dict(_LOCAL_VER_CACHE["data"])
    data = {}
    path_env = ENV.get("PATH")
    for name, argv in _VERSION_CMD.items():
        if not shutil.which(argv[0], path=path_env):
            data[name] = ""
            continue
        try:
            proc = subprocess.run(argv, capture_output=True, text=True, timeout=3, env=ENV)
            # java -version 输出到 stderr，其余多数在 stdout，合并后再匹配
            out = (proc.stdout or "") + "\n" + (proc.stderr or "")
            m = re.search(r"\d+(?:\.\d+){1,2}", out)
            data[name] = m.group(0) if m else ""
        except Exception:
            data[name] = ""
    data["corepack"] = shutil.which("corepack", path=path_env) or ""
    data["fnm"] = shutil.which("fnm", path=path_env) or ""
    _LOCAL_VER_CACHE.update({"at": now, "data": data})
    return dict(data)


def project_env_requirements(d):
    """读取项目声明的 Node/npm/Python 版本约束（只读文件，不执行命令）。"""
    cached = _ENV_REQ_CACHE.get(d)
    if cached and time.time() - cached[0] < 30:
        return cached[1]

    pkg_file = os.path.join(d, "package.json")
    pkg = {}
    if os.path.exists(pkg_file):
        try:
            pkg = json.loads(read_text(pkg_file))
        except Exception:
            pkg = {}
    engines = pkg.get("engines") if isinstance(pkg.get("engines"), dict) else {}

    req = {"node": {}, "packageManager": {}, "npm": {}, "python": {},
           "java": {}, "go": {}, "rust": {}}
    node_spec = str(engines.get("node") or "").strip()
    node_src = "engines.node" if node_spec else ""
    for name in (".nvmrc", ".node-version"):
        text = read_text(os.path.join(d, name)).strip()
        if text and not text.startswith("#"):
            node_spec, node_src = text, name
            break
    if node_spec:
        req["node"] = {"spec": node_spec, "source": node_src}

    pm = str(pkg.get("packageManager") or "").strip()
    if "@" in pm:
        name, _, ver = pm.partition("@")
        if name in ("npm", "pnpm", "yarn", "bun") and ver:
            req["packageManager"] = {"name": name, "version": ver}
    npm_spec = str(engines.get("npm") or "").strip()
    if npm_spec:
        req["npm"] = {"spec": npm_spec}

    py_spec = read_text(os.path.join(d, ".python-version")).strip()
    py_src = ".python-version" if py_spec else ""
    if not py_spec:
        m = re.search(r'requires-python\s*=\s*"([^"]+)"',
                      read_text(os.path.join(d, "pyproject.toml"), 20000))
        if m:
            py_spec, py_src = m.group(1).strip(), "pyproject.toml"
    if py_spec:
        req["python"] = {"spec": py_spec, "source": py_src}

    # Java：pom.xml / build.gradle / 版本管理器声明文件
    java_spec, java_src = "", ""
    pom = read_text(os.path.join(d, "pom.xml"), 20000)
    for tag in ("maven.compiler.release", "java.version", "maven.compiler.source", "maven.compiler.target"):
        m = re.search(r"<%s>\s*([^<\s]+)" % re.escape(tag), pom)
        if m:
            java_spec, java_src = m.group(1).strip(), "pom.xml"
            break
    if not java_spec:
        for gname in ("build.gradle", "build.gradle.kts"):
            gtext = read_text(os.path.join(d, gname), 20000)
            m = re.search(r"sourceCompatibility\s*=\s*['\"]?(?:JavaVersion\.VERSION_)?(\d+(?:_\d+)?)", gtext)
            if not m:
                m = re.search(r"JavaLanguageVersion\.of\(\s*(\d+)", gtext)
            if m:
                java_spec, java_src = m.group(1).strip().replace("_", "."), gname
                break
    if not java_spec:
        for vname in (".sdkmanrc", ".jenv-version", ".tool-versions"):
            vtext = read_text(os.path.join(d, vname)).strip()
            if vname == ".tool-versions":
                m = re.search(r"(?m)^\s*java\s+([^\s#]+)", vtext)
            elif vname == ".sdkmanrc":
                m = re.search(r"(?m)^\s*java\s*=\s*([^\s#]+)", vtext)
            else:
                m = re.match(r"^([^\s#]+)", vtext)
            if m:
                java_spec, java_src = m.group(1).strip(), vname
                break
    if java_spec:
        req["java"] = {"spec": java_spec, "source": java_src}

    # Go：go.mod 的 go / toolchain 指令
    gomod = read_text(os.path.join(d, "go.mod"), 20000)
    m = re.search(r"(?m)^\s*go\s+(\d+(?:\.\d+)*)", gomod)
    if m:
        req["go"] = {"spec": m.group(1).strip(), "source": "go.mod"}
    else:
        m = re.search(r"(?m)^\s*toolchain\s+go(\d+(?:\.\d+)*)", gomod)
        if m:
            req["go"] = {"spec": m.group(1).strip(), "source": "go.mod"}

    # Rust：rust-toolchain.toml / rust-toolchain
    rust_spec, rust_src = "", ""
    rtoml = read_text(os.path.join(d, "rust-toolchain.toml"), 20000)
    m = re.search(r"(?m)^\s*channel\s*=\s*['\"]([^'\"]+)", rtoml)
    if m:
        rust_spec, rust_src = m.group(1).strip(), "rust-toolchain.toml"
    if not rust_spec:
        rplain = read_text(os.path.join(d, "rust-toolchain")).strip()
        if rplain and not rplain.startswith("["):
            rust_spec, rust_src = rplain, "rust-toolchain"
    if rust_spec:
        req["rust"] = {"spec": rust_spec, "source": rust_src}

    npmrc = read_text(os.path.join(d, ".npmrc"), 20000)
    info = {"requirements": req,
            "engineStrict": bool(re.search(r"(?m)^\s*engine-strict\s*=\s*true", npmrc))}
    _ENV_REQ_CACHE[d] = (time.time(), info)
    return info


def fnm_versions():
    """列出 fnm 已安装的 Node 版本，用于判断能否自动切换。"""
    if time.time() - _FNM_VERS_CACHE["at"] < 60:
        return list(_FNM_VERS_CACHE["data"])
    fnm = local_versions().get("fnm")
    versions = []
    if fnm:
        try:
            out = subprocess.run([fnm, "ls"], capture_output=True, text=True,
                                 timeout=5, env=ENV).stdout
            versions = re.findall(r"v(\d+\.\d+\.\d+)", out)
        except Exception:
            versions = []
    _FNM_VERS_CACHE.update({"at": time.time(), "data": versions})
    return list(versions)


def fnm_has_node(spec):
    return bool(spec) and any(version_satisfies(v, spec) is True for v in fnm_versions())


def load_env_prefs():
    data = load_json_file(ENV_FILE, {})
    return data if isinstance(data, dict) else {}


@safety.serialized(safety.config_lock)
def save_node_pref(path, version):
    prefs = load_env_prefs()
    prefs[os.path.realpath(path)] = {"node": version}
    write_json_file(ENV_FILE, prefs)


def fnm_retry_candidates(current_command):
    """EBADENGINE 时可选的重试版本：排除当前大版本，优先新的。"""
    cur_major = (_ver_tuple(local_versions().get("node")) or (0,))[0]
    versions = []
    for version in fnm_versions():
        ver = _ver_tuple(version)
        if not ver or ver[0] == cur_major:
            continue
        if "fnm exec --using=%s " % version in current_command:
            continue
        versions.append((ver, version))
    versions.sort(reverse=True)
    return [v for _, v in versions[:2]]


def env_report(d):
    """返回项目环境要求、本机版本以及不匹配项，供识别结果和卡片展示。"""
    from .tools import env_ignored
    info = project_env_requirements(d)
    req = info["requirements"]
    local = local_versions()
    issues = []

    pm = req.get("packageManager") or {}
    pm_name, pm_ver = pm.get("name"), pm.get("version")
    if pm_name and pm_ver:
        cur = local.get(pm_name) or ""
        if version_satisfies(cur, pm_ver) is False:
            fix = "，启动时自动用 corepack 切换" if local.get("corepack") else ""
            issues.append("需要 %s %s（当前 %s）%s" % (pm_name, pm_ver, cur or "未安装", fix))
    elif (req.get("npm") or {}).get("spec"):
        spec = req["npm"]["spec"]
        cur = local.get("npm") or ""
        if version_satisfies(cur, spec) is False:
            issues.append("需要 npm %s（当前 %s）" % (spec, cur or "未安装"))

    node = req.get("node") or {}
    if node.get("spec"):
        cur = local.get("node") or ""
        if version_satisfies(cur, node["spec"]) is False:
            if local.get("fnm") and fnm_has_node(node["spec"]):
                hint = "，启动时自动用 fnm 切换"
            elif local.get("fnm"):
                hint = "，可运行 fnm install %s 后自动切换" % node["spec"]
            else:
                hint = "，可安装 fnm 后自动切换"
            issues.append("需要 Node %s（当前 %s）%s" % (node["spec"], cur or "未安装", hint))

    py = req.get("python") or {}
    if py.get("spec"):
        cur = local.get("python3") or ""
        if version_satisfies(cur, py["spec"]) is False:
            issues.append("需要 Python %s（当前 %s）" % (py["spec"], cur or "未安装"))

    _ENV_LABELS = (("java", "JDK", "java"), ("go", "Go", "go"), ("rust", "Rust", "rustc"))
    for key, label, local_key in _ENV_LABELS:
        item = req.get(key) or {}
        if not item.get("spec"):
            continue
        cur = local.get(local_key) or ""
        if version_satisfies(cur, item["spec"]) is False:
            src = "（声明来自 %s）" % item.get("source") if item.get("source") else ""
            issues.append("需要 %s %s（当前 %s）%s" %
                          (label, item["spec"], cur or "未安装", src))

    return {"requirements": req,
            "current": {k: local.get(k, "") for k in
                        ("node", "npm", "pnpm", "yarn", "python3", "java", "go", "rustc")},
            "issues": issues,
            "fixes": env_fix_suggestions(req, local),
            "ignored": env_ignored(d),
            "engineStrict": info.get("engineStrict")}


def env_fix_suggestions(req, local):
    """根据环境落差生成可操作的修复建议。

    每个 fix 包含：
      - detected: 本机探测到的工具（向用户明示"发现了什么"）
      - options:  所有可选方案，每项 {tool, provider, command, note, available, recommended}
      - command/note/provider: 当前推荐方案的快捷字段（兼容旧前端）
    原则：把"探测结果"和"所有选项"都摆出来，让用户知情并可纠正。
    """
    from .tools import _tool_path
    fixes = []

    def add(kind, label, version, options, detected=""):
        # options: list of (tool, provider, command, note, available)
        opts = []
        for tool, provider, command, note, available in options:
            opts.append({"tool": tool, "provider": provider, "command": command,
                         "note": note, "available": bool(available)})
        recommended_idx = 0
        for i, o in enumerate(opts):
            if o["available"]:
                recommended_idx = i
                break
        for i, o in enumerate(opts):
            o["recommended"] = (i == recommended_idx)
        best = opts[recommended_idx]
        fixes.append({"kind": kind, "label": label, "version": version,
                      "detected": detected,
                      "command": best["command"], "note": best["note"],
                      "provider": best["provider"], "autoInstall": False,
                      "options": opts})

    pm = req.get("packageManager") or {}
    if pm.get("name") and pm.get("version") and \
            version_satisfies(local.get(pm["name"]), pm["version"]) is False:
        has_cp = bool(local.get("corepack"))
        add("node", "包管理器", pm["version"], [
            ("corepack", "corepack",
             "corepack prepare %s@%s --activate" % (pm["name"], pm["version"]),
             "本机已有 corepack，可直接锁定项目要求的版本", has_cp),
            ("手动启用", "", "npm i -g corepack && corepack enable",
             "启用 corepack 后项目会自动使用锁定的包管理器版本", True),
        ], detected="corepack" if has_cp else "")

    node = req.get("node") or {}
    if node.get("spec") and version_satisfies(local.get("node"), node["spec"]) is False:
        ver = node["spec"].lstrip("v")
        has_fnm = bool(local.get("fnm"))
        add("node", "Node.js", ver, [
            ("fnm", "fnm", "fnm install %s && fnm use %s" % (ver, ver),
             "本机已有 fnm，安装后项目会自动切换到该版本", has_fnm),
            ("Homebrew", "", "brew install fnm && fnm install %s" % ver,
             "先装 fnm 版本管理器，再用它安装 Node %s" % ver, True),
        ], detected="fnm" if has_fnm else "")

    py = req.get("python") or {}
    if py.get("spec") and version_satisfies(local.get("python3"), py["spec"]) is False:
        ver = py["spec"].lstrip("v")
        has_pyenv = bool(_tool_path("pyenv"))
        add("python", "Python", ver, [
            ("pyenv", "pyenv", "pyenv install %s && pyenv local %s" % (ver, ver),
             "本机已有 pyenv，项目内锁定版本", has_pyenv),
            ("Homebrew", "", "brew install pyenv && pyenv install %s" % ver,
             "先装 pyenv，再用它安装 Python %s" % ver, True),
        ], detected="pyenv" if has_pyenv else "")

    # Java（用户最关心）：SDKMAN / jenv / 直接安装 三种方案全列出
    java = req.get("java") or {}
    if java.get("spec") and version_satisfies(local.get("java"), java["spec"]) is False:
        ver = java["spec"]
        major = "".join(ch for ch in ver if ch.isdigit())[:2] or ver
        has_sdk = bool(_tool_path("sdk"))
        has_jenv = bool(_tool_path("jenv"))
        detected = "SDKMAN" if has_sdk else ("jenv" if has_jenv else "")
        add("java", "JDK", ver, [
            ("SDKMAN", "sdkman", "sdk install java %s" % ver,
             "用 SDKMAN 安装，可在项目内切换，不污染全局", has_sdk),
            ("jenv", "jenv",
             "brew install openjdk@%s && jenv add /Library/Java/JavaVirtualMachines/openjdk-%s.jdk/Contents/Home" % (major, major),
             "用 jenv 管理已安装的 JDK", has_jenv),
            ("直接安装", "", "brew install openjdk@%s" % major,
             "用 Homebrew 装到系统，不提供项目级切换", True),
        ], detected=detected)

    # Go
    go = req.get("go") or {}
    if go.get("spec") and version_satisfies(local.get("go"), go["spec"]) is False:
        ver = go["spec"]
        has_goenv = bool(_tool_path("goenv"))
        add("go", "Go", ver, [
            ("goenv", "goenv", "goenv install %s && goenv local %s" % (ver, ver),
             "本机已有 goenv，项目内自动切换", has_goenv),
            ("Homebrew", "", "brew install go@%s" % ver,
             "用 Homebrew 安装 Go %s" % ver, True),
        ], detected="goenv" if has_goenv else "")

    # Rust
    rust = req.get("rust") or {}
    if rust.get("spec") and version_satisfies(local.get("rustc"), rust["spec"]) is False:
        ver = rust["spec"]
        has_rustup = bool(_tool_path("rustup"))
        add("rust", "Rust", ver, [
            ("rustup", "rustup", "rustup toolchain install %s" % ver,
             "本机已有 rustup，安装后项目自动使用该工具链", has_rustup),
            ("安装 rustup", "rustup",
             "curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh",
             "先装 rustup，它会自动读取 rust-toolchain 文件", True),
        ], detected="rustup" if has_rustup else "")

    return fixes


def _prefix_pm(command, name):
    """把命令里每个 npm/pnpm/yarn 调用改成 corepack 前缀，复用项目锁定的版本。"""
    pattern = re.compile(
        r"(^|&&|\|\||;|\|)(\s*(?:[A-Za-z_][A-Za-z0-9_]*=(?:\"[^\"]*\"|'[^']*'|\S+)\s+)*)"
        r"(" + re.escape(name) + r")(?=\s)")
    return pattern.sub(lambda m: m.group(1) + m.group(2) + "corepack " + m.group(3), command)


def _fnm_wrap(command, version=None):
    """用 fnm 指定的 Node 执行整条命令（含 && 串联时整体生效）。"""
    use = ("--using=%s " % version) if version else ""
    return "fnm exec %s-- /bin/zsh -c %s" % (use, shlex.quote(command))


def wrap_command(command, directory):
    """按项目声明自动套用 corepack / fnm，返回 (实际执行命令, 说明)。"""
    cmd = (command or "").strip()
    if not cmd:
        return cmd, ""
    req = project_env_requirements(directory)["requirements"]
    local = local_versions()
    notes = []

    pm = req.get("packageManager") or {}
    name, ver = pm.get("name"), pm.get("version")
    if name in ("npm", "pnpm", "yarn") and ver and not re.search(r"\bcorepack\b", cmd):
        if version_satisfies(local.get(name), ver) is False and local.get("corepack"):
            wrapped = _prefix_pm(cmd, name)
            if wrapped != cmd:
                cmd = wrapped
                notes.append("corepack %s@%s" % (name, ver))

    node = req.get("node") or {}
    pref = (load_env_prefs().get(os.path.realpath(directory)) or {}).get("node")
    if pref and pref in fnm_versions() and not re.search(r"\bfnm exec\b", cmd) and \
            (_ver_tuple(pref) or (0, 0, 0)) != (_ver_tuple(local.get("node")) or (0, 0, 0)):
        cmd = _fnm_wrap(cmd, pref)
        notes.append("fnm Node %s" % pref)
    pin_file = node.get("source") in (".nvmrc", ".node-version")
    if pin_file and not re.search(r"\bfnm exec\b", cmd) and \
            version_satisfies(local.get("node"), node.get("spec")) is False:
        if local.get("fnm") and fnm_has_node(node.get("spec")) and \
                not re.match(r"^\s*fnm\b", cmd):
            cmd = _fnm_wrap(cmd)
            notes.append("fnm Node %s" % node.get("spec"))

    return cmd, ("已自动使用 " + "、".join(notes) if notes else "")


def detect_admin_paths(root, max_files=120):
    """从目录结构和路由字面量中识别后台入口，返回形如 ['/admin'] 的候选。"""
    found = []

    def add(p):
        p = "/" + str(p).strip("/")
        if 2 <= len(p) <= 40 and p not in found:
            found.append(p)

    for rel in ("admin", "pages/admin", "src/pages/admin", "src/views/admin",
                "views/admin", "app/admin", "src/app/admin", "public/admin",
                "src/routes/admin", "routes/admin", "static/admin",
                "admin.html", "public/admin.html", "src/admin.html",
                "admin/index.html", "public/admin/index.html"):
        if os.path.exists(os.path.join(root, rel)):
            add("/admin")
            break

    pattern = re.compile(
        r"[\"'](/(?:admin|dashboard|manage|console|backstage)(?:[a-zA-Z0-9_/-]*))[\"']")
    scanned = 0
    for cur, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if not d.startswith(".") and d not in SCAN_SKIP]
        if os.path.relpath(cur, root).count(os.sep) >= 4:
            dirs[:] = []
        for name in files:
            if not name.endswith((".js", ".ts", ".jsx", ".tsx", ".vue", ".py", ".go", ".java")):
                continue
            scanned += 1
            if scanned > max_files:
                return found[:5]
            text = read_text(os.path.join(cur, name), 60000)
            low = text.lower()
            if not any(k in low for k in ("admin", "dashboard", "manage", "console", "backstage")):
                continue
            for m in pattern.finditer(text):
                add(m.group(1))
            if len(found) >= 5:
                return found[:5]
    return found[:5]


def admin_reachable(port, path):
    """确认后台路径在该端口上真实存在（404 视为不存在）。"""
    for host in ("127.0.0.1", "[::1]"):
        url = "http://%s:%d%s" % (host, port, path)
        try:
            with urlopen(Request(url, method="GET"), timeout=2.5) as resp:
                if resp.status < 500:
                    return True
        except Exception as exc:
            code = getattr(exc, "code", None)
            if code and code != 404:
                return True
    return False


def scan_projects(roots, depth=3, limit=300):
    seen, found = set(), []
    for raw in roots:
        root = normalize_path(raw)
        if not root or not os.path.isdir(root):
            continue
        base = root.rstrip(os.sep)
        for cur, dirs, files in os.walk(root):
            level = cur.rstrip(os.sep).count(os.sep) - base.count(os.sep)
            if level >= depth:
                dirs[:] = []
            dirs[:] = [x for x in dirs if not x.startswith(".") and x not in SCAN_SKIP]
            info = detect_project(cur, files)
            if not info:
                continue
            real = os.path.realpath(cur)
            if real in seen:
                continue
            seen.add(real)
            item = {"name": os.path.basename(cur) or cur, "path": cur, **info}
            admins = detect_admin_paths(cur, max_files=40)
            if admins:
                item["admin"] = admins[0]
            item["env"] = env_report(cur)
            found.append(item)
            if len(found) >= limit:
                return found
    return found


def handle_project_scan(payload):
    roots = payload.get("roots")
    if isinstance(roots, str):
        roots = roots.splitlines()
    roots = [r for r in (roots or []) if str(r).strip()]
    if not roots:
        roots = DEFAULT_SCAN_ROOTS
    try:
        depth = max(1, min(6, int(payload.get("depth") or 3)))
    except (TypeError, ValueError):
        depth = 3
    try:
        found = scan_projects(roots, depth)
    except Exception as exc:
        return {"ok": False, "message": str(exc), "projects": []}
    existing = {os.path.realpath(normalize_path(p["path"])) for p in load_projects()}
    for item in found:
        item["exists"] = os.path.realpath(item["path"]) in existing
    return {"ok": True, "projects": found}


@safety.serialized(safety.project_lock)
def handle_project_import(payload):
    items = payload.get("items") or []
    projects = load_projects()
    existing = {os.path.realpath(normalize_path(p["path"])) for p in projects}
    added = 0
    for it in items:
        path = normalize_path(it.get("path"))
        if not path or not os.path.isdir(path):
            continue
        real = os.path.realpath(path)
        if real in existing:
            continue
        projects.append({
            "id": "p-" + uuid.uuid4().hex[:8],
            "name": (it.get("name") or "").strip() or os.path.basename(path.rstrip("/")),
            "path": path,
            "start": (it.get("start") or "").strip(),
            "port": clean_port(it.get("port")),
            "admin": normalize_admin(it.get("admin")),
            "type": it.get("type") or "",
        })
        existing.add(real)
        added += 1
    save_projects(projects)
    return {"ok": True, "message": "已添加 %d 个项目" % added, "added": added}
