from . import safety
from urllib.error import HTTPError
from urllib.request import Request
from urllib.request import urlopen
import json
import os
import shlex
import shutil
import subprocess
import threading
import time
import uuid
from .analysis import AI_TIMEOUT, ollama_model
from .cli import clis_payload
from .core import AI_TOOLS_FILE, ENV, ENV_FILE, HOME, port_open, shell_args
from .environment import (
    _ENV_REQ_CACHE,
    _LOCAL_VER_CACHE,
    env_report,
    fnm_versions,
    load_env_prefs,
    local_versions,
)
from .github import _GH_JOBS, _GH_JOBS_LOCK, _job_log, _job_new
from .models import get_secret, load_models
from .projects import normalize_path
from .storage import load_json_file, write_json_file


# ---------------- AI 工具探测 ----------------

AI_TOOLS = [
    {"id": "ollama", "label": "Ollama", "kind": "http", "files": False,
     "hint": "启动 Ollama 服务后可用"},
    {"id": "claude", "label": "Claude Code", "kind": "cli", "files": True,
     "hint": "安装并登录 claude CLI 后可用"},
    {"id": "openclaw", "label": "OpenClaw", "kind": "cli", "files": True,
     "hint": "安装 OpenClaw 后可用"},
]

CUSTOM_TOOL_TIMEOUT = 300


def load_custom_tools():
    """读取用户添加的 CLI 工具；只保留结构完整的条目。"""
    data = load_json_file(AI_TOOLS_FILE, {})
    items = data if isinstance(data, list) else (data.get("custom") or [])
    out = []
    for t in items:
        if not isinstance(t, dict):
            continue
        tid = str(t.get("id") or "").strip()
        command = str(t.get("command") or "").strip()
        if not tid or not command:
            continue
        try:
            timeout = int(t.get("timeout") or CUSTOM_TOOL_TIMEOUT)
        except (TypeError, ValueError):
            timeout = CUSTOM_TOOL_TIMEOUT
        out.append({
            "id": tid,
            "label": str(t.get("label") or tid).strip(),
            "command": command,
            "input": "stdin" if t.get("input") == "stdin" else "arg",
            "timeout": max(10, min(1800, timeout)),
            "enabled": t.get("enabled") is not False,
        })
    return out


def save_custom_tools(tools):
    write_json_file(AI_TOOLS_FILE, {"custom": tools})


def _command_program(command):
    try:
        parts = shlex.split(command)
    except ValueError:
        return ""
    return parts[0] if parts else ""


def custom_tool_status():
    """探测自定义 CLI 是否可执行（只看命令首段是否存在）。"""
    tools = []
    for t in load_custom_tools():
        entry = dict(t)
        entry["kind"] = "custom"
        entry["files"] = False
        entry["id"] = "custom:" + t["id"]
        entry["tool_id"] = t["id"]
        entry["hint"] = "在「工具」页检查命令模板"
        program = _command_program(t["command"])
        path = shutil.which(program) if program else None
        if not t["enabled"]:
            entry["available"] = False
            entry["detail"] = "已停用"
        elif path:
            entry["available"] = True
            entry["detail"] = path
        else:
            entry["available"] = False
            entry["detail"] = "未找到命令：%s" % (program or "（模板为空）")
        tools.append(entry)
    return tools


def ai_tool_status():
    """探测本机可用的 AI 工具；只读检查，不发起模型请求。"""
    tools = []
    for t in AI_TOOLS:
        entry = dict(t)
        if t["kind"] == "cli":
            path = shutil.which(t["id"])
            entry["available"] = bool(path)
            entry["detail"] = path or "未安装"
        else:
            entry["available"] = port_open(11434)
            if entry["available"]:
                model = ollama_model()
                entry["detail"] = "运行中 · %s" % model if model else "运行中"
            else:
                entry["detail"] = "未启动"
        tools.append(entry)
    return tools


def all_ai_tools():
    """内置工具 + 自定义 CLI，供识别/诊断共用。"""
    return ai_tool_status() + custom_tool_status()


def _tool_path(cmd, *extras):
    """在 PATH 中找命令，找不到时再查常见安装路径（只读探测）。"""
    p = shutil.which(cmd, path=ENV.get("PATH"))
    if p:
        return p
    for e in extras:
        full = os.path.expanduser(e)
        if os.path.isfile(full) or os.path.islink(full):
            return full
    return ""


def env_tools_payload():
    """探测本机版本管理工具与运行时版本，供「工具」页一目了然展示。"""
    manager_defs = (
        ("fnm", "fnm", "Node 版本管理", ("~/.fnm/bin/fnm",)),
        ("corepack", "corepack", "Node 包管理器版本锁定", ()),
        ("sdk", "SDKMAN!", "Java / 多语言版本管理", ("~/.sdkman/bin/sdk",)),
        ("jenv", "jenv", "JDK 切换", ("~/.jenv/bin/jenv",)),
        ("goenv", "goenv", "Go 版本管理", ("~/.goenv/bin/goenv",)),
        ("rustup", "rustup", "Rust 工具链管理", ("~/.cargo/bin/rustup",)),
        ("pyenv", "pyenv", "Python 版本管理", ("~/.pyenv/bin/pyenv",)),
    )
    managers = []
    for key, label, desc, extras in manager_defs:
        path = _tool_path(key, *extras)
        entry = {"id": key, "label": label, "desc": desc,
                 "available": bool(path), "detail": path or "未安装", "versions": []}
        if key == "fnm" and path:
            try:
                entry["versions"] = fnm_versions()
            except Exception:
                pass
        managers.append(entry)

    local = local_versions()
    runtime_defs = (
        ("node", "Node.js", "node"),
        ("java", "JDK", "java"),
        ("go", "Go", "go"),
        ("rustc", "Rust", "rustc"),
        ("python3", "Python", "python3"),
    )
    runtimes = [{"id": key, "label": label, "version": local.get(local_key) or ""}
                for key, label, local_key in runtime_defs]
    return {"managers": managers, "runtimes": runtimes}


def handle_env_detect(payload):
    """检测指定项目的环境要求、本机版本与可用管理工具。"""
    path = normalize_path(payload.get("path"))
    if not path or not os.path.isdir(path):
        return {"ok": False, "message": "目录不存在：%s" % path}
    report = env_report(path)
    info = env_tools_payload()
    return {"ok": True, "path": path,
            "requirements": report["requirements"],
            "current": report["current"],
            "issues": report["issues"],
            "fixes": report.get("fixes") or [],
            "managers": info["managers"]}


@safety.serialized(safety.config_lock)
def handle_env_ignore(payload):
    """忽略/恢复某项目的环境提示（写入 envs.json 的 _envIgnored 列表）。"""
    path = normalize_path(payload.get("path"))
    if not path or not os.path.isdir(path):
        return {"ok": False, "message": "目录不存在：%s" % path}
    ignored = bool(payload.get("ignored", True))
    prefs = load_env_prefs()
    key = os.path.realpath(path)
    lst = prefs.get("_envIgnored")
    lst = list(lst) if isinstance(lst, list) else []
    if ignored and key not in lst:
        lst.append(key)
    elif not ignored and key in lst:
        lst.remove(key)
    prefs["_envIgnored"] = lst
    write_json_file(ENV_FILE, prefs)
    return {"ok": True, "ignored": ignored,
            "message": "已忽略该项目的环境提示" if ignored else "已恢复环境提示"}


def env_ignored(path):
    key = os.path.realpath(normalize_path(path) or "")
    lst = load_env_prefs().get("_envIgnored")
    return bool(key and isinstance(lst, list) and key in lst)


@safety.serialized(safety.config_lock)
def handle_env_switch(payload):
    """为项目绑定某个运行时版本，写入 envs.json（按 realpath 键控，不改全局环境）。"""
    path = normalize_path(payload.get("path"))
    kind = str(payload.get("kind") or "").strip()
    version = str(payload.get("version") or "").strip()
    if not path or not os.path.isdir(path):
        return {"ok": False, "message": "目录不存在：%s" % path}
    if kind not in ("node", "java", "go", "rust", "python"):
        return {"ok": False, "message": "不支持的环境类型：%s" % kind}
    if not version:
        return {"ok": False, "message": "请指定版本"}
    prefs = load_env_prefs()
    key = os.path.realpath(path)
    entry = prefs.get(key) if isinstance(prefs.get(key), dict) else {}
    entry[kind] = version
    provider = str(payload.get("provider") or "").strip()
    if provider:
        entry["provider"] = provider
    toolchain = str(payload.get("toolchainPath") or "").strip()
    if toolchain:
        entry[kind + "Path"] = toolchain
    entry["updatedAt"] = int(time.time())
    prefs[key] = entry
    write_json_file(ENV_FILE, prefs)
    _ENV_REQ_CACHE.pop(path, None)
    return {"ok": True, "message": "已为该项目绑定 %s %s" % (kind, version),
            "binding": {kind: version}}


def _install_init_prefix(provider):
    """为安装命令加版本管理器的初始化（登录 shell 未加载时也能用）。"""
    inits = {
        "sdkman": 'source "$HOME/.sdkman/bin/sdkman-init.sh" 2>/dev/null || true; ',
        "jenv": 'export PATH="$HOME/.jenv/bin:$PATH" 2>/dev/null || true; ',
        "fnm": 'eval "$(fnm env --shell bash)" 2>/dev/null || true; ',
        "pyenv": 'eval "$(pyenv init -)" 2>/dev/null || true; ',
        "goenv": 'eval "$(goenv init -)" 2>/dev/null || true; ',
        "rustup": 'export PATH="$HOME/.cargo/bin:$PATH"; ',
        "corepack": '',
    }
    return inits.get(provider or "", "")


def handle_env_auto_install(payload):
    """自动安装环境工具：只接受服务端生成的选项，绝不执行前端传入的任意命令。"""
    path = normalize_path(payload.get("path"))
    kind = str(payload.get("kind") or "").strip()
    tool = str(payload.get("tool") or "").strip()
    if not path or not os.path.isdir(path):
        return {"ok": False, "message": "目录不存在：%s" % path}

    # 从服务端当前检测结果里按 kind + tool 找回命令，防止命令注入
    fixes = env_report(path).get("fixes") or []
    fix = next((f for f in fixes if f.get("kind") == kind), None)
    if not fix:
        return {"ok": False, "message": "该项目当前没有需要安装的 %s 环境" % kind}
    opt = next((o for o in fix.get("options") or [] if o.get("tool") == tool), None)
    if not opt or not opt.get("command"):
        return {"ok": False, "message": "无效的安装方式：%s" % tool}

    # 防重：同一项目同一 kind 的安装任务在跑就不重复建
    with _GH_JOBS_LOCK:
        for j in _GH_JOBS.values():
            if j.get("status") == "running" and j.get("kind") == "env-install" \
                    and j.get("_path") == os.path.realpath(path) and j.get("_kind") == kind:
                return {"ok": False, "message": "该项目正在安装 %s，请稍候" % kind}

    version = str(fix.get("version") or "")
    provider = str(opt.get("provider") or "")
    command = _install_init_prefix(provider) + opt["command"]
    job = _job_new("env-install", "安装 %s %s（%s）" % (fix.get("label") or kind, version, tool))
    job["_path"] = os.path.realpath(path)
    job["_kind"] = kind
    threading.Thread(target=_run_env_auto_install,
                     args=(job, path, kind, version, provider, command, tool),
                     daemon=True).start()
    return {"ok": True, "job": job["id"],
            "message": "正在安装 %s %s…" % (fix.get("label") or kind, version)}


def _run_env_auto_install(job, path, kind, version, provider, command, tool):
    try:
        job["step"] = "安装 %s %s" % (kind, version)
        _job_log(job, "$ " + command)
        proc = subprocess.Popen(
            ["/bin/zsh"] + shell_args() + [command],
            cwd=path, env=ENV, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, errors="replace", start_new_session=True)
        assert proc.stdout is not None
        for line in proc.stdout:
            line = line.rstrip()
            if line:
                _job_log(job, line)
        code = proc.wait(timeout=1800)
        if code != 0:
            raise RuntimeError("安装命令退出码 %s" % code)

        # 安装成功：自动写入项目级绑定（provider 决定后续如何解析路径）
        job["step"] = "写入项目绑定"
        with safety.config_lock:
            prefs = load_env_prefs()
            key = os.path.realpath(path)
            entry = prefs.get(key) if isinstance(prefs.get(key), dict) else {}
            entry[kind] = version
            if provider:
                entry["provider"] = provider
            entry["updatedAt"] = int(time.time())
            prefs[key] = entry
            write_json_file(ENV_FILE, prefs)
        _ENV_REQ_CACHE.pop(path, None)
        _LOCAL_VER_CACHE["at"] = 0.0  # 让下次检测读到新装的版本

        job["result"] = {"message": "已安装并绑定 %s %s（%s）" % (kind, version, tool),
                         "provider": provider}
        job["step"] = "完成"
        job["status"] = "done"
        _job_log(job, "完成：已安装并绑定 %s %s" % (kind, version))
    except Exception as exc:
        job["message"] = str(exc)[:300]
        job["step"] = "失败"
        job["status"] = "error"
        _job_log(job, "安装失败：" + job["message"])


def http_tool_accounts():
    """模型页里可直接用于对话的 OpenAI / Anthropic 兼容账号（已启用、有密钥、有模型）。"""
    out = []
    for a in load_models():
        if a.get("enabled") is False:
            continue
        base = str(a.get("base_url") or "").strip().rstrip("/")
        if not base or not get_secret(a.get("key_ref")):
            continue
        models = []
        for m in a.get("models") or []:
            if not isinstance(m, dict):
                continue
            mid = str(m.get("model_id") or m.get("name") or "").strip()
            if mid:
                models.append({"name": str(m.get("name") or mid).strip(), "model_id": mid})
        if not models:
            continue
        out.append({
            "account": a["id"],
            "vendor": a.get("vendor") or "未命名平台",
            "protocol": "anthropic" if a.get("protocol") == "anthropic" else "openai",
            "models": models,
        })
    return out


def ai_tools_payload():
    tools = all_ai_tools()
    return {
        "tools": tools,
        "available": [t["id"] for t in tools if t["available"]],
        "http": http_tool_accounts(),
        "clis": clis_payload().get("clis") or [],
    }


# ---------------- 自定义 CLI 工具 ----------------

def call_custom_tool(tool, prompt, cwd=None):
    """按命令模板执行自定义 CLI，返回 (文本, 错误)。

    arg 模式：模板里必须有一个独立的 {prompt} token，原样替换成提示词；
    stdin 模式：提示词从标准输入写入。全程不经过 shell。
    """
    try:
        parts = shlex.split(tool.get("command") or "")
    except ValueError as exc:
        return "", "命令模板无法解析：%s" % exc
    if not parts:
        return "", "命令模板为空"
    data = None
    if tool.get("input") == "stdin":
        data = prompt.encode("utf-8")
    else:
        if "{prompt}" not in parts:
            return "", "命令模板里需要一个独立的 {prompt} 占位符"
        parts = [prompt if p == "{prompt}" else p for p in parts]
    try:
        proc = subprocess.run(parts, input=data, capture_output=True, timeout=tool.get("timeout") or CUSTOM_TOOL_TIMEOUT,
                              env=ENV, cwd=cwd or HOME)
    except subprocess.TimeoutExpired:
        return "", "%s 执行超时" % tool.get("label", "工具")
    except FileNotFoundError:
        return "", "未找到命令：%s" % parts[0]
    except Exception as exc:
        return "", str(exc)[:200]
    out = (proc.stdout or b"").decode("utf-8", "replace").strip()
    err = (proc.stderr or b"").decode("utf-8", "replace").strip()
    if proc.returncode != 0 and not out:
        return "", (err or "退出码 %s" % proc.returncode)[-400:]
    return out, ""


def call_http_model(account_id, model, prompt, system="", messages=None, timeout=AI_TIMEOUT):
    """直接调用模型页里的兼容账号，返回 (文本, 来源, 错误)。"""
    acc = next((a for a in load_models() if a["id"] == account_id), None)
    if not acc:
        return "", "", "模型账号不存在：%s" % account_id
    vendor = acc.get("vendor") or "兼容账号"
    if acc.get("enabled") is False:
        return "", "", "%s 已停用" % vendor
    base = str(acc.get("base_url") or "").strip().rstrip("/")
    key = get_secret(acc.get("key_ref"))
    if not base or not key:
        return "", "", "%s 缺少 Base URL 或 API Key" % vendor
    protocol = "anthropic" if acc.get("protocol") == "anthropic" else "openai"
    if not model:
        first = next((str(m.get("model_id") or m.get("name") or "").strip()
                      for m in acc.get("models") or [] if isinstance(m, dict)), "")
        model = first
    if not model:
        return "", "", "%s 还没有配置模型" % vendor

    msgs = list(messages or [])
    if system:
        msgs.insert(0, {"role": "system", "content": system})
    if not msgs:
        msgs.append({"role": "user", "content": prompt})
    elif prompt and all(m.get("role") != "user" for m in msgs):
        msgs.append({"role": "user", "content": prompt})

    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    if protocol == "anthropic":
        headers.update({"x-api-key": key, "anthropic-version": "2023-06-01"})
        sys_parts = [m["content"] for m in msgs if m.get("role") == "system"]
        body = {
            "model": model,
            "max_tokens": 2048,
            "messages": [m for m in msgs if m.get("role") != "system"],
        }
        if sys_parts:
            body["system"] = "\n\n".join(sys_parts)
        url = base + ("/messages" if base.endswith("/v1") else "/v1/messages")
    else:
        headers["Authorization"] = "Bearer " + key
        body = {"model": model, "messages": msgs, "temperature": 0, "stream": False}
        url = base + ("/chat/completions" if base.endswith("/v1") else "/v1/chat/completions")

    try:
        req = Request(url, data=json.dumps(body).encode("utf-8"), headers=headers)
        with urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8", "replace"))
    except HTTPError as exc:
        try:
            detail = exc.read().decode("utf-8", "replace")[:200]
        except Exception:
            detail = ""
        return "", "", "%s 返回 HTTP %d %s" % (vendor, exc.code, detail)
    except Exception as exc:
        return "", "", "%s 无法连接：%s" % (vendor, str(exc)[:160])

    text = ""
    if protocol == "anthropic":
        blocks = data.get("content") if isinstance(data, dict) else None
        if isinstance(blocks, list):
            text = "\n".join(b.get("text") or "" for b in blocks if isinstance(b, dict))
    else:
        choices = data.get("choices") if isinstance(data, dict) else None
        if isinstance(choices, list) and choices:
            message = choices[0].get("message") or {}
            text = message.get("content") or ""
            if isinstance(text, list):
                text = "\n".join(b.get("text") or "" for b in text if isinstance(b, dict))
    text = (text or "").strip()
    if not text:
        return "", "", "%s 没有返回内容" % vendor
    return text, "%s · %s" % (vendor, model), ""


@safety.serialized(safety.config_lock)
def handle_tool_save(payload):
    """新增或修改自定义 CLI 工具。"""
    tools = load_custom_tools()
    tid = str(payload.get("id") or "").strip()
    label = str(payload.get("label") or "").strip()
    command = str(payload.get("command") or "").strip()
    mode = "stdin" if payload.get("input") == "stdin" else "arg"
    try:
        timeout = int(payload.get("timeout") or CUSTOM_TOOL_TIMEOUT)
    except (TypeError, ValueError):
        timeout = CUSTOM_TOOL_TIMEOUT
    timeout = max(10, min(1800, timeout))

    if not command:
        return {"ok": False, "message": "请填写命令模板"}
    try:
        parts = shlex.split(command)
    except ValueError as exc:
        return {"ok": False, "message": "命令模板无法解析：%s" % exc}
    if not parts:
        return {"ok": False, "message": "命令模板为空"}
    if mode == "arg" and "{prompt}" not in parts:
        return {"ok": False,
                "message": "arg 模式需要在命令里加一个独立的 {prompt}，例如：codex exec \"{prompt}\""}
    if not shutil.which(parts[0]):
        return {"ok": False, "message": "本机找不到命令 %s，请先安装或填写绝对路径" % parts[0]}

    entry = {
        "id": tid or ("t" + uuid.uuid4().hex[:8]),
        "label": label or parts[0],
        "command": command,
        "input": mode,
        "timeout": timeout,
        "enabled": payload.get("enabled") is not False,
    }
    if tid:
        idx = next((i for i, t in enumerate(tools) if t["id"] == tid), -1)
        if idx < 0:
            return {"ok": False, "message": "工具不存在：%s" % tid}
        tools[idx] = entry
    else:
        tools.append(entry)
    save_custom_tools(tools)
    return {"ok": True, "tool": entry, "message": "已保存 %s" % entry["label"]}


@safety.serialized(safety.config_lock)
def handle_tool_delete(payload):
    tid = str(payload.get("id") or "").strip()
    tools = load_custom_tools()
    left = [t for t in tools if t["id"] != tid]
    if len(left) == len(tools):
        return {"ok": False, "message": "工具不存在：%s" % tid}
    save_custom_tools(left)
    return {"ok": True, "message": "已删除"}


def handle_tool_test(payload):
    """用一句最小提示实际跑一次，确认命令模板可用。"""
    tid = str(payload.get("id") or "").strip()
    tool = next((t for t in load_custom_tools() if t["id"] == tid), None)
    if not tool:
        return {"ok": False, "message": "工具不存在：%s" % tid}
    if not tool["enabled"]:
        return {"ok": False, "message": "%s 已停用" % tool["label"]}
    started = time.time()
    text, err = call_custom_tool(tool, "只回复 OK", HOME)
    elapsed = int((time.time() - started) * 1000)
    if err:
        return {"ok": False, "message": err, "latency": elapsed}
    return {"ok": True, "latency": elapsed,
            "output": text[-500:], "message": "命令可用，耗时 %dms" % elapsed}
