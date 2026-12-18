from . import safety
import json
import os
import re
import shlex
import shutil
import subprocess
import threading
import time
from .core import (
    CLAUDE_SETTINGS_FILE,
    CLIS_FILE,
    CLI_BACKUP_DIR,
    DEFAULT_MODELS,
    ENV,
    HOME,
    KEYCHAIN_ACCOUNT,
    run_cmd,
)
from .models import anthropic_base, claude_models_payload, get_secret, load_models
from .storage import load_json_file, write_json_file


# ---------------- CLI 模型绑定（Claude Code） ----------------
# 全局唯一绑定：切换时写入 ~/.claude/settings.json，同时供 AI Hub 内部调用复用。

CLAUDE_ENV_KEYS = ("ANTHROPIC_BASE_URL", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_API_KEY",
                   "ANTHROPIC_MODEL", "ANTHROPIC_SMALL_FAST_MODEL")
CLAUDE_SHELL_FILES = (".zshrc", ".zprofile", ".zshenv",
                      ".bashrc", ".bash_profile", ".profile")
CLI_LOCK = threading.RLock()
_CLAUDE_VERSION = {"at": 0.0, "value": ""}
_CLAUDE_MODELS = {"at": 0.0, "value": []}


def load_cli_state():
    data = load_json_file(CLIS_FILE, {})
    return data if isinstance(data, dict) else {}


def save_cli_state(state):
    write_json_file(CLIS_FILE, state)
    try:
        os.chmod(CLIS_FILE, 0o600)
    except OSError:
        pass


def external_management():
    return load_cli_state().get("claude_management", "aihub") != "aihub"


@safety.serialized(CLI_LOCK)
def set_management(payload):
    mode = payload.get("mode")
    if mode not in ("external", "aihub"):
        return {"ok": False, "message": "未知管理模式"}
    state = load_cli_state()
    state["claude_management"] = mode
    save_cli_state(state)
    return {"ok": True, "external": mode == "external"}


def claude_binding():
    """当前生效的 Claude Code 绑定，未绑定返回 None。"""
    if external_management():
        return None
    entry = load_cli_state().get("claude")
    active = entry.get("active") if isinstance(entry, dict) else None
    if not isinstance(active, dict):
        return None
    if not str(active.get("account") or "").strip() or not str(active.get("model") or "").strip():
        return None
    return active


def claude_binding_env(binding=None):
    """把绑定转成 claude 进程环境变量与模型，返回 (env, model, error)。"""
    binding = binding or claude_binding()
    if not binding:
        return None, "", ""
    acc = next((a for a in load_models() if a.get("id") == binding.get("account")), None)
    if not acc:
        return None, "", "绑定的模型账号不存在：%s" % binding.get("account")
    vendor = acc.get("vendor") or binding.get("account")
    if acc.get("enabled") is False:
        return None, "", "%s 已停用" % vendor
    base = anthropic_base(acc)
    if not base:
        return None, "", "%s 不支持 Anthropic 协议，无法用于 Claude Code" % vendor
    key = get_secret(acc.get("key_ref"))
    if not key:
        return None, "", "%s 未配置 API Key" % vendor
    model = str(binding.get("model") or "").strip()
    env = {"ANTHROPIC_BASE_URL": base, "ANTHROPIC_AUTH_TOKEN": key, "ANTHROPIC_API_KEY": key}
    if model:
        env["ANTHROPIC_MODEL"] = model
        env["ANTHROPIC_SMALL_FAST_MODEL"] = model
    return env, model, ""


def claude_call_config():
    """AI Hub 内部调用 claude 时的模型与环境：优先全局绑定。"""
    binding = claude_binding()
    if not binding:
        return DEFAULT_MODELS.get("claude", ""), None
    env, model, err = claude_binding_env(binding)
    if err:
        return str(binding.get("model") or ""), None
    return model, env


def _read_claude_settings():
    """读取设置文件，返回 (dict 或 None, 错误)。文件不存在时视为空配置。"""
    try:
        with open(CLAUDE_SETTINGS_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        return None, ""
    except Exception as exc:
        return None, "无法解析 %s：%s" % (CLAUDE_SETTINGS_FILE, str(exc)[:160])
    if not isinstance(data, dict):
        return None, "%s 不是 JSON 对象，已停止写入" % CLAUDE_SETTINGS_FILE
    return data, ""


def _write_claude_settings(data):
    os.makedirs(os.path.dirname(CLAUDE_SETTINGS_FILE), exist_ok=True)
    tmp = CLAUDE_SETTINGS_FILE + ".aihub.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write("\n")
    os.chmod(tmp, 0o600)   # 明文密钥只允许当前用户读取
    os.replace(tmp, CLAUDE_SETTINGS_FILE)


def claude_settings_drift():
    """对比配置文件里的托管键与最后写入值，判断绑定是否仍然生效。"""
    entry = load_cli_state().get("claude")
    entry = entry if isinstance(entry, dict) else {}
    result = {"path": CLAUDE_SETTINGS_FILE, "state": "unbound", "keys": [], "detail": ""}
    if not isinstance(entry.get("active"), dict):
        return result
    data, err = _read_claude_settings()
    if err:
        result.update({"state": "invalid", "detail": err})
        return result
    if data is None:
        result.update({"state": "missing", "detail": "配置文件不存在，绑定未落地"})
        return result
    applied = entry.get("applied") if isinstance(entry.get("applied"), dict) else {}
    env = data.get("env") if isinstance(data.get("env"), dict) else {}
    diffs = [k for k in ("ANTHROPIC_BASE_URL", "ANTHROPIC_MODEL", "ANTHROPIC_SMALL_FAST_MODEL")
             if str(env.get(k) or "") != str(applied.get(k) or "")]
    if applied.get("apiKeyHelper") and str(data.get("apiKeyHelper") or "") != str(applied.get("apiKeyHelper")):
        diffs.append("apiKeyHelper")
    if diffs:
        result.update({"state": "drift", "keys": diffs,
                       "detail": "配置被外部修改：" + "、".join(diffs)})
    else:
        result["state"] = "synced"
    return result


def claude_shell_conflicts():
    """检查 shell 启动文件里是否 export 了会覆盖配置文件的变量。"""
    from .environment import read_text
    hits = []
    pattern = re.compile(r"^\s*(?:export\s+)?(ANTHROPIC_(?:BASE_URL|AUTH_TOKEN|API_KEY|MODEL))\s*=", re.M)
    for name in CLAUDE_SHELL_FILES:
        path = os.path.join(HOME, name)
        text = read_text(path, 60000)
        if not text:
            continue
        keys = sorted(set(m.group(1) for m in pattern.finditer(text)))
        if keys:
            hits.append({"file": path, "keys": keys})
    return hits


def claude_version():
    now = time.time()
    if now - _CLAUDE_VERSION["at"] < 60:
        return _CLAUDE_VERSION["value"]
    value = ""
    try:
        code, out, _ = run_cmd(["claude", "--version"], timeout=8)
        if code == 0:
            value = (out.splitlines() or [""])[0][:80]
    except Exception:
        value = ""
    _CLAUDE_VERSION.update({"at": now, "value": value})
    return value


def _claude_binding_models():
    """给绑定下拉用的模型列表，短缓存避免每次轮询都读钥匙串。"""
    now = time.time()
    if now - _CLAUDE_MODELS["at"] < 30:
        return _CLAUDE_MODELS["value"]
    models = claude_models_payload().get("models") or []
    _CLAUDE_MODELS.update({"at": now, "value": models})
    return models


@safety.serialized(CLI_LOCK)
def apply_claude_binding(account_id, model, key_mode="helper"):
    """把全局绑定写入 ~/.claude/settings.json，首次写入前自动备份。"""
    if external_management():
        return {"ok": False, "message": "Claude Code 由外部管理，已禁止修改全局配置"}
    account_id = str(account_id or "").strip()
    model = str(model or "").strip()
    key_mode = "helper" if key_mode == "helper" else "plain"
    acc = next((a for a in load_models() if a.get("id") == account_id), None)
    if not acc:
        return {"ok": False, "message": "模型账号不存在：%s" % account_id}
    vendor = acc.get("vendor") or account_id
    if acc.get("enabled") is False:
        return {"ok": False, "message": "%s 已停用" % vendor}
    base = anthropic_base(acc)
    if not base:
        return {"ok": False, "message": "%s 不支持 Anthropic 协议，无法用于 Claude Code" % vendor}
    key = get_secret(acc.get("key_ref"))
    if not key:
        return {"ok": False, "message": "%s 未配置 API Key" % vendor}
    if not model:
        return {"ok": False, "message": "请选择要绑定的模型"}
    valid = [str(m.get("model_id") or m.get("name") or "").strip()
             for m in acc.get("models") or [] if isinstance(m, dict)]
    if valid and model not in valid:
        return {"ok": False,
                "message": "模型 %s 不在 %s 的模型列表里，可先在「模型」页拉取模型列表" % (model, vendor)}

    helper = ""
    if key_mode == "helper" and acc.get("key_ref"):
        helper = "security find-generic-password -a %s -s %s -w 2>/dev/null" % (
            shlex.quote(KEYCHAIN_ACCOUNT), shlex.quote(str(acc["key_ref"])))
    if key_mode == "helper" and not helper:
        key_mode = "plain"

    with CLI_LOCK:
        data, err = _read_claude_settings()
        if err:
            return {"ok": False, "message": err}
        existed = os.path.exists(CLAUDE_SETTINGS_FILE)
        data = data or {}
        state = load_cli_state()
        entry = state.get("claude") if isinstance(state.get("claude"), dict) else {}
        if not isinstance(entry.get("backup"), dict):
            # 深拷贝：后面会就地修改 data，避免备份跟着被改
            original = json.loads(json.dumps(data)) if existed else None
            entry["backup"] = {
                "file": CLAUDE_SETTINGS_FILE,
                "existed": existed,
                "content": original,
                "at": int(time.time()),
            }
            try:
                os.makedirs(CLI_BACKUP_DIR, exist_ok=True)
                os.chmod(CLI_BACKUP_DIR, 0o700)
                backup_file = os.path.join(
                    CLI_BACKUP_DIR, "claude-settings-%s.json" % time.strftime("%Y%m%d-%H%M%S"))
                with open(backup_file, "w", encoding="utf-8") as f:
                    json.dump({"existed": existed, "content": original},
                              f, ensure_ascii=False, indent=2)
                os.chmod(backup_file, 0o600)
                entry["backup"]["path"] = backup_file
            except OSError:
                pass

        env = data.get("env") if isinstance(data.get("env"), dict) else {}
        env = dict(env)
        env["ANTHROPIC_BASE_URL"] = base
        env["ANTHROPIC_MODEL"] = model
        env["ANTHROPIC_SMALL_FAST_MODEL"] = model
        if key_mode == "helper":
            env.pop("ANTHROPIC_AUTH_TOKEN", None)
            env.pop("ANTHROPIC_API_KEY", None)
            data["apiKeyHelper"] = helper
        else:
            env["ANTHROPIC_AUTH_TOKEN"] = key
            env["ANTHROPIC_API_KEY"] = key
            data.pop("apiKeyHelper", None)
        data["env"] = env
        try:
            _write_claude_settings(data)
        except Exception as exc:
            return {"ok": False, "message": "写入 %s 失败：%s" % (CLAUDE_SETTINGS_FILE, str(exc)[:160])}

        entry["active"] = {
            "account": account_id,
            "vendor": vendor,
            "model": model,
            "label": "%s · %s" % (vendor, model),
            "key_mode": key_mode,
            "at": int(time.time()),
        }
        entry["applied"] = {
            "ANTHROPIC_BASE_URL": base,
            "ANTHROPIC_MODEL": model,
            "ANTHROPIC_SMALL_FAST_MODEL": model,
            "apiKeyHelper": helper,
        }
        entry.pop("verify", None)
        state["claude"] = entry
        save_cli_state(state)

    return {
        "ok": True,
        "message": "已切换为 %s · %s，新开的 claude 会话生效" % (vendor, model),
        "binding": entry["active"],
        "settings": claude_settings_drift(),
    }


def restore_claude_binding():
    """还原切换前的 Claude Code 配置。"""
    with CLI_LOCK:
        if external_management():
            return {"ok": False, "message": "外部管理模式下不能恢复全局配置"}
        state = load_cli_state()
        entry = state.get("claude") if isinstance(state.get("claude"), dict) else {}
        backup = entry.get("backup") if isinstance(entry.get("backup"), dict) else None
        if not backup or not isinstance(backup.get("existed"), bool) or (
                backup["existed"] and not isinstance(backup.get("content"), dict)):
            return {"ok": False, "message": "没有有效的 AI Hub 配置备份，已取消恢复"}
        if backup["existed"]:
            try:
                _write_claude_settings(backup["content"])
            except Exception as exc:
                return {"ok": False, "message": "恢复失败：%s" % str(exc)[:160]}
        else:
            data, err = _read_claude_settings()
            if err:
                return {"ok": False, "message": err}
            data = data or {}
            env = data.get("env") if isinstance(data.get("env"), dict) else {}
            env = dict(env)
            removed = False
            for key_name in CLAUDE_ENV_KEYS:
                if key_name in env:
                    env.pop(key_name, None)
                    removed = True
            if removed:
                if env:
                    data["env"] = env
                else:
                    data.pop("env", None)
            if (entry.get("applied") or {}).get("apiKeyHelper"):
                data.pop("apiKeyHelper", None)
            if not data:
                try:
                    os.remove(CLAUDE_SETTINGS_FILE)
                except OSError:
                    pass
            else:
                try:
                    _write_claude_settings(data)
                except Exception as exc:
                    return {"ok": False, "message": "恢复失败：%s" % str(exc)[:160]}
        for key_name in ("active", "applied", "backup", "verify"):
            entry.pop(key_name, None)
        state["claude"] = entry
        save_cli_state(state)
    return {"ok": True, "message": "已恢复切换前的 Claude Code 配置"}


@safety.serialized(CLI_LOCK)
def _record_claude_verify(ok, message, latency, checks, output=""):
    state = load_cli_state()
    entry = state.get("claude") if isinstance(state.get("claude"), dict) else {}
    entry["verify"] = {"at": int(time.time()), "ok": bool(ok),
                       "message": message, "latency": latency}
    state["claude"] = entry
    save_cli_state(state)
    return {"ok": bool(ok), "message": message, "latency": latency,
            "checks": checks, "output": output}


def verify_claude_binding(deep=True):
    """先做静态预检；deep 为真时再用当前绑定真实调用一次 claude。"""
    binding = claude_binding()
    if not binding:
        return {"ok": False, "message": "还没有绑定模型，请先选择模型"}
    if not shutil.which("claude"):
        return {"ok": False, "message": "本机没有找到 claude 命令"}

    checks = []
    env, model, err = claude_binding_env(binding)
    if err:
        checks.append({"name": "账号与密钥", "ok": False, "detail": err})
        return _record_claude_verify(False, err, 0, checks)
    checks.append({"name": "账号与密钥", "ok": True,
                   "detail": "%s · %s" % (binding.get("vendor") or "", model)})
    drift = claude_settings_drift()
    checks.append({"name": "配置文件", "ok": drift["state"] == "synced",
                   "detail": drift.get("detail") or ("已写入 %s" % drift["path"])})
    conflicts = claude_shell_conflicts()
    checks.append({"name": "shell 覆盖", "ok": True, "warn": bool(conflicts),
                   "detail": "；".join("%s 含 %s" % (c["file"], "、".join(c["keys"]))
                                      for c in conflicts) or "未发现"})

    if not deep:
        ok = all(c["ok"] for c in checks)
        message = "预检通过" if ok else "预检发现问题"
        if ok and conflicts:
            message = "预检通过，但 shell 里的变量可能覆盖配置"
        return {"ok": ok, "checks": checks, "message": message}

    started = time.time()
    run_env = dict(ENV)
    run_env.update(env)
    try:
        proc = subprocess.run(
            ["claude", "-p", "只回复 OK", "--output-format", "json", "--model", model],
            capture_output=True, text=True, timeout=90,
            stdin=subprocess.DEVNULL, cwd=HOME, env=run_env)
    except subprocess.TimeoutExpired:
        return _record_claude_verify(False, "验证超时（90 秒）", 90000, checks)
    except Exception as exc:
        return _record_claude_verify(False, "验证失败：%s" % str(exc)[:200], 0, checks)
    elapsed = int((time.time() - started) * 1000)

    out = (proc.stdout or "").strip()
    data = None
    for line in reversed(out.splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                data = json.loads(line)
                break
            except ValueError:
                continue
    if data is None:
        detail = ((proc.stderr or "") + "\n" + out).strip()[-300:] or ("退出码 %s" % proc.returncode)
        return _record_claude_verify(False, "没有拿到有效结果：%s" % detail, elapsed, checks)
    if data.get("is_error"):
        return _record_claude_verify(
            False, "调用失败：%s" % str(data.get("result") or "Claude 返回错误")[:300], elapsed, checks)
    text = str(data.get("result") or "").strip()
    message = "验证通过 · %s · %s · %dms" % (binding.get("vendor") or "", model, elapsed)
    return _record_claude_verify(True, message, elapsed, checks, text[-200:])


def clis_payload():
    """工具页的 CLI 绑定区块数据。"""
    state = load_cli_state()
    entry = state.get("claude") if isinstance(state.get("claude"), dict) else {}
    path = shutil.which("claude")
    return {"clis": [{
        "id": "claude",
        "label": "Claude Code",
        "available": bool(path),
        "path": path or "",
        "version": claude_version() if path else "",
        "config_path": CLAUDE_SETTINGS_FILE,
        "external": external_management(),
        "binding": claude_binding(),
        "settings": claude_settings_drift(),
        "conflicts": claude_shell_conflicts(),
        "verify": entry.get("verify") if isinstance(entry.get("verify"), dict) else {},
        "models": [] if external_management() else _claude_binding_models(),
        "has_backup": isinstance(entry.get("backup"), dict),
    }]}


def handle_cli_bind(payload):
    if str(payload.get("cli") or "claude").strip() != "claude":
        return {"ok": False, "message": "暂只支持 Claude Code"}
    return apply_claude_binding(payload.get("account"), payload.get("model"),
                                payload.get("key_mode") or "helper")


def handle_cli_restore(payload):
    if str(payload.get("cli") or "claude").strip() != "claude":
        return {"ok": False, "message": "暂只支持 Claude Code"}
    return restore_claude_binding()


def handle_cli_verify(payload):
    if str(payload.get("cli") or "claude").strip() != "claude":
        return {"ok": False, "message": "暂只支持 Claude Code"}
    return verify_claude_binding(deep=payload.get("deep") is not False)
