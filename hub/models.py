from . import safety
from urllib.error import HTTPError
from urllib.parse import urlparse
from urllib.request import Request
from urllib.request import urlopen
import json
import os
import re
import subprocess
import time
import uuid
from .core import KEYCHAIN_ACCOUNT, MODELS_FILE, run_cmd
from .storage import load_json_file, write_json_file


# ---------------- 模型与密钥 ----------------
# 密钥统一走这三个函数；将来要支持 Windows，只改这里（可用 DPAPI 实现）。

def set_secret(ref, value):
    try:
        code, out, err = run_cmd(["security", "add-generic-password", "-U",
                                  "-a", KEYCHAIN_ACCOUNT, "-s", ref, "-w", value], timeout=15)
        if code != 0:
            return False, (err or out or "写入钥匙串失败")[:200]
        return True, ""
    except Exception as exc:
        return False, str(exc)[:200]


def get_secret(ref):
    if not ref:
        return ""
    try:
        code, out, _ = run_cmd(["security", "find-generic-password",
                                "-a", KEYCHAIN_ACCOUNT, "-s", ref, "-w"], timeout=15)
        return out if code == 0 else ""
    except Exception:
        return ""


def delete_secret(ref):
    if not ref:
        return
    try:
        run_cmd(["security", "delete-generic-password", "-a", KEYCHAIN_ACCOUNT, "-s", ref], timeout=15)
    except Exception:
        pass


def mask_key(value):
    v = (value or "").strip()
    if not v:
        return ""
    if len(v) <= 8:
        return v[:2] + "****"
    return v[:4] + "****" + v[-4:]


def load_models():
    data = load_json_file(MODELS_FILE, [])
    if isinstance(data, dict):
        data = data.get("accounts") or []
    if not isinstance(data, list):
        return []
    return [a for a in data if isinstance(a, dict) and a.get("id")]


def save_models(accounts):
    write_json_file(MODELS_FILE, accounts)
    try:
        os.chmod(MODELS_FILE, 0o600)
    except OSError:
        pass


def to_num(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def clean_models(value):
    if isinstance(value, str):
        value = value.splitlines()
    out = []
    for item in value or []:
        if isinstance(item, dict):
            name = str(item.get("name") or "").strip()
            mid = str(item.get("model_id") or "").strip()
        else:
            text = str(item or "").strip()
            if "|" in text:
                name, mid = [x.strip() for x in text.split("|", 1)]
            else:
                name, mid = text, text
        if not mid:
            continue
        out.append({"name": name or mid, "model_id": mid})
    return out[:60]


CAP_CODE = ("strong", "normal", "weak")
CAP_SPEED = ("fast", "normal", "slow")
CAP_PRICE = ("cheap", "normal", "high")


def clean_caps(raw):
    """模型能力标签，用于按能力过滤模型；未填的字段走默认值。"""
    if not isinstance(raw, dict):
        return None
    code = str(raw.get("code") or "normal").strip()
    speed = str(raw.get("speed") or "normal").strip()
    price = str(raw.get("price") or "normal").strip()
    try:
        context = int(float(raw.get("context") or 0))
    except (TypeError, ValueError):
        context = 0
    return {
        "vision": raw.get("vision") is True,
        "tools": raw.get("tools") is True,
        "code": code if code in CAP_CODE else "normal",
        "speed": speed if speed in CAP_SPEED else "normal",
        "price": price if price in CAP_PRICE else "normal",
        "context": max(0, min(context, 10000)),
    }


def account_status(a):
    if a.get("enabled") is False:
        return "off"
    expire_at = str(a.get("expire_at") or "")
    if expire_at and expire_at < time.strftime("%Y-%m-%d"):
        return "expired"
    quota = a.get("quota") or {}
    limit = to_num(quota.get("limit"))
    used = to_num(quota.get("used"))
    if limit > 0 and used >= limit:
        return "empty"
    if limit > 0 and used >= limit * 0.8:
        return "low"
    return "ok"


def public_account(a):
    out = dict(a)
    out.pop("key", None)
    cfg = resolve_balance_cfg(a)
    out["status"] = account_status(a)
    out["key_set"] = bool(a.get("key_hint"))
    out["balance_cfg"] = cfg
    out["balance_supported"] = bool(cfg)
    return out


@safety.serialized(safety.config_lock)
def handle_model_save(payload):
    accounts = load_models()
    acc_id = str(payload.get("id") or "").strip()
    account = next((a for a in accounts if a["id"] == acc_id), None) if acc_id else None
    if account is None:
        acc_id = "acc-" + uuid.uuid4().hex[:8]
        account = {"id": acc_id}
        accounts.append(account)

    ref = account.get("key_ref") or ("aihub.models." + acc_id)
    new_key = str(payload.get("key") or "").strip()
    if new_key and "****" not in new_key:
        ok, err = set_secret(ref, new_key)
        if not ok:
            return {"ok": False, "message": "写入钥匙串失败：%s" % err}
        account["key_ref"] = ref
        account["key_hint"] = mask_key(new_key)
    elif not account.get("key_hint"):
        account["key_hint"] = "未配置"

    quota = payload.get("quota") or {}
    old_base = str(account.get("base_url") or "")
    new_base = str(payload.get("base_url") or "").strip()
    old_cfg = resolve_balance_cfg(account)
    raw_cfg = payload.get("balance_cfg")
    if isinstance(raw_cfg, dict) and str(raw_cfg.get("path") or "").strip() and str(raw_cfg.get("field") or "").strip():
        new_cfg = {
            "base": "origin" if raw_cfg.get("base") == "origin" else "root",
            "path": str(raw_cfg.get("path")).strip(),
            "field": str(raw_cfg.get("field")).strip(),
            "field2": str(raw_cfg.get("field2") or "").strip(),
            "unit": str(raw_cfg.get("unit") or "元").strip(),
        }
    else:
        new_cfg = None
    account["balance_cfg"] = new_cfg
    if (old_base and old_base != new_base) or old_cfg != new_cfg:
        account.pop("balance", None)
        account.pop("balance_unit", None)
        account.pop("balance_at", None)

    models = clean_models(payload.get("models"))
    caps_in = payload.get("caps")
    old_caps = {m.get("model_id"): m.get("caps") for m in (account.get("models") or [])
                if isinstance(m, dict) and m.get("caps")}
    for m in models:
        raw_caps = caps_in.get(m["model_id"]) if isinstance(caps_in, dict) and m["model_id"] in caps_in \
            else old_caps.get(m["model_id"])
        caps = clean_caps(raw_caps)
        if caps:
            m["caps"] = caps

    account.update({
        "vendor": str(payload.get("vendor") or "").strip() or "未命名平台",
        "base_url": str(payload.get("base_url") or "").strip(),
        "protocol": str(payload.get("protocol") or "openai").strip() or "openai",
        "models": models,
        "quota": {
            "limit": to_num(quota.get("limit")),
            "used": to_num(quota.get("used")),
            "unit": str(quota.get("unit") or "tokens").strip(),
            "period": str(quota.get("period") or "month").strip(),
        },
        "expire_at": str(payload.get("expire_at") or "").strip(),
        "note": str(payload.get("note") or "").strip()[:300],
        "enabled": payload.get("enabled") is not False,
        "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    })
    save_models(accounts)
    return {"ok": True, "account": public_account(account)}


@safety.serialized(safety.config_lock)
def handle_model_delete(payload):
    acc_id = str(payload.get("id") or "").strip()
    accounts = load_models()
    target = next((a for a in accounts if a["id"] == acc_id), None)
    if not target:
        return {"ok": False, "message": "记录不存在"}
    delete_secret(target.get("key_ref") or "")
    save_models([a for a in accounts if a["id"] != acc_id])
    return {"ok": True}


def handle_model_copy(payload):
    """把 key 直接写入本机剪贴板，密钥不经过浏览器。"""
    acc_id = str(payload.get("id") or "").strip()
    target = next((a for a in load_models() if a["id"] == acc_id), None)
    if not target:
        return {"ok": False, "message": "记录不存在"}
    secret = get_secret(target.get("key_ref") or "")
    if not secret:
        return {"ok": False, "message": "钥匙串中未找到该 key"}
    try:
        subprocess.run(["pbcopy"], input=secret, text=True, timeout=5)
        return {"ok": True, "message": "已复制到剪贴板"}
    except Exception as exc:
        return {"ok": False, "message": str(exc)[:200]}


def handle_model_fetch(payload):
    """用 key 调平台的 /models 接口，拉取可用模型 ID。"""
    acc_id = str(payload.get("id") or "").strip()
    base_url = str(payload.get("base_url") or "").strip().rstrip("/")
    protocol = str(payload.get("protocol") or "").strip()
    key = str(payload.get("key") or "").strip()

    if acc_id and (not key or not base_url):
        target = next((a for a in load_models() if a["id"] == acc_id), None)
        if target:
            key = key or get_secret(target.get("key_ref") or "")
            base_url = base_url or str(target.get("base_url") or "").rstrip("/")
            protocol = protocol or target.get("protocol") or "openai"
    if not base_url:
        return {"ok": False, "message": "请先填写 Base URL"}
    if not key:
        return {"ok": False, "message": "请先填写 API Key"}

    headers = {"Accept": "application/json"}
    if protocol == "anthropic":
        headers.update({"x-api-key": key, "anthropic-version": "2023-06-01"})
    else:
        headers["Authorization"] = "Bearer " + key

    try:
        req = Request(base_url + "/models", headers=headers)
        with urlopen(req, timeout=20) as resp:
            data = json.loads(resp.read().decode("utf-8", "replace"))
    except HTTPError as exc:
        try:
            detail = exc.read().decode("utf-8", "replace")[:160]
        except Exception:
            detail = ""
        if exc.code in (401, 403):
            return {"ok": False, "message": "Key 无效或无权限（HTTP %d）" % exc.code}
        if exc.code == 404:
            return {"ok": False, "message": "该平台没有 /models 接口，请手动填写"}
        return {"ok": False, "message": "请求失败：HTTP %d %s" % (exc.code, detail)}
    except Exception as exc:
        return {"ok": False, "message": "无法连接：%s" % str(exc)[:140]}

    items = data.get("data") if isinstance(data, dict) else data
    if not isinstance(items, list) and isinstance(data, dict):
        items = data.get("models")
    ids = []
    for item in items or []:
        if isinstance(item, dict):
            mid = item.get("id") or item.get("model") or item.get("name")
        else:
            mid = item
        mid = str(mid or "").strip()
        if mid and mid not in ids:
            ids.append(mid)
    if not ids:
        return {"ok": False, "message": "接口未返回模型列表，请手动填写"}
    return {"ok": True, "models": ids[:200], "count": len(ids[:200])}


def _http_json(url, key, protocol="openai"):
    headers = {"Accept": "application/json"}
    if protocol == "anthropic":
        headers.update({"x-api-key": key, "anthropic-version": "2023-06-01"})
    else:
        headers["Authorization"] = "Bearer " + key
    req = Request(url, headers=headers)
    with urlopen(req, timeout=15) as resp:
        return json.loads(resp.read().decode("utf-8", "replace"))


BALANCE_DEFAULTS = {
    "deepseek": {"base": "origin", "path": "/user/balance",
                 "field": "balance_infos[0].total_balance", "unit": "元"},
    "moonshot": {"base": "root", "path": "/users/me/balance",
                 "field": "data.available_balance", "unit": "元"},
    "siliconflow": {"base": "root", "path": "/user/info",
                    "field": "data.balance", "unit": "元"},
    "openrouter": {"base": "root", "path": "/credits",
                   "field": "data.total_credits", "field2": "data.total_usage", "unit": "美元"},
}


def balance_vendor(base_url):
    host = urlparse(str(base_url or "")).netloc.lower()
    for token in BALANCE_DEFAULTS:
        if token in host:
            return token
    return ""


def resolve_balance_cfg(account):
    """account 里显式配置优先；老数据没有该字段时按域名取内置预设。"""
    if "balance_cfg" in account:
        cfg = account.get("balance_cfg")
        if isinstance(cfg, dict) and cfg.get("path") and cfg.get("field"):
            return cfg
        return None
    vendor = balance_vendor(account.get("base_url"))
    return dict(BALANCE_DEFAULTS[vendor]) if vendor else None


def pick_path(data, path):
    cur = data
    for token in re.findall(r"[^.\[\]]+", str(path or "")):
        if isinstance(cur, list):
            idx = int(token) if token.isdigit() else -1
            if idx < 0 or idx >= len(cur):
                return None
            cur = cur[idx]
        elif isinstance(cur, dict):
            cur = cur.get(token)
        else:
            return None
        if cur is None:
            return None
    return cur


def query_balance(base_url, key, cfg):
    """按配置拉取余额，返回 (余额, 单位)。"""
    root = str(base_url or "").rstrip("/")
    parsed = urlparse(root)
    base = ("%s://%s" % (parsed.scheme or "https", parsed.netloc)) if cfg.get("base") == "origin" else root
    data = _http_json(base + str(cfg.get("path") or ""), key)
    value = pick_path(data, cfg.get("field"))
    if value is None:
        raise ValueError("未找到字段 %s" % cfg.get("field"))
    value = float(value)
    if cfg.get("field2"):
        used = pick_path(data, cfg.get("field2"))
        value = value - float(used or 0)
    return value, cfg.get("unit") or "元"


def handle_model_balance(payload):
    acc_id = str(payload.get("id") or "").strip()
    accounts = load_models()
    account = next((a for a in accounts if a["id"] == acc_id), None)
    if not account:
        return {"ok": False, "message": "记录不存在"}
    cfg = resolve_balance_cfg(account)
    if not cfg:
        return {"ok": False, "message": "该平台未配置余额接口"}
    key = get_secret(account.get("key_ref") or "")
    if not key:
        return {"ok": False, "message": "钥匙串中没有该 key"}
    try:
        balance, unit = query_balance(account.get("base_url") or "", key, cfg)
    except LookupError as exc:
        return {"ok": False, "message": str(exc)}
    except HTTPError as exc:
        if exc.code in (401, 403):
            return {"ok": False, "message": "Key 无效或无权限（HTTP %d）" % exc.code}
        if exc.code == 404:
            return {"ok": False, "message": "该平台余额接口不可用（HTTP 404）"}
        return {"ok": False, "message": "查询失败：HTTP %d" % exc.code}
    except ValueError as exc:
        return {"ok": False, "message": "解析失败：%s" % str(exc)[:120]}
    except Exception as exc:
        return {"ok": False, "message": "无法连接：%s" % str(exc)[:120]}

    with safety.config_lock:
        accounts = load_models()
        latest = next((a for a in accounts if a["id"] == acc_id), None)
        if latest != account:
            return {"ok": False, "message": "账号已变化，请重新查询余额"}
        account = latest
        account["balance"] = round(balance, 4)
        account["balance_unit"] = unit
        account["balance_at"] = time.strftime("%Y-%m-%d %H:%M")
        account["updated_at"] = account["balance_at"]
        save_models(accounts)
    return {"ok": True, "account": public_account(account),
            "message": "余额 %s%s" % (unit, round(balance, 2))}


def handle_model_test(payload):
    """用 /models 或最小对话请求验证 key 是否可用。"""
    acc_id = str(payload.get("id") or "").strip()
    account = next((a for a in load_models() if a["id"] == acc_id), None) if acc_id else None
    base_url = str(payload.get("base_url") or "").strip().rstrip("/")
    protocol = str(payload.get("protocol") or "").strip()
    key = str(payload.get("key") or "").strip()
    models = clean_models(payload.get("models"))
    if account:
        base_url = base_url or str(account.get("base_url") or "").rstrip("/")
        protocol = protocol or account.get("protocol") or "openai"
        models = models or account.get("models") or []
        key = key or get_secret(account.get("key_ref") or "")
    if not base_url:
        return {"ok": False, "message": "请先填写 Base URL"}
    if not key:
        return {"ok": False, "message": "请先填写 API Key"}
    protocol = protocol or "openai"

    headers = {"Accept": "application/json"}
    if protocol == "anthropic":
        headers.update({"x-api-key": key, "anthropic-version": "2023-06-01"})
    else:
        headers["Authorization"] = "Bearer " + key

    started = time.time()
    try:
        with urlopen(Request(base_url + "/models", headers=headers), timeout=15) as resp:
            data = json.loads(resp.read().decode("utf-8", "replace"))
        items = data.get("data") if isinstance(data, dict) else data
        if not isinstance(items, list):
            items = data.get("models") if isinstance(data, dict) else []
        count = len(items or [])
        ms = int((time.time() - started) * 1000)
        return {"ok": True, "latency": ms,
                "message": "Key 可用" + ("，返回 %d 个模型" % count if count else "")}
    except HTTPError as exc:
        if exc.code in (401, 403):
            return {"ok": False, "message": "Key 无效或无权限（HTTP %d）" % exc.code}
        if exc.code != 404:
            return {"ok": False, "message": "接口返回异常（HTTP %d）" % exc.code}
    except Exception as exc:
        return {"ok": False, "message": "无法连接：%s" % str(exc)[:120]}

    if not models:
        return {"ok": False, "message": "该平台没有 /models 接口，请先填一个模型再测试"}
    model = models[0]["model_id"]
    body = {"model": model, "max_tokens": 1,
            "messages": [{"role": "user", "content": "ping"}]}
    path = "/messages" if protocol == "anthropic" else "/chat/completions"
    req = Request(base_url + path, data=json.dumps(body).encode(),
                  headers=dict(headers, **{"Content-Type": "application/json"}))
    try:
        with urlopen(req, timeout=25) as resp:
            resp.read()
        ms = int((time.time() - started) * 1000)
        return {"ok": True, "latency": ms, "message": "Key 可用（模型 %s）" % model}
    except HTTPError as exc:
        if exc.code in (401, 403):
            return {"ok": False, "message": "Key 无效或无权限（HTTP %d）" % exc.code}
        if exc.code in (400, 404, 422):
            return {"ok": False, "message": "Key 可能有效，但模型 %s 不可用（HTTP %d）" % (model, exc.code)}
        return {"ok": False, "message": "测试失败（HTTP %d）" % exc.code}
    except Exception as exc:
        return {"ok": False, "message": "无法连接：%s" % str(exc)[:120]}


def collect_models():
    accounts = load_models()
    accounts.sort(key=lambda a: (a.get("enabled") is False, a.get("vendor") or ""))
    return {
        "accounts": [public_account(a) for a in accounts],
        "keychain": os.path.exists("/usr/bin/security") or os.path.exists("/bin/security"),
    }


ANTHROPIC_ENDPOINTS = {
    "moonshot.cn": "https://api.moonshot.cn/anthropic",
    "bigmodel.cn": "https://open.bigmodel.cn/api/anthropic",
}


def anthropic_base(account):
    """取该账号可用于 Claude Code 的 Anthropic 兼容地址，不支持返回空。"""
    explicit = str(account.get("anthropic_base_url") or "").strip()
    if explicit:
        return explicit.rstrip("/")
    if str(account.get("protocol") or "") == "anthropic":
        return str(account.get("base_url") or "").strip().rstrip("/")
    base = str(account.get("base_url") or "").strip()
    for host, url in ANTHROPIC_ENDPOINTS.items():
        if host in base:
            return url
    return ""


def claude_models_payload():
    """列出模型页里能直接给 Claude Code 用的模型（Anthropic 兼容 + 已配密钥）。"""
    from .cli import claude_binding
    models = []
    for a in load_models():
        if a.get("enabled") is False:
            continue
        if not anthropic_base(a) or not get_secret(a.get("key_ref")):
            continue
        for m in a.get("models") or []:
            if not isinstance(m, dict):
                continue
            mid = str(m.get("model_id") or m.get("name") or "").strip()
            if not mid:
                continue
            models.append({
                "account": a["id"],
                "vendor": a.get("vendor") or "未命名平台",
                "model": mid,
                "label": str(m.get("name") or mid).strip(),
            })
    return {"models": models, "binding": claude_binding()}


def claude_account_env(account_id):
    """把模型账号转成 claude 进程的环境变量，密钥只在本地读取。"""
    acc = next((a for a in load_models() if a.get("id") == account_id), None)
    if not acc:
        return None, "模型账号不存在：%s" % account_id
    vendor = acc.get("vendor") or "该平台"
    base = anthropic_base(acc)
    if not base:
        return None, "%s 不支持 Anthropic 协议，无法用于 Claude Code" % vendor
    key = get_secret(acc.get("key_ref"))
    if not key:
        return None, "%s 未配置 API Key" % vendor
    return {
        "ANTHROPIC_BASE_URL": base,
        "ANTHROPIC_AUTH_TOKEN": key,
        "ANTHROPIC_API_KEY": key,
    }, ""
