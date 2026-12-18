from urllib.request import Request
from urllib.request import urlopen
import base64
import binascii
import json
import os
import signal
import subprocess
import threading
import time
import uuid
from .core import ENV, HOME, OLLAMA, UPLOAD_DIR, run_cmd


# ---------------- 图片上传 ----------------

MAX_IMAGES = 6                       # 每条消息最多图片数
MAX_IMAGE_BYTES = 15 * 1024 * 1024   # 单张上限
MAX_TOTAL_IMAGE_BYTES = 40 * 1024 * 1024
MIME_EXT = {"image/png": "png", "image/jpeg": "jpg", "image/gif": "gif",
            "image/webp": "webp", "image/bmp": "bmp"}


def _strip_dataurl(value):
    """兼容前端直接发 data URL 的情况，去掉前缀只留 base64。"""
    s = str(value or "")
    if s.startswith("data:"):
        i = s.find(";base64,")
        if i >= 0:
            s = s[i + 8:]
    return s.strip()


def parse_images(payload):
    """从前端 payload 提取并校验图片。

    返回 (images, error)；images 每项为 {"mime", "blob"(bytes), "b64"(str)}。
    """
    raw = payload.get("images")
    if not raw:
        return [], None
    if not isinstance(raw, list):
        return [], "图片数据格式错误"
    out, total = [], 0
    for item in raw[:MAX_IMAGES]:
        if not isinstance(item, dict):
            continue
        mime = str(item.get("mime") or "")
        if not mime.startswith("image/"):
            return [], "不支持的图片类型：%s" % (mime or "未知")
        b64 = _strip_dataurl(item.get("data"))
        try:
            blob = base64.b64decode(b64, validate=True)
        except (binascii.Error, ValueError):
            return [], "图片数据无法解析"
        if not blob:
            return [], "图片内容为空"
        if len(blob) > MAX_IMAGE_BYTES:
            return [], "单张图片超过 %dMB，请压缩后再发" % (MAX_IMAGE_BYTES // 1024 // 1024)
        total += len(blob)
        if total > MAX_TOTAL_IMAGE_BYTES:
            return [], "图片总量过大，请减少张数或压缩后再发"
        out.append({"mime": mime, "blob": blob, "b64": b64})
    return out, None


def save_images_disk(images):
    """把图片写到 uploads/ 目录，返回文件路径列表（给 Claude / OpenClaw 用路径读取）。"""
    if not images:
        return []
    os.makedirs(UPLOAD_DIR, exist_ok=True)
    paths = []
    for img in images:
        ext = MIME_EXT.get(img["mime"], "png")
        name = "%s-%s.%s" % (time.strftime("%Y%m%d-%H%M%S"), uuid.uuid4().hex[:6], ext)
        path = os.path.join(UPLOAD_DIR, name)
        with open(path, "wb") as f:
            f.write(img["blob"])
        paths.append(path)
    return paths


def prompt_with_images(message, images):
    """Claude / OpenClaw 只收文本提示：图片落盘，把路径写进提示词，让它们用读文件工具查看。"""
    if not images:
        return message
    paths = save_images_disk(images)
    lines = "\n".join("- " + p for p in paths)
    head = (message + "\n\n") if message else ""
    return head + "（用户随本条消息上传了 %d 张图片，请先用读文件工具查看这些路径后再回答：\n%s\n）" % (len(paths), lines)


def history_b64_images(entry):
    """多轮历史里每条消息自带的图片（仅 Ollama 用），坏数据静默跳过。"""
    out = []
    raw = entry.get("images")
    if not isinstance(raw, list):
        return out
    for item in raw[:MAX_IMAGES]:
        if not isinstance(item, dict):
            continue
        b64 = _strip_dataurl(item.get("data"))
        try:
            blob = base64.b64decode(b64, validate=True)
        except (binascii.Error, ValueError):
            continue
        if blob:
            out.append(b64)
    return out


# ---------------- 三个后端 ----------------

def stream_ollama(model, messages, emit):
    """逐块转发 Ollama 的流式输出。"""
    body = json.dumps({"model": model, "messages": messages, "stream": True}).encode()
    req = Request(OLLAMA + "/api/chat", data=body,
                  headers={"Content-Type": "application/json"})
    with urlopen(req, timeout=900) as r:
        for line in r:
            line = line.strip()
            if not line:
                continue
            obj = json.loads(line)
            if obj.get("error"):
                raise RuntimeError(obj["error"])
            piece = (obj.get("message") or {}).get("content") or ""
            if piece:
                emit("delta", {"text": piece})
            if obj.get("done"):
                break


def call_claude(model, prompt, resume_id, env_extra=None):
    """调用 claude -p，返回 (文本, session_id, 错误)。"""
    args = ["claude", "-p", prompt, "--output-format", "json"]
    if model:
        args += ["--model", model]
    if resume_id:
        args += ["--resume", resume_id]
    env = dict(ENV)
    if env_extra:
        env.update(env_extra)
    p = subprocess.run(args, capture_output=True, text=True, timeout=600,
                       stdin=subprocess.DEVNULL, env=env, cwd=HOME)
    code, out, err = p.returncode, (p.stdout or "").strip(), (p.stderr or "").strip()

    data = None
    for line in reversed(out.splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                data = json.loads(line)
                break
            except Exception:
                continue
    if data is None:
        return None, None, (err or out or "claude 无输出")[-400:]

    text = data.get("result") or ""
    sid = data.get("session_id")
    if data.get("is_error"):
        return None, sid, (text or "claude 调用失败")[-400:]
    return text, sid, None


CLAUDE_TIMEOUT = 900


def _blocks_text(content):
    """把 tool_result 的 content（字符串或 block 列表）压成纯文本。"""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, dict) and block.get("type") == "text":
                parts.append(block.get("text") or "")
        return "\n".join(parts)
    return ""


def stream_claude(model, prompt, resume_id, workdir, readonly, emit, env_extra=None):
    """以 stream-json 运行 claude，边执行边推送文本与工具事件。

    返回 (session_id, error)。工具调用与结果通过 emit 回传。
    """
    args = ["claude", "-p", prompt, "--output-format", "stream-json", "--verbose",
            "--permission-mode", "plan" if readonly else "acceptEdits"]
    if model:
        args += ["--model", model]
    if resume_id:
        args += ["--resume", resume_id]

    env = dict(ENV)
    if env_extra:
        env.update(env_extra)

    proc = subprocess.Popen(
        args, cwd=workdir, env=env, stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, bufsize=1, start_new_session=True,
    )
    timed_out = {"value": False}

    def kill():
        timed_out["value"] = True
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        except OSError:
            pass

    watchdog = threading.Timer(CLAUDE_TIMEOUT, kill)
    watchdog.daemon = True
    watchdog.start()

    session_id, noise, error = "", [], ""
    try:
        for raw in proc.stdout:
            line = raw.strip()
            if not line:
                continue
            if not line.startswith("{"):
                noise.append(line[:300])
                continue
            try:
                obj = json.loads(line)
            except ValueError:
                continue
            kind = obj.get("type")
            if kind == "system":
                if obj.get("subtype") == "init":
                    session_id = obj.get("session_id") or session_id
            elif kind == "assistant":
                for block in (obj.get("message") or {}).get("content") or []:
                    if not isinstance(block, dict):
                        continue
                    if block.get("type") == "text" and block.get("text"):
                        emit("delta", {"text": block["text"]})
                    elif block.get("type") == "tool_use":
                        emit("tool", {"id": block.get("id") or "",
                                      "name": block.get("name") or "工具",
                                      "input": block.get("input") or {}})
            elif kind == "user":
                for block in (obj.get("message") or {}).get("content") or []:
                    if isinstance(block, dict) and block.get("type") == "tool_result":
                        emit("tool_result", {"id": block.get("tool_use_id") or "",
                                             "content": _blocks_text(block.get("content")),
                                             "error": bool(block.get("is_error"))})
            elif kind == "result":
                session_id = obj.get("session_id") or session_id
                if obj.get("is_error"):
                    error = (obj.get("result") or "Claude 执行失败")[-400:]
                break
    finally:
        watchdog.cancel()
        if proc.poll() is None:
            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
            except OSError:
                pass
        try:
            proc.stdout.close()
        except Exception:
            pass
        try:
            proc.wait(timeout=5)
        except Exception:
            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
            except OSError:
                pass

    if not error and timed_out["value"]:
        error = "Claude 执行超时（%d 秒）" % CLAUDE_TIMEOUT
    if not error and not session_id and proc.returncode not in (0, None):
        error = (noise[-1] if noise else "claude 退出码 %s" % proc.returncode)[-400:]
    return session_id, error


def call_openclaw(prompt, session_id):
    """调用 openclaw agent，返回 (文本, session_id, 错误)。"""
    args = ["openclaw", "agent", "-m", prompt, "--session-id", session_id, "--json"]
    code, out, err = run_cmd(args, timeout=600)

    data = None
    idx = out.find("{")
    if idx >= 0:
        try:
            data = json.loads(out[idx:])
        except Exception:
            data = None
    if data is None:
        return None, session_id, (err or out or "openclaw 无输出")[-400:]

    text = ""
    try:
        text = data["result"]["payloads"][0]["text"]
    except Exception:
        text = json.dumps(data.get("result"), ensure_ascii=False)[:500]

    if str(data.get("status", "")).lower() == "error":
        return None, session_id, text[-400:]
    return text, session_id, None
