from urllib.request import urlopen
import json
import os
import socket
import subprocess
import threading
import time


PORT = 8799
CSRF_HEADER = "X-AIHub"             # 写接口必须携带，浏览器会先发预检，跨站页面无法伪造
MAX_BODY_BYTES = 64 * 1024 * 1024   # 含图片上传的请求体上限
ALLOWED_HOSTS = {"127.0.0.1:%d" % PORT, "localhost:%d" % PORT, "[::1]:%d" % PORT}
ALLOWED_ORIGINS = {"http://" + h for h in ALLOWED_HOSTS}
CSP = ("default-src 'self'; img-src 'self' data: blob:; "
       "style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; "
       "connect-src 'self'; frame-ancestors 'none'")
HOME = os.path.expanduser("~")
OLLAMA = "http://127.0.0.1:11434"
OPENCLAW_PORT = 18789

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PROJECTS_FILE = os.path.join(BASE_DIR, "projects.json")
ENV_FILE = os.path.join(BASE_DIR, "envs.json")
RUNTIME_FILE = os.path.join(BASE_DIR, "projects.runtime.json")
MODELS_FILE = os.path.join(BASE_DIR, "models.json")
AI_TOOLS_FILE = os.path.join(BASE_DIR, "ai_tools.json")
CLIS_FILE = os.path.join(BASE_DIR, "clis.json")
CLAUDE_SETTINGS_FILE = os.path.join(HOME, ".claude", "settings.json")
CLI_BACKUP_DIR = os.path.join(BASE_DIR, ".cli-backups")
KEYCHAIN_ACCOUNT = "aihub"
LOGS_DIR = os.path.join(BASE_DIR, "logs")
UPLOAD_DIR = os.path.join(BASE_DIR, "uploads")
ASSETS_FILE = os.path.join(BASE_DIR, "assets.json")
ASSETS_INDEX_FILE = os.path.join(BASE_DIR, "assets.index.json")
ASSETS_SNAPSHOT_DIR = os.path.join(BASE_DIR, "assets.snapshots")
ASSETS_CLEANUP_LOG_FILE = os.path.join(BASE_DIR, "assets.cleanup-log.json")
# 默认只扫开发目录；~/Documents、~/Desktop、~/Downloads 等个人目录需用户在扫描弹窗里显式填写
DEFAULT_SCAN_ROOTS = ["~/code", "~/Projects", "~/workspace"]

# 保证能调用 brew / claude / openclaw
ENV = dict(os.environ)
ENV["PATH"] = "/opt/homebrew/bin:/usr/local/bin:" + ENV.get("PATH", "/usr/bin:/bin")
ENV["HOMEBREW_NO_AUTO_UPDATE"] = "1"

# 启动/试运行使用的 shell 参数：
# 默认沿用登录 shell（-lc），因为 fnm / nvm / sdkman 的初始化常写在 ~/.zshrc，
# 移除后会导致版本管理工具失效；设置 AIHUB_SHELL_NOLOGIN=1 可切到非登录 shell（-c），
# 避免用户 dotfiles 污染执行环境、提升跨机器可复现性。
USE_LOGIN_SHELL = os.environ.get("AIHUB_SHELL_NOLOGIN") != "1"


def shell_args():
    return ["-lc"] if USE_LOGIN_SHELL else ["-c"]

DEFAULT_MODELS = {
    "ollama": "qwen3:8b",
    "claude": "",          # 由「工具」页的全局绑定决定，未绑定时交给 CLI 自身默认值
    "openclaw": "",
}


def port_open(port, host=None):
    """检查端口是否被占用；默认同时探测 IPv4 / IPv6 回环，避免漏判。"""
    for addr in ([host] if host else ("127.0.0.1", "::1")):
        try:
            with socket.create_connection((addr, port), timeout=0.3):
                return True
        except OSError:
            continue
    return False


_URL_CACHE = {}
_URL_LOCK = threading.Lock()


def local_url(port, ttl=15):
    """探测本机实际可访问的回环地址，避免 localhost 的 IPv4/IPv6 解析差异。"""
    now = time.time()
    with _URL_LOCK:
        hit = _URL_CACHE.get(port)
        if hit and now - hit[0] < ttl:
            return hit[1]
    url = "http://localhost:%d" % port
    for host, label in (("127.0.0.1", "127.0.0.1"), ("::1", "[::1]")):
        try:
            with socket.create_connection((host, port), timeout=0.2):
                url = "http://%s:%d" % (label, port)
                break
        except OSError:
            continue
    with _URL_LOCK:
        _URL_CACHE[port] = (now, url)
    return url


def collect_status():
    st = {}

    ollama = {"running": port_open(11434), "models": []}
    if ollama["running"]:
        try:
            with urlopen(OLLAMA + "/api/tags", timeout=2) as r:
                ollama["models"] = [m["name"] for m in json.load(r).get("models", [])]
        except Exception:
            pass
    st["ollama"] = ollama

    st["openclaw"] = {"running": port_open(OPENCLAW_PORT)}

    version = ""
    try:
        p = subprocess.run(["claude", "--version"], capture_output=True, text=True,
                           timeout=8, env=ENV)
        version = (p.stdout or "").strip()
    except Exception:
        pass
    st["claude"] = {"running": bool(version), "version": version}
    return st


def run_cmd(args, timeout=180, cwd=None):
    p = subprocess.run(args, capture_output=True, text=True, timeout=timeout,
                       stdin=subprocess.DEVNULL, env=ENV, cwd=cwd or HOME)
    out = (p.stdout or "").strip()
    err = (p.stderr or "").strip()
    return p.returncode, out, err
