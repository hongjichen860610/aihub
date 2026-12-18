import json
import os
import re
import signal
import subprocess
import threading
import time
import uuid
from .analysis import (
    AI_PROMPT,
    call_ollama_text,
    mark_ai_services,
    ollama_model,
    parse_ai_result,
    project_evidence,
)
from .chat import call_claude, call_openclaw
from .cli import claude_call_config
from .core import ENV, HOME, LOGS_DIR, port_open, shell_args
from .environment import (
    _fnm_wrap,
    admin_reachable,
    detect_admin_paths,
    detect_project,
    env_report,
    fnm_retry_candidates,
    save_node_pref,
    wrap_command,
)
from .projects import (
    clean_port,
    collect_projects,
    invalidate_ports_cache,
    is_under,
    list_listeners,
    normalize_admin,
    normalize_path,
    pid_alive,
    pids_cwd,
    ps_table,
    read_log,
)
from .tools import (
    AI_TOOLS,
    all_ai_tools,
    call_custom_tool,
    call_http_model,
    custom_tool_status,
    http_tool_accounts,
)


def rules_analyze(path, verify=False):
    """不依赖 AI：按目录文件推断启动方式，可选试运行确认。"""
    try:
        info = detect_project(path, os.listdir(path))
    except OSError as exc:
        return {"ok": False, "message": "无法读取目录：%s" % exc}
    if not info or not info.get("start"):
        return {"ok": False, "message": "没有识别出可启动入口，请手动填写启动命令"}
    try:
        admins = detect_admin_paths(path)
    except Exception:
        admins = []
    service = {
        "name": os.path.basename(path.rstrip("/")) or path,
        "path": path,
        "start": info["start"],
        "port": info.get("port"),
        "type": info.get("type") or "",
        "admin": admins[0] if admins else "",
        "env": env_report(path),
        "reason": "按目录文件推断",
    }
    data = {"ok": True, "name": service["name"], "start": service["start"],
            "port": service["port"], "admin": service["admin"],
            "type": service["type"], "services": [service],
            "source": "规则识别"}
    if verify:
        auto_verify_services(data, path, "rules")
    return mark_ai_services(data)


def normalize_provider(payload):
    """统一 provider 取值：支持 http:<account>，自定义工具保持 custom:<id>。"""
    raw = str(payload.get("provider") or "auto").strip()
    account = str(payload.get("account") or "").strip()
    model = str(payload.get("model") or "").strip()
    low = raw.lower()
    if low.startswith("http:"):
        account = account or raw.split(":", 1)[1]
        return "http", account, model
    if raw.startswith("custom:"):
        return raw, account, model
    return low, account, model


def analyze_project_with_ai(payload):
    path = normalize_path(payload.get("path"))
    if not os.path.isdir(path):
        return {"ok": False, "message": "目录不存在：%s（请填写以 / 开头的完整路径）" % path}
    provider, account_id, model_id = normalize_provider(payload)
    if provider == "rules":
        return rules_analyze(path, payload.get("verify") is True)

    evidence = project_evidence(path)
    if not evidence:
        return {"ok": False, "message": "无法读取项目目录"}

    prompt = AI_PROMPT % evidence
    tools = {t["id"]: t for t in all_ai_tools()}
    avail = {k for k, t in tools.items() if t["available"]}
    http_accs = {a["account"]: a for a in http_tool_accounts()}

    if provider == "http":
        if account_id not in http_accs:
            return {"ok": False,
                    "message": "模型页里没有可用的兼容账号（需要启用、填好 Base URL、API Key 和模型）"}
    elif provider not in ("auto",) and provider not in avail:
        t = tools.get(provider) or {}
        return {"ok": False,
                "message": "未检测到 %s（%s）。%s，或改用「仅规则识别」" %
                           (t.get("label") or provider, t.get("detail") or "不可用",
                            t.get("hint") or "请检查安装")}
    errors = []

    def accept(data, source):
        data.update({"ok": True, "source": source})
        if payload.get("verify") is True:
            auto_verify_services(data, path, provider, account_id, model_id)
        return mark_ai_services(data)

    if provider in ("auto", "ollama") and "ollama" in avail:
        model = ollama_model()
        if not model:
            errors.append("Ollama 没有可用模型")
        else:
            try:
                data = parse_ai_result(call_ollama_text(model, prompt), path)
                if data:
                    return accept(data, "Ollama · " + model)
                errors.append("Ollama 返回无法解析")
            except Exception as exc:
                errors.append("Ollama：%s" % str(exc)[:120])

    if provider == "openclaw" and "openclaw" in avail:
        try:
            text, _, err = call_openclaw(prompt, "aihub-" + uuid.uuid4().hex[:8])
            if err:
                errors.append("OpenClaw：%s" % err[-120:])
            else:
                data = parse_ai_result(text, path)
                if data:
                    return accept(data, "OpenClaw")
                errors.append("OpenClaw 返回无法解析")
        except Exception as exc:
            errors.append("OpenClaw：%s" % str(exc)[:120])

    if provider in ("auto", "claude") and "claude" in avail:
        claude_model, claude_env = claude_call_config()
        try:
            text, _, err = call_claude(claude_model, prompt, "", claude_env)
            if err:
                errors.append("Claude：%s" % err[-120:])
            else:
                data = parse_ai_result(text, path)
                if data:
                    return accept(data, "Claude · " + (claude_model or "default"))
                errors.append("Claude 返回无法解析")
        except Exception as exc:
            errors.append("Claude：%s" % str(exc)[:120])

    if provider.startswith("custom:") and provider in avail:
        tool = tools[provider]
        text, err = call_custom_tool(tool, prompt, path)
        if err:
            errors.append("%s：%s" % (tool.get("label") or provider, err[-120:]))
        else:
            data = parse_ai_result(text, path)
            if data:
                return accept(data, tool.get("label") or provider)
            errors.append("%s 返回无法解析" % (tool.get("label") or provider))

    if provider == "http":
        text, source, err = call_http_model(account_id, model_id, prompt)
        if err:
            errors.append(err[-160:])
        else:
            data = parse_ai_result(text, path)
            if data:
                return accept(data, source)
            errors.append("兼容账号返回无法解析")

    # 自动模式在本地工具都失败时，再试一次自定义 CLI / 兼容账号
    if provider == "auto" and errors:
        for t in custom_tool_status():
            if not t["available"]:
                continue
            text, err = call_custom_tool(t, prompt, path)
            if not err:
                data = parse_ai_result(text, path)
                if data:
                    return accept(data, t.get("label") or t["id"])
        for acc in http_accs.values():
            text, source, err = call_http_model(acc["account"], "", prompt)
            if not err:
                data = parse_ai_result(text, path)
                if data:
                    return accept(data, source)

    if not errors:
        return {"ok": False,
                "message": "未检测到可用的 AI 工具，可改用「仅规则识别」（不需要安装 AI）"}
    return {"ok": False, "message": "AI 识别失败。" + "；".join(errors[-2:])}


# ---------------- 试运行验证 ----------------

VERIFY_TIMEOUT = 25
AUTO_VERIFY_TIMEOUT = 12
_VERIFY_LOCK = threading.Lock()


def tail_text_file(path, limit=65536):
    try:
        size = os.path.getsize(path)
        with open(path, "rb") as f:
            f.seek(max(0, size - limit))
            return f.read().decode("utf-8", "replace")
    except Exception:
        return ""


def _pid_exists(pid):
    """只判断进程是否存在，不回收僵尸进程（避免抢走 Popen 的退出码）。"""
    try:
        os.kill(int(pid), 0)
        return True
    except (TypeError, ValueError, OSError):
        return False


def _verify_once(path, command, timeout, log_path, env=None):
    """执行一次命令并观察端口，返回执行结果。"""
    started = time.time()
    with open(log_path, "ab") as log_file:
        log_file.write(("\n===== %s 试运行 %s =====\n" %
                        (time.strftime("%Y-%m-%d %H:%M:%S"), command)).encode("utf-8"))
        log_file.flush()
        proc = subprocess.Popen(
            ["/bin/zsh"] + shell_args() + [command],
            cwd=path, env=env or ENV,
            stdin=subprocess.DEVNULL, stdout=log_file, stderr=subprocess.STDOUT,
            start_new_session=True,
        )

    ports, exited, tree, code = set(), False, {proc.pid}, None
    deadline = time.time() + timeout
    while time.time() < deadline:
        code = proc.poll()
        if code is not None:
            exited = True
            break
        listeners = list_listeners(force=True)
        ps = ps_table()
        tree = {pid for pid, info in ps.items() if info["pgid"] == proc.pid}
        if _pid_exists(proc.pid):
            tree.add(proc.pid)
        ports = {l["port"] for l in listeners if l["pid"] in tree}
        if ports:
            break
        time.sleep(1.0)

    if proc.poll() is None:
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
        except OSError:
            pass
    for pid in tree:
        if pid_alive(pid):
            try:
                os.kill(pid, signal.SIGTERM)
            except OSError:
                pass
    wait_until = time.time() + 4
    while time.time() < wait_until and any(pid_alive(p) for p in tree):
        time.sleep(0.2)
    for pid in [p for p in tree if pid_alive(p)]:
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass
    invalidate_ports_cache()
    if code is None:
        code = proc.returncode
    return {"ports": sorted(ports), "exited": exited, "code": code,
            "elapsed": int(time.time() - started),
            "output": tail_text_file(log_path).splitlines()[-30:]}


def verify_start_command(payload, timeout=VERIFY_TIMEOUT):
    """实际执行一次启动命令，检测是否监听端口，然后自动停止。"""
    path = normalize_path(payload.get("path"))
    command = (payload.get("start") or "").strip()
    admin = normalize_admin(payload.get("admin"))
    if not os.path.isdir(path):
        return {"ok": False, "message": "目录不存在：%s" % path}
    if not command:
        return {"ok": False, "message": "请先填写启动命令"}
    env = env_report(path)
    effective, env_note = wrap_command(command, path)
    if not _VERIFY_LOCK.acquire(blocking=False):
        return {"ok": False, "busy": True, "message": "已有试运行在进行，请稍候"}

    try:
        hint = clean_port(payload.get("port"))
        if hint and port_open(hint):
            listeners = [l for l in list_listeners(force=True) if l["port"] == hint]
            cwds = pids_cwd([l["pid"] for l in listeners])
            if any(is_under(cwds.get(l["pid"], ""), path) for l in listeners):
                return {"ok": True, "verified": True, "ports": [hint], "elapsed": 0,
                        "adminOk": admin_reachable(hint, admin) if admin else None,
                        "message": "服务已在运行（端口 %s）" % hint, "log": [], "logPath": "",
                        "env": env, "command": effective}
            return {"ok": False, "message": "端口 %s 已被占用，可能已有实例在运行" % hint,
                    "env": env, "command": effective}

        os.makedirs(LOGS_DIR, exist_ok=True)
        log_path = os.path.join(LOGS_DIR, "verify-%s.log" % uuid.uuid4().hex[:8])
        res = _verify_once(path, effective, timeout, log_path)
        switched = ""

        # Node 版本与依赖 engines 不兼容时，自动换 fnm 已装的其他大版本重试一次
        if not res["ports"] and not (res["exited"] and res["code"] == 0):
            text = "\n".join(res["output"])
            if "EBADENGINE" in text or "Unsupported engine" in text:
                for version in fnm_retry_candidates(effective):
                    retry = _verify_once(
                        path, _fnm_wrap(effective, version), timeout, log_path)
                    if retry["ports"] or (retry["exited"] and retry["code"] == 0):
                        res, switched = retry, version
                        save_node_pref(path, version)
                        break

        elapsed, output = res["elapsed"], res["output"]
        ports = res["ports"]
        admin_ok = None
        if ports and admin:
            admin_ok = admin_reachable(ports[0], admin)
        if switched:
            note = "检测到 Node 版本不兼容，已用 fnm 切换到 Node %s 并重试，后续启动将自动使用该版本" % switched
            env_note = (env_note + "；" if env_note else "") + note

        if ports:
            message = "试运行成功，监听端口 %s（已自动停止）" % \
                      ", ".join(str(p) for p in ports)
            if admin and admin_ok is True:
                message += "；后台 %s 可访问" % admin
            elif admin and admin_ok is False:
                message += "；后台 %s 未验证通过" % admin
            if env_note:
                message += "；" + env_note
            return {"ok": True, "verified": True, "ports": ports, "elapsed": elapsed,
                    "adminOk": admin_ok, "message": message,
                    "log": output, "logPath": log_path, "env": env,
                    "command": res.get("command") or effective}
        if res["exited"] and res["code"] == 0:
            return {"ok": True, "verified": True, "ports": [], "elapsed": elapsed,
                    "message": "命令执行完成，未监听端口（已退出）" + ("；" + env_note if env_note else ""),
                    "log": output, "logPath": log_path, "env": env, "command": effective}
        engine_hint = ""
        if any("EBADENGINE" in ln or "Unsupported engine" in ln for ln in output):
            engine_hint = "；依赖要求的 Node 版本与本机不兼容，可安装对应 LTS（fnm install 24）后重试"
        if res["exited"]:
            return {"ok": False, "message": "启动失败，退出码 %s%s%s" %
                    (res["code"], engine_hint, ("；" + env_note) if env_note else ""),
                    "elapsed": elapsed, "log": output, "logPath": log_path,
                    "env": env, "command": effective}
        return {"ok": False, "elapsed": elapsed,
                "message": "%d 秒内未检测到监听端口（进程已停止）%s" % (timeout, engine_hint),
                "log": output, "logPath": log_path, "env": env, "command": effective}
    except Exception as exc:
        return {"ok": False, "message": "试运行失败：%s" % str(exc)[:200]}
    finally:
        _VERIFY_LOCK.release()


FIX_PROMPT = """下面的启动命令在本机实际执行失败。请根据目录信息和报错给出修正后的启动命令。
要求：
1. 只输出 JSON，不要 Markdown：{"fixes":[{"name":"api","start":"DATA_DIR=../data npm start","reason":"20字以内"}]}
2. start 必须是单行、在对应目录可直接执行的命令；无法修复就给空字符串。
3. 不要编造不存在的文件或依赖。

项目目录: %s

失败信息:
%s
"""


def call_ai_text(provider, prompt, account="", model=""):
    provider = (provider or "auto").lower()
    avail = {t["id"] for t in all_ai_tools() if t["available"]}
    if provider in ("auto", "ollama") and "ollama" in avail:
        model_name = ollama_model()
        if model_name:
            try:
                return call_ollama_text(model_name, prompt), "Ollama · " + model_name, ""
            except Exception as exc:
                if provider == "ollama":
                    return "", "", "Ollama：%s" % str(exc)[:120]
    if provider in ("auto", "claude") and "claude" in avail:
        claude_model, claude_env = claude_call_config()
        try:
            text, _, err = call_claude(claude_model, prompt, "", claude_env)
            if not err:
                return text, "Claude", ""
            if provider == "claude":
                return "", "", "Claude：%s" % err[-120:]
        except Exception as exc:
            if provider == "claude":
                return "", "", "Claude：%s" % str(exc)[:120]
    if provider == "openclaw" and "openclaw" in avail:
        try:
            text, _, err = call_openclaw(prompt, "aihub-" + uuid.uuid4().hex[:8])
            if not err:
                return text, "OpenClaw", ""
            return "", "", "OpenClaw：%s" % err[-120:]
        except Exception as exc:
            return "", "", "OpenClaw：%s" % str(exc)[:120]
    if provider.startswith("custom:"):
        tool = next((t for t in custom_tool_status() if t["id"] == provider), None)
        if not tool:
            return "", "", "自定义工具不存在：%s" % provider
        if not tool["available"]:
            return "", "", "%s 不可用（%s）" % (tool["label"], tool["detail"])
        text, err = call_custom_tool(tool, prompt, HOME)
        return (text, tool["label"], "") if not err else ("", "", err)
    if provider == "http":
        return call_http_model(account, model, prompt)
    if provider in ("ollama", "claude", "openclaw"):
        label = next((t["label"] for t in AI_TOOLS if t["id"] == provider), provider)
        return "", "", "未检测到可用的 %s" % label
    return "", "", "无可用 AI 后端"


def suggest_fix_commands(provider, failures, root, account="", model=""):
    if not failures:
        return {}
    blocks = []
    for f in failures[:3]:
        blocks.append("服务: %s\n目录: %s\n命令: %s\n报错:\n%s" %
                      (f["name"], f["path"], f["start"], f["error"][-700:]))
    text, _, _ = call_ai_text(provider, FIX_PROMPT % (root, "\n\n".join(blocks)), account, model)
    if not text:
        return {}
    m = re.search(r"\{[\s\S]*\}", text)
    if not m:
        return {}
    try:
        data = json.loads(m.group(0))
    except Exception:
        return {}
    fixes = {}
    for item in data.get("fixes") or []:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        raw = str(item.get("start") or "").strip()
        start = next((ln.strip() for ln in raw.splitlines() if ln.strip()), "")[:200]
        if name and start:
            fixes[name] = start
    return fixes


def auto_verify_services(data, root, provider, account="", model=""):
    """AI 识别后逐个试运行，成功则记录端口，失败则让 AI 给一版修正命令。"""
    services = (data.get("services") or [])[:3]
    failures = []
    for s in services:
        if not s.get("start"):
            continue
        res = verify_start_command({"path": s["path"], "start": s["start"], "port": s["port"],
                                    "admin": s.get("admin") or ""},
                                   timeout=AUTO_VERIFY_TIMEOUT)
        message = res.get("message") or "试运行失败"
        if res.get("env"):
            s["env"] = res["env"]
        if res.get("ok"):
            s["verified"] = True
            s["verifyMessage"] = message
            if res.get("ports"):
                s["port"] = res["ports"][0]
            if s.get("admin") and res.get("adminOk") is False:
                s["admin"] = ""
        elif res.get("busy"):
            s["verified"] = False
            s["verifySkipped"] = True
            s["verifyMessage"] = "已有试运行在进行，未自动验证"
        else:
            s["verified"] = False
            s["verifyMessage"] = message
            failures.append({"name": s["name"], "path": s["path"], "start": s["start"],
                             "error": "\n".join((res.get("log") or [])[-20:]) or message})

    if failures:
        fixes = suggest_fix_commands(provider, failures, root, account, model)
        for s in services:
            if s.get("verified") or not fixes.get(s["name"]):
                continue
            s["start"] = fixes[s["name"]]
            s["suggested"] = True
            s["verifyMessage"] = (s.get("verifyMessage") or "") + \
                "；已按报错给出建议命令，请点「试运行」确认"

    if services:
        first = services[0]
        data["name"] = first.get("name") or data.get("name")
        data["start"] = first.get("start") or data.get("start")
        data["port"] = first.get("port") or data.get("port")
        data["admin"] = first.get("admin") or ""
    return data


# ---------------- 诊断上下文 ----------------

DIAG_LOG_LINES = 80
DIAG_LOG_CHARS = 6000


def project_snapshot(pid):
    """取项目实时快照（运行状态、端口、进程、环境），供诊断面板使用。"""
    for x in collect_projects().get("projects") or []:
        if x.get("id") == pid:
            return x
    return None


def project_context_block(p):
    """把项目快照压成一段上下文，避免模型臆测启动方式、端口与依赖。"""
    issues = (p.get("env") or {}).get("issues") or []
    lines = [
        "[项目诊断上下文]",
        "名称: %s" % (p.get("name") or ""),
        "目录: %s" % (p.get("path") or ""),
        "启动命令: %s" % (p.get("start") or "未配置"),
        "技术类型: %s" % (p.get("type") or "未知"),
    ]
    status = "启动中" if p.get("starting") else ("运行中" if p.get("running") else "未运行")
    if p.get("running") and not p.get("managed"):
        status += "（不是由 AI Hub 启动的）"
    lines.append("状态: " + status)
    if p.get("ports"):
        lines.append("监听端口: " + ", ".join(str(n) for n in p["ports"]))
    elif p.get("port"):
        lines.append("配置端口: %s（当前未监听）" % p["port"])
    if p.get("pids"):
        lines.append("PID: " + ", ".join(str(n) for n in p["pids"]))
    if p.get("admin"):
        lines.append("后台路径: " + p["admin"])
    if issues:
        lines.append("环境问题: " + "；".join(issues[:6]))
    log = read_log(p, DIAG_LOG_LINES).get("lines") or []
    if log:
        lines += ["最近日志（末尾 %d 行）:" % len(log), "\n".join(log)[-DIAG_LOG_CHARS:]]
    lines += [
        "[/项目诊断上下文]",
        "回答规则：只依据上面的信息与该目录里能读到的文件判断；缺少信息时先读文件，"
        "不要编造启动命令、端口或依赖。",
    ]
    return "\n".join(lines)


# ---------------- HTTP ----------------
