from hub import safety
import os
import re
import signal
import subprocess
import threading
import time
import uuid
from .core import ENV, HOME, LOGS_DIR, PORT, local_url, port_open, shell_args
from .storage import load_projects, load_runtime, save_projects, save_runtime


def project_by_id(pid):
    for p in load_projects():
        if p["id"] == pid:
            return p
    return None


def log_path_for(p):
    os.makedirs(LOGS_DIR, exist_ok=True)
    safe = re.sub(r"[^0-9A-Za-z_.-]+", "_", str(p["id"])) or "project"
    return os.path.join(LOGS_DIR, safe + ".log")


_RUNTIME_CHECK = {}


def project_process_env(p):
    """把项目绑定的运行时/工具链注入子进程环境，不改全局环境。

    数据来源：项目自带的 runtime（venv/node，GitHub 导入写入）+ envs.json 中
    按 realpath 记录的项目级绑定（java/go/rust/python，页面切换写入）。
    """
    from .environment import load_env_prefs
    env = dict(ENV)
    rt = p.get("runtime") if isinstance(p.get("runtime"), dict) else {}
    venv = rt.get("venv") or ""
    if venv:
        env["PATH"] = os.path.join(venv, "bin") + ":" + env.get("PATH", "/usr/bin:/bin")
        env["VIRTUAL_ENV"] = venv
        env.pop("PYTHONHOME", None)
    node = rt.get("node") or ""
    if node:
        node_dir = os.path.dirname(node)
        if node_dir and node_dir not in env["PATH"].split(":"):
            env["PATH"] = node_dir + ":" + env["PATH"]

    # 项目级绑定：从 envs.json 读取（兼容旧的 {"node": version} 结构）
    path = normalize_path(p.get("path") or "")
    if not path:
        return env
    binding = load_env_prefs().get(os.path.realpath(path)) or {}
    if not isinstance(binding, dict):
        return env

    def prepend_path(directory):
        if directory and directory not in env.get("PATH", "").split(":"):
            env["PATH"] = directory + ":" + env.get("PATH", "/usr/bin:/bin")

    # Java：javaPath 优先；否则尝试 sdkman/jenv 的版本目录
    java_ver = binding.get("java")
    java_home = binding.get("javaPath") or ""
    if java_ver and not java_home:
        provider = binding.get("provider") or ""
        if provider == "sdkman":
            candidate = os.path.expanduser("~/.sdkman/candidates/java/%s" % java_ver)
            if os.path.isdir(candidate):
                java_home = candidate
        elif provider == "jenv":
            candidate = os.path.expanduser("~/.jenv/versions/%s" % java_ver)
            if os.path.isdir(candidate):
                java_home = candidate
    if java_home and os.path.isdir(java_home):
        env["JAVA_HOME"] = java_home
        prepend_path(os.path.join(java_home, "bin"))

    # Go：goPath 作为 GOROOT
    go_ver = binding.get("go")
    goroot = binding.get("goPath") if go_ver else ""
    if go_ver and goroot and os.path.isdir(goroot):
        env["GOROOT"] = goroot
        prepend_path(os.path.join(goroot, "bin"))

    # Rust：设置 RUSTUP_TOOLCHAIN，rustup shims 在 ~/.cargo/bin
    rust_ver = binding.get("rust")
    if rust_ver:
        env["RUSTUP_TOOLCHAIN"] = rust_ver
        prepend_path(os.path.expanduser("~/.cargo/bin"))

    # Python 版本偏好：若指定了解释器路径则前置其目录
    py = binding.get("python")
    if py and os.path.isfile(py):
        prepend_path(os.path.dirname(py))

    return env


def runtime_broken(p):
    """检查 GitHub 导入项目的运行环境是否还在；返回问题描述，正常时返回空串。"""
    rt = p.get("runtime") if isinstance(p.get("runtime"), dict) else {}
    venv = rt.get("venv") or ""
    if not venv:
        return ""
    key = p.get("id") or venv
    cached = _RUNTIME_CHECK.get(key)
    if cached and time.time() - cached[0] < 60:
        return cached[1]
    message = ""
    python = os.path.join(venv, "bin", "python")
    if not os.path.exists(python):
        message = "运行环境已失效（.venv 不存在），请点「修复环境」重新安装依赖"
    else:
        try:
            out = subprocess.run([python, "-c", "import sys;print(sys.version.split()[0])"],
                                 capture_output=True, text=True, timeout=6).stdout.strip()
        except Exception as exc:
            out = ""
            message = "运行环境不可用（%s），请点「修复环境」重建" % str(exc)[:60]
        want = str(rt.get("pythonVersion") or "")
        major = ".".join(want.split(".")[:2])
        if not message and out and major and not out.startswith(major):
            message = "Python 已从 %s 变为 %s，建议点「修复环境」重建虚拟环境" % (want, out)
    _RUNTIME_CHECK[key] = (time.time(), message)
    return message


def clean_port(value):
    try:
        port = int(str(value).strip())
    except (TypeError, ValueError):
        return None
    return port if 1 <= port <= 65535 else None


def normalize_admin(value):
    value = str(value or "").strip()
    if not value:
        return ""
    if not value.startswith("/"):
        value = "/" + value
    return value[:60]


def normalize_path(value):
    """容错处理手工输入的路径：补全开头的 /、支持 ~、尝试相对 HOME 的位置。"""
    path = os.path.expanduser(str(value or "").strip())
    if not path:
        return ""
    if not os.path.isabs(path):
        for base in ("/", HOME):
            candidate = os.path.join(base, path)
            if os.path.isdir(candidate):
                path = candidate
                break
    return os.path.normpath(path)


PROJECT_MARKERS = ("package.json", "pom.xml", "build.gradle", "build.gradle.kts",
                   "docker-compose.yml", "docker-compose.yaml", "compose.yml",
                   "go.mod", "Cargo.toml", "manage.py", "composer.json", "pyproject.toml")


def looks_like_project_dir(d):
    return any(os.path.exists(os.path.join(d, m)) for m in PROJECT_MARKERS)


def workspace_list():
    """把同一父目录下的多个服务（如 api/frontend）归并为一个工作区。"""
    projects = load_projects()
    paths = {normalize_path(p.get("path") or "") for p in projects}
    out = {}
    for p in projects:
        path = normalize_path(p.get("path") or "")
        parent = os.path.dirname(path)
        if parent not in paths and looks_like_project_dir(parent):
            wid = "w:" + parent
            ws = out.setdefault(wid, {"id": wid, "name": os.path.basename(parent),
                                      "path": parent, "services": []})
        else:
            wid = p["id"]
            ws = out.setdefault(wid, {"id": wid, "name": p.get("name") or os.path.basename(path),
                                      "path": path, "services": []})
        ws["services"].append({"id": p["id"], "name": p.get("name"),
                               "path": path, "port": p.get("port")})
    return sorted(out.values(), key=lambda w: w["name"])


def workspace_by_id(wid):
    return next((w for w in workspace_list() if w["id"] == wid), None)


def exec_capture(args, timeout=10):
    try:
        p = subprocess.run(args, capture_output=True, text=True, timeout=timeout, env=ENV)
        return p.stdout or ""
    except Exception:
        return ""


def pid_alive(pid):
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    try:
        # 先回收自己启动的僵尸进程，避免误判为运行中
        wpid, _ = os.waitpid(pid, os.WNOHANG)
        if wpid == pid:
            return False
    except (ChildProcessError, OSError):
        pass
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


_PORTS_CACHE = {"ts": 0.0, "items": []}
_PORTS_LOCK = threading.Lock()


def port_from_addr(addr):
    part = addr.rsplit(":", 1)[-1].strip()
    return int(part) if part.isdigit() else None


def list_listeners(force=False):
    """返回本机所有 TCP 监听端口：[{pid, command, port}]，缓存 2 秒。"""
    now = time.time()
    with _PORTS_LOCK:
        if not force and now - _PORTS_CACHE["ts"] < 2.0:
            return list(_PORTS_CACHE["items"])
    out = exec_capture(["lsof", "-nP", "-iTCP", "-sTCP:LISTEN", "-Fpcn"])
    items, pid, command, seen = [], None, "", set()
    me = os.getpid()
    for line in out.splitlines():
        tag, val = line[:1], line[1:]
        if tag == "p":
            pid = int(val) if val.isdigit() else None
            command = ""
        elif tag == "c":
            command = val
        elif tag == "n" and pid and pid != me:
            port = port_from_addr(val)
            if port and (pid, port) not in seen:
                seen.add((pid, port))
                items.append({"pid": pid, "command": command, "port": port})
    with _PORTS_LOCK:
        _PORTS_CACHE["ts"] = now
        _PORTS_CACHE["items"] = items
    return list(items)


def invalidate_ports_cache():
    with _PORTS_LOCK:
        _PORTS_CACHE["ts"] = 0.0
        _PORTS_CACHE["items"] = []


def pids_cwd(pids):
    """批量查询进程工作目录：{pid: cwd}。"""
    result = {}
    pids = [p for p in set(pids) if p]
    for i in range(0, len(pids), 30):
        chunk = pids[i:i + 30]
        out = exec_capture(["lsof", "-a", "-d", "cwd",
                            "-p", ",".join(str(x) for x in chunk), "-Fn"])
        cur = None
        for line in out.splitlines():
            if line.startswith("p"):
                cur = int(line[1:]) if line[1:].isdigit() else None
            elif line.startswith("n") and cur:
                result[cur] = line[1:]
    return result


def ps_table():
    out = exec_capture(["ps", "-axo", "pid=,pgid=,pcpu=,rss=,lstart="])
    table = {}
    for line in out.splitlines():
        parts = line.split()
        if len(parts) < 4:
            continue
        try:
            pid, pgid = int(parts[0]), int(parts[1])
            table[pid] = {"pgid": pgid, "cpu": float(parts[2]), "rss": int(parts[3]),
                          "stamp": " ".join(parts[4:])}
        except ValueError:
            continue
    return table


def is_under(cwd, base):
    if not cwd or not base:
        return False
    try:
        cwd = os.path.realpath(cwd)
        base = os.path.realpath(base)
    except Exception:
        return False
    return cwd == base or cwd.startswith(base + os.sep)


# 编辑器 / 语言服务等进程也常常监听端口，展示与停止时排除，避免误伤
NOISE_COMMANDS = ("code helper", "language-server", "tsserver", "eslint", "prettier",
                  "pylance", "jedi", "gopls", "rust-analyzer", "docker desktop")


def collect_projects():
    from .environment import env_report
    projects = load_projects()
    runtime = load_runtime()
    listeners = list_listeners()
    ps = ps_table()
    cwds = pids_cwd([l["pid"] for l in listeners])

    useful = [l for l in listeners
              if not any(n in (l["command"] or "").lower() for n in NOISE_COMMANDS)]

    by_pid = {}
    for l in useful:
        by_pid.setdefault(l["pid"], {"command": l["command"], "ports": set()})["ports"].add(l["port"])

    out = []
    for p in projects:
        path = normalize_path(p.get("path") or "")
        entry = runtime.get(p["id"]) if isinstance(runtime.get(p["id"]), dict) else {}
        mpid = entry.get("pid") if safety.owned(entry, p) else None
        tree = set()
        if mpid:
            tree = {pid for pid, info in ps.items() if info["pgid"] == mpid}
            if pid_alive(mpid):
                tree.add(mpid)

        ports, pids = set(), set()
        for pid in tree:
            info = by_pid.get(pid)
            if info:
                ports |= info["ports"]
                pids.add(pid)
        # 没经本页面启动、但工作目录在项目内的监听进程，同样算作“运行中”
        for pid, info in by_pid.items():
            if is_under(cwds.get(pid, ""), path):
                ports |= info["ports"]
                pids.add(pid)

        hint = clean_port(p.get("port"))
        managed = bool(mpid and pid_alive(mpid))
        started = entry.get("started") if isinstance(entry, dict) else None
        running = bool(ports) or managed
        uptime = int(time.time() - started) if managed and started else 0
        cpu = round(sum(ps.get(x, {}).get("cpu", 0) for x in (tree | pids)), 1)
        mem = sum(ps.get(x, {}).get("rss", 0) for x in (tree | pids)) // 1024
        env = env_report(path) if path else {"issues": []}

        out.append({
            "id": p["id"],
            "name": p.get("name") or os.path.basename(path.rstrip("/")) or path,
            "path": path,
            "start": p.get("start") or "",
            "type": p.get("type") or "",
            "runtime": p.get("runtime"),
            "port": hint,
            "admin": p.get("admin") or "",
            "source": p.get("source") or "",
            "commit": p.get("commit") or "",
            "kind": p.get("kind") or "",
            "envBroken": runtime_broken(p),
            "running": running,
            "starting": running and not ports and 0 < uptime < 20,
            "managed": managed,
            "pids": sorted(pids),
            "managed_pids": sorted(tree),
            "ports": sorted(ports),
            "portUrls": {str(n): local_url(n) for n in sorted(ports)},
            "cpu": cpu,
            "mem": mem,
            "uptime": uptime,
            "env": env,
        })

    by_length = sorted(out, key=lambda x: len(x["path"]), reverse=True)

    project_paths = {x["path"] for x in out}
    group_cache = {}
    for x in out:
        parent = os.path.dirname(x["path"])
        if parent not in group_cache:
            group_cache[parent] = (parent not in project_paths and looks_like_project_dir(parent))
        x["group"] = os.path.basename(parent) if group_cache[parent] else ""
        if x["group"]:
            x["workspace_id"] = "w:" + parent
            x["workspace_name"] = x["group"]
            x["workspace_path"] = parent
        else:
            x["workspace_id"] = x["id"]
            x["workspace_name"] = x["name"]
            x["workspace_path"] = x["path"]

    overview = []
    for l in useful:
        cwd = cwds.get(l["pid"], "")
        owner = next((x["name"] for x in by_length if is_under(cwd, x["path"])), "")
        overview.append({"port": l["port"], "pid": l["pid"], "command": l["command"],
                         "stamp": ps.get(l["pid"], {}).get("stamp"),
                         "cwd": cwd, "project": owner})
    overview.sort(key=lambda x: (x["port"], x["pid"]))
    return {"projects": out, "listeners": overview, "logDir": LOGS_DIR}


def start_project(p):
    from .environment import wrap_command
    runtime = load_runtime()
    entry = runtime.get(p["id"]) if isinstance(runtime.get(p["id"]), dict) else {}
    mpid = entry.get("pid") if safety.owned(entry, p) else None
    if mpid and pid_alive(mpid):
        return {"ok": True, "message": "已在运行（PID %s）" % mpid}

    path = os.path.expanduser(p.get("path") or "")
    if not os.path.isdir(path):
        return {"ok": False, "message": "项目目录不存在：%s" % path}
    command = (p.get("start") or "").strip()
    if not command:
        return {"ok": False, "message": "请先在「编辑」中填写启动命令"}

    broken = runtime_broken(p)
    if broken:
        return {"ok": False, "message": broken}

    command, env_note = wrap_command(command, path)
    hint = clean_port(p.get("port"))
    if hint and port_open(hint):
        return {"ok": False, "message": "端口 %s 已被占用，请先停止占用进程" % hint}

    log_path = log_path_for(p)
    with open(log_path, "ab") as log_file:
        log_file.write(("\n===== %s 启动 %s =====\n" %
                        (time.strftime("%Y-%m-%d %H:%M:%S"), command)).encode("utf-8"))
        log_file.flush()
        proc = subprocess.Popen(
            ["/bin/zsh"] + shell_args() + [command],
            cwd=path, env=project_process_env(p),
            stdin=subprocess.DEVNULL, stdout=log_file, stderr=subprocess.STDOUT,
            start_new_session=True,
        )

    runtime[p["id"]] = safety.remember(proc, path, command)
    save_runtime(runtime)
    invalidate_ports_cache()
    message = "已启动（PID %s）" % proc.pid
    if env_note:
        message += "；" + env_note
    return {"ok": True, "message": message, "pid": proc.pid}


def stop_project(p):
    runtime = load_runtime()
    entry = runtime.get(p["id"]) if isinstance(runtime.get(p["id"]), dict) else {}
    if not safety.terminate(entry, p):
        return {"ok": False, "message": "无法确认托管进程身份或进程组仍在运行，已中止。请检查端口和进程。"}
    runtime.pop(p["id"], None)
    save_runtime(runtime)
    invalidate_ports_cache()
    return {"ok": True, "message": "已停止托管进程组"}


def kill_listener_process(pid, stamp=None, port=None):
    """结束单个监听端口的进程。"""
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return {"ok": False, "message": "无效的 PID"}
    me, parent = os.getpid(), os.getppid()
    if pid <= 1 or pid in (me, parent):
        return {"ok": False, "message": "不能结束本面板或系统进程"}
    targets = [l for l in list_listeners(force=True) if l["pid"] == pid]
    if not targets:
        return {"ok": False, "message": "进程 %d 已不在监听端口" % pid}
    if any(l["port"] == PORT for l in targets):
        return {"ok": False, "message": "不能结束本面板自身"}
    if not stamp or port not in {item["port"] for item in targets} or ps_table().get(pid, {}).get("stamp") != stamp:
        return {"ok": False, "message": "进程或监听端口已变化，请刷新后再试"}
    command = targets[0]["command"] or str(pid)
    try:
        os.kill(pid, signal.SIGTERM)
    except OSError as e:
        return {"ok": False, "message": "结束失败：%s" % e}
    deadline = time.time() + 3
    while time.time() < deadline and pid_alive(pid):
        time.sleep(0.2)
    invalidate_ports_cache()
    if pid_alive(pid):
        return {"ok": False, "message": "无法结束 %s（PID %d），进程未响应，未强制结束" % (command, pid)}
    return {"ok": True, "message": "已结束 %s（PID %d），释放端口 %s" % (
        command, pid, ", ".join(":%d" % l["port"] for l in targets))}


@safety.serialized(safety.project_lock)
def handle_project_action(payload):
    from .github import prepare_project
    p = project_by_id(payload.get("id"))
    if not p:
        return {"ok": False, "message": "项目不存在"}
    action = payload.get("action")
    try:
        if action == "start":
            return start_project(p)
        if action == "stop":
            return stop_project(p)
        if action == "restart":
            result = stop_project(p)
            if not result["ok"]:
                return result
            return start_project(p)
        if action == "prepare":
            return prepare_project(p)
    except Exception as exc:
        return {"ok": False, "message": str(exc)[:300]}
    return {"ok": False, "message": "未知操作：%s" % action}


@safety.serialized(safety.project_lock)
def handle_project_save(payload):
    from .environment import detect_admin_paths
    data = payload.get("project") or {}
    path = normalize_path(data.get("path"))
    if not path:
        return {"ok": False, "message": "请填写项目目录"}
    if not os.path.isdir(path):
        return {"ok": False, "message": "目录不存在：%s（请填写以 / 开头的完整路径）" % path}
    name = (data.get("name") or "").strip() or os.path.basename(path.rstrip("/")) or path
    start = (data.get("start") or "").strip()
    port = clean_port(data.get("port"))
    admin = normalize_admin(data.get("admin"))
    is_new = not data.get("id")
    if not admin and is_new:
        try:
            admins = detect_admin_paths(path)
            if admins:
                admin = admins[0]
        except Exception:
            pass

    projects = load_projects()
    pid = data.get("id")
    for old in projects:
        if old["id"] == pid:
            old.update({"name": name, "path": path, "start": start, "port": port,
                        "admin": admin})
            save_projects(projects)
            return {"ok": True, "message": "已保存", "id": pid}

    new = {"id": "p-" + uuid.uuid4().hex[:8], "name": name, "path": path,
           "start": start, "port": port, "admin": admin, "type": data.get("type") or ""}
    projects.append(new)
    save_projects(projects)
    return {"ok": True, "message": "已添加", "id": new["id"]}


@safety.serialized(safety.project_lock)
def handle_project_delete(payload):
    pid = payload.get("id")
    if not pid:
        return {"ok": False, "message": "缺少项目 ID"}
    projects = load_projects()
    keep = [p for p in projects if p["id"] != pid]
    if len(keep) == len(projects):
        return {"ok": False, "message": "项目不存在"}
    save_projects(keep)
    runtime = load_runtime()
    runtime.pop(pid, None)
    save_runtime(runtime)
    return {"ok": True, "message": "已删除（运行中的进程未终止）"}


def read_log(p, lines=160, previous=""):
    path = log_path_for(p)
    if not os.path.exists(path):
        return {"lines": [], "path": path}
    try:
        with open(path, "rb") as f:
            st = os.fstat(f.fileno())
            revision = f"{st.st_ino}-{st.st_size}-{st.st_mtime_ns}"
            if revision == previous:
                return {"unchanged": True, "revision": revision}
            f.seek(max(0, st.st_size - 65536))
            text = f.read().decode("utf-8", "replace")
        return {"lines": text.splitlines()[-lines:], "path": path, "revision": revision}
    except Exception as exc:
        return {"lines": ["日志读取失败：%s" % exc], "path": path}
