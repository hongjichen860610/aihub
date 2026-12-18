"""Shared wire formats for protocol checks and model conversations."""
import json
import re
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

PATHS = {"openai": "/chat/completions", "responses": "/responses", "anthropic": "/messages"}


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None  # Never forward credentials to a redirect target.


def open_api(request, timeout):
    return build_opener(NoRedirect()).open(request, timeout=timeout)


def checked_base(value):
    base = str(value or "").strip().rstrip("/")
    if not base:
        return ""
    u = urlsplit(base)
    if (not u.hostname or u.username is not None or u.query or u.fragment or
            u.scheme not in ("https", "http") or u.port == 0 or re.search(r"[\s\\]", base)):
        raise ValueError("地址需为 HTTP(S) 接口根地址，不含账号、查询参数或片段")
    if any(base.endswith(path) for path in (*PATHS.values(), "/models")):
        raise ValueError("请填写接口根地址，去掉末尾的请求路径")
    return base


MOONSHOT = "https://api.moonshot.cn"


def protocol_base(value, protocol):
    base = str(value or "").strip().rstrip("/")
    if protocol == "anthropic" and base in (MOONSHOT, MOONSHOT + "/v1"):
        return MOONSHOT + "/anthropic"
    return base


def probe_limit(base):
    return 256 if urlsplit(base).hostname == "api.moonshot.cn" else 32


class ProbeError(ValueError):
    """Fixed user-facing diagnostics only. Never expose upstream bodies."""


def api_root(value, protocol):
    base = protocol_base(checked_base(value), protocol)
    if not base:
        raise ValueError("缺少接口地址")
    path = urlsplit(base).path
    if not path or (protocol == "anthropic" and not path.endswith("/v1")):
        return base + "/v1"
    return base


def headers_for(protocol, key):
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    if protocol == "anthropic":
        headers.update({"x-api-key": key, "anthropic-version": "2023-06-01"})
    else:
        headers["Authorization"] = "Bearer " + key
    return headers


def generate(base, protocol, key, model, messages, timeout, probe=False):
    url = api_root(base, protocol) + PATHS[protocol]
    limit = probe_limit(url)
    body = {"model": model}
    if protocol == "responses":
        body.update(input=messages, store=False)
        if probe:
            body["max_output_tokens"] = limit
    elif protocol == "anthropic":
        body.update(messages=[m for m in messages if m["role"] != "system"],
                    max_tokens=limit if probe else 2048)
        system = [m["content"] for m in messages if m["role"] == "system"]
        if system:
            body["system"] = "\n\n".join(system)
    else:
        body.update(messages=messages, stream=False)
        if probe:
            body["max_completion_tokens" if model.startswith(("o1", "o3", "o4", "gpt-5")) else "max_tokens"] = limit
    req = Request(url, data=json.dumps(body).encode(), headers=headers_for(protocol, key))
    with open_api(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    if not isinstance(data, dict) or data.get("error") or data.get("status") == "failed":
        if probe:
            raise ProbeError("服务返回错误，请检查协议、模型及权限")
        return ""
    if probe:
        choices = data.get("choices")
        first = choices[0] if isinstance(choices, list) and choices else {}
        reason = first.get("finish_reason") if isinstance(first, dict) else None
        if (reason == "length" or data.get("stop_reason") == "max_tokens" or
                (data.get("incomplete_details") or {}).get("reason") == "max_output_tokens"):
            raise ProbeError(f"已连接，输出达到 {limit} tokens 上限，验证未完成")
        if reason == "content_filter":
            raise ProbeError("已连接，响应被内容过滤")

    if protocol == "responses":
        if isinstance(data.get("output_text"), str) and data["output_text"].strip():
            return data["output_text"].strip()
        blocks = [b for item in data.get("output") or [] if isinstance(item, dict)
                  and item.get("type") == "message" for b in item.get("content") or []
                  if isinstance(b, dict) and b.get("type") == "output_text"]
    elif protocol == "anthropic":
        blocks = data.get("content")
    else:
        choices = data.get("choices")
        if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
            return ""
        message = choices[0].get("message")
        blocks = message.get("content") if isinstance(message, dict) else None
        if probe and isinstance(message, dict) and message.get("reasoning_content") and not blocks:
            raise ProbeError("已连接，仅收到推理内容，未收到最终文本")
        if isinstance(blocks, str):
            return blocks.strip()
    if not isinstance(blocks, list):
        return ""
    return "\n".join(b["text"] for b in blocks if isinstance(b, dict) and isinstance(b.get("text"), str)).strip()
