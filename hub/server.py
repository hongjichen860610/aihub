from . import status_cache, storage
from . import __version__
from http.server import BaseHTTPRequestHandler
from http.server import ThreadingHTTPServer
from urllib.parse import parse_qs
from urllib.parse import urlparse
import json
import os
import subprocess
import threading
import uuid
import webbrowser
from .assets import (
    assets_job_status,
    assets_payload,
    handle_assets_config,
    handle_assets_ignore,
    handle_assets_note,
    handle_assets_scan,
    handle_assets_tag,
)
from .chat import (
    call_openclaw,
    history_b64_images,
    parse_images,
    prompt_with_images,
    stream_claude,
    stream_ollama,
)
from .cleanup import (
    assets_cleanup_log_payload,
    handle_assets_cleanup,
    handle_assets_undo,
)
from .cli import (
    claude_binding,
    claude_binding_env,
    handle_cli_bind,
    handle_cli_restore,
    handle_cli_verify,
)
from .core import (
    ALLOWED_HOSTS,
    ALLOWED_ORIGINS,
    CSP,
    CSRF_HEADER,
    DEFAULT_MODELS,
    ENV,
    HOME,
    MAX_BODY_BYTES,
    PORT,
    collect_status,
    run_cmd,
)
from .environment import handle_project_import, handle_project_scan
from .github import (
    github_check_update,
    github_job_status,
    handle_github_import,
    handle_github_inspect,
    handle_github_update,
    pick_folder,
)
from .models import (
    claude_account_env,
    claude_models_payload,
    collect_models,
    handle_model_balance,
    handle_model_copy,
    handle_model_delete,
    handle_model_fetch,
    handle_model_save,
    handle_model_test,
)
from .dashboard import overview, search_index
from .agents import inventory, open_switch
from .cli import set_management
from .resources import resources, set_tool
from .pages import AGENTS_PAGE, RESOURCES_PAGE, DASHBOARD_PAGE, ASSETS_PAGE, MODELS_PAGE, PROJECTS_PAGE, TOOLS_PAGE
from .projects import (
    collect_projects,
    handle_project_action,
    handle_project_delete,
    handle_project_save,
    kill_listener_process,
    project_by_id,
    read_log,
    workspace_by_id,
    workspace_list,
)
from .snapshots import (
    handle_assets_snapshot,
    assets_diff_payload,
    assets_snapshots_payload,
    handle_assets_snapshot_delete,
)
from .tools import (
    ai_tools_payload,
    all_ai_tools,
    call_custom_tool,
    call_http_model,
    env_tools_payload,
    handle_env_auto_install,
    handle_env_detect,
    handle_env_ignore,
    handle_env_switch,
    handle_tool_delete,
    handle_tool_save,
    handle_tool_test,
    http_tool_accounts,
)
from .verification import (
    analyze_project_with_ai,
    normalize_provider,
    project_context_block,
    project_snapshot,
    verify_start_command,
)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"

    def log_message(self, *args):
        pass

    def _guard(self, write=False):
        """仅接受本机回环访问；写接口额外校验自定义头、Content-Type 与请求体大小。"""
        host = (self.headers.get("Host") or "").strip().lower()
        if host not in ALLOWED_HOSTS:
            self._json({"error": "非法访问来源"}, 403)
            return False
        origin = (self.headers.get("Origin") or "").strip().lower()
        if origin and origin not in ALLOWED_ORIGINS:
            self._json({"error": "非法访问来源"}, 403)
            return False
        if not write:
            return True
        if (self.headers.get(CSRF_HEADER) or "").strip() != "1":
            self._json({"error": "缺少请求头 %s" % CSRF_HEADER}, 403)
            return False
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if ctype != "application/json":
            self._json({"error": "仅接受 application/json"}, 415)
            return False
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            self._json({"error": "非法请求体"}, 400)
            return False
        if length > MAX_BODY_BYTES:
            self._json({"error": "请求体过大"}, 413)
            return False
        return True

    def do_OPTIONS(self):
        # 不返回任何 CORS 头，跨站预检直接失败
        self._json({"error": "不支持跨域请求"}, 403)

    def _send(self, body, ctype, code=200):
        if isinstance(body, str):
            body = body.encode("utf-8")
        if getattr(self, "command", "") == "POST":
            status_cache.invalidate()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", CSP)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj, code=200):
        self._send(json.dumps(obj, ensure_ascii=False), "application/json; charset=utf-8", code)

    def do_GET(self):
        if not self._guard():
            return
        path = urlparse(self.path).path
        if path in ("/", "/index.html", "/dashboard", "/dashboard.html"):
            self._send(DASHBOARD_PAGE, "text/html; charset=utf-8")
        elif path in ("/agents", "/agents.html"):
            self._send(AGENTS_PAGE, "text/html; charset=utf-8")
        elif path == "/api/agents":
            self._json(inventory())
        elif path in ("/resources", "/resources.html"):
            self._send(RESOURCES_PAGE, "text/html; charset=utf-8")
        elif path == "/api/resources":
            self._json(resources())
        elif path == "/api/dashboard":
            self._json(overview())
        elif path == "/api/search":
            self._json(search_index())
        elif path in ("/projects", "/projects.html"):
            self._send(PROJECTS_PAGE, "text/html; charset=utf-8")
        elif path in ("/models", "/models.html"):
            self._send(MODELS_PAGE, "text/html; charset=utf-8")
        elif path in ("/tools", "/tools.html"):
            self._send(TOOLS_PAGE, "text/html; charset=utf-8")
        elif path in ("/assets", "/assets.html"):
            self._send(ASSETS_PAGE, "text/html; charset=utf-8")
        elif path == "/api/version":
            self._json({"version": __version__})
        elif path == "/api/assets":
            self._json(status_cache.assets.read(assets_payload))
        elif path == "/api/assets/summary":
            self._json(status_cache.assets.read(assets_payload)["summary"])
        elif path == "/api/assets/history":
            self._json({"history": storage.scan_history()})
        elif path == "/api/assets/job":
            q = parse_qs(urlparse(self.path).query)
            self._json(assets_job_status((q.get("id") or [""])[0]))
        elif path == "/api/assets/snapshots":
            self._json(assets_snapshots_payload())
        elif path == "/api/assets/diff":
            q = parse_qs(urlparse(self.path).query)
            self._json(assets_diff_payload((q.get("base") or [""])[0],
                                           (q.get("target") or [""])[0]))
        elif path == "/api/assets/cleanup-log":
            self._json(assets_cleanup_log_payload())
        elif path == "/api/status":
            self._json(collect_status())
        elif path == "/api/ai/tools":
            self._json(status_cache.tools.read(ai_tools_payload))
        elif path == "/api/env/status":
            self._json(status_cache.environment.read(env_tools_payload))
        elif path == "/api/models":
            self._json(collect_models())
        elif path == "/api/claude/models":
            self._json(claude_models_payload())
        elif path == "/api/projects":
            self._json(status_cache.projects.read(collect_projects))
        elif path == "/api/workspaces":
            self._json({"workspaces": workspace_list()})
        elif path == "/api/projects/log":
            q = parse_qs(urlparse(self.path).query)
            p = project_by_id((q.get("id") or [""])[0])
            if p:
                self._json(read_log(p, previous=(q.get("previous") or [""])[0]))
            else:
                self._json({"error": "项目不存在"}, 404)
        elif path == "/api/github/job":
            q = parse_qs(urlparse(self.path).query)
            self._json(github_job_status((q.get("id") or [""])[0]))
        else:
            self._json({"error": "not found"}, 404)

    def do_POST(self):
        if not self._guard(write=True):
            return
        length = int(self.headers.get("Content-Length") or 0)
        try:
            payload = json.loads(self.rfile.read(length) or b"{}")
        except Exception:
            payload = {}

        if self.path == "/api/service":
            self._json(handle_service(payload))
        elif self.path == "/api/models/save":
            self._json(handle_model_save(payload))
        elif self.path == "/api/models/delete":
            self._json(handle_model_delete(payload))
        elif self.path == "/api/models/copy":
            self._json(handle_model_copy(payload))
        elif self.path == "/api/models/fetch":
            self._json(handle_model_fetch(payload))
        elif self.path == "/api/models/balance":
            self._json(handle_model_balance(payload))
        elif self.path == "/api/models/test":
            self._json(handle_model_test(payload))
        elif self.path == "/api/ai/tools/save":
            self._json(handle_tool_save(payload))
        elif self.path == "/api/ai/tools/delete":
            self._json(handle_tool_delete(payload))
        elif self.path == "/api/ai/tools/test":
            self._json(handle_tool_test(payload))
        elif self.path == "/api/env/detect":
            self._json(handle_env_detect(payload))
        elif self.path == "/api/resources/tool":
            self._json(set_tool(payload))
        elif self.path == "/api/env/switch":
            self._json(handle_env_switch(payload))
        elif self.path == "/api/env/ignore":
            self._json(handle_env_ignore(payload))
        elif self.path == "/api/env/auto-install":
            self._json(handle_env_auto_install(payload))
        elif self.path == "/api/agents/management":
            self._json(set_management(payload))
        elif self.path == "/api/agents/open-switch":
            self._json(open_switch())
        elif self.path == "/api/clis/bind":
            self._json(handle_cli_bind(payload))
        elif self.path == "/api/clis/restore":
            self._json(handle_cli_restore(payload))
        elif self.path == "/api/clis/verify":
            self._json(handle_cli_verify(payload))
        elif self.path == "/api/openapp":
            self._json(handle_openapp(payload))
        elif self.path == "/api/projects/save":
            self._json(handle_project_save(payload))
        elif self.path == "/api/projects/delete":
            self._json(handle_project_delete(payload))
        elif self.path == "/api/projects/action":
            self._json(handle_project_action(payload))
        elif self.path == "/api/ports/kill":
            self._json(kill_listener_process(payload.get("pid"), payload.get("stamp"), payload.get("port")))
        elif self.path == "/api/projects/scan":
            self._json(handle_project_scan(payload))
        elif self.path == "/api/assets/scan":
            self._json(handle_assets_scan(payload))
        elif self.path == "/api/assets/config":
            self._json(handle_assets_config(payload))
        elif self.path == "/api/assets/ignore":
            self._json(handle_assets_ignore(payload))
        elif self.path == "/api/assets/tag":
            self._json(handle_assets_tag(payload))
        elif self.path == "/api/assets/note":
            self._json(handle_assets_note(payload))
        elif self.path == "/api/assets/snapshot":
            self._json(handle_assets_snapshot(payload))
        elif self.path == "/api/assets/snapshot/delete":
            self._json(handle_assets_snapshot_delete(payload))
        elif self.path == "/api/assets/cleanup":
            self._json(handle_assets_cleanup(payload))
        elif self.path == "/api/assets/undo":
            self._json(handle_assets_undo(payload))
        elif self.path == "/api/projects/import":
            self._json(handle_project_import(payload))
        elif self.path == "/api/github/inspect":
            self._json(handle_github_inspect(payload))
        elif self.path == "/api/github/import":
            self._json(handle_github_import(payload))
        elif self.path == "/api/github/check-update":
            self._json(github_check_update(payload))
        elif self.path == "/api/github/update":
            self._json(handle_github_update(payload))
        elif self.path == "/api/system/pick-folder":
            self._json(pick_folder(payload))
        elif self.path == "/api/projects/analyze":
            self._json(analyze_project_with_ai(payload))
        elif self.path == "/api/projects/verify":
            self._json(verify_start_command(payload))
        elif self.path == "/api/chat":
            self.handle_chat(payload)
        else:
            self._json({"error": "not found"}, 404)

    # SSE：先发头，再逐条推送
    def handle_chat(self, payload):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()

        def emit(event, data):
            chunk = "event: %s\ndata: %s\n\n" % (event, json.dumps(data, ensure_ascii=False))
            self.wfile.write(chunk.encode("utf-8"))
            self.wfile.flush()

        provider, account_id, model_id = normalize_provider(payload)
        message = payload.get("message", "")
        history = payload.get("history") or []
        model = model_id or payload.get("model") or DEFAULT_MODELS.get(provider, "")
        multi = bool(payload.get("multi"))
        session = payload.get("session") or ""

        # 诊断面板必须绑定项目：没有项目就不接受对话
        pid = str(payload.get("project") or "").strip()
        raw = project_by_id(pid) if pid else None
        if not raw:
            emit("error", {"message": "诊断面板需要绑定项目：请从项目卡片的「诊断」进入"})
            return
        project = project_snapshot(pid)
        if not project:
            emit("error", {"message": "项目不存在：%s" % pid})
            return

        # 同一分组（如 api + frontend）共用仓库根目录，让模型能读到完整代码
        workdir = project["path"]
        wid = str(payload.get("workspace") or "").strip()
        ws = workspace_by_id(wid) if wid else None
        if ws and os.path.isdir(ws.get("path") or ""):
            workdir = ws["path"]
        if not os.path.isdir(workdir):
            emit("error", {"message": "项目目录不存在：%s" % workdir})
            return
        readonly = True
        context = project_context_block(project)
        emit("context", {
            "id": project["id"],
            "name": project["name"],
            "path": workdir,
            "status": "运行中" if project.get("running") else "已停止",
            "ports": project.get("ports") or [],
            "issues": (project.get("env") or {}).get("issues") or [],
        })

        # 工具没装就给出明确原因，而不是让调用直接失败
        tools = {t["id"]: t for t in all_ai_tools()}
        avail = {k for k, t in tools.items() if t["available"]}
        if provider == "http":
            if account_id not in {a["account"] for a in http_tool_accounts()}:
                emit("error", {"message": "模型页里没有可用的兼容账号（需要启用、填好 Base URL、API Key 和模型）"})
                return
        elif provider not in avail:
            tool = tools.get(provider) or {}
            emit("error", {"message": "未检测到 %s（%s）" %
                                      (tool.get("label") or provider,
                                       tool.get("hint") or "请检查安装")})
            return

        # 模型来源：手动指定账号优先；否则使用「工具」页的全局绑定
        env_extra = None
        account_id = account_id or str(payload.get("claudeAccount") or "").strip()
        if provider == "claude":
            if account_id:
                env_extra, model_err = claude_account_env(account_id)
                if model_err:
                    emit("error", {"message": model_err})
                    return
            elif claude_binding():
                bound_env, bound_model, bound_err = claude_binding_env()
                if bound_err:
                    emit("error", {"message": "全局绑定不可用：%s。可到「工具」页重新选择模型" % bound_err})
                    return
                env_extra = bound_env
                if not model_id and not payload.get("model"):
                    model = bound_model

        # 图片：Ollama 直接随消息发 base64，Claude / OpenClaw 落盘后在提示词里给路径
        images, img_err = parse_images(payload)
        if img_err:
            emit("error", {"message": img_err})
            return

        # 告知前端这次实际调用的后端，用于在 AI 回复前标注工具来源
        if provider == "http":
            acc = next((a for a in http_tool_accounts() if a["account"] == account_id), None)
            backend = {"id": "http", "label": (acc or {}).get("vendor") or "兼容账号"}
        else:
            backend = {"id": provider,
                       "label": (tools.get(provider) or {}).get("label") or provider}
        emit("meta", {"backend": backend})

        try:
            if provider == "ollama":
                msgs = [{"role": "system", "content": context}]
                if multi:
                    for h in history if isinstance(history, list) else []:
                        if not isinstance(h, dict):
                            continue
                        m = {"role": h.get("role") or "user", "content": h.get("content") or ""}
                        imgs = history_b64_images(h)
                        if imgs:
                            m["images"] = imgs
                        msgs.append(m)
                m = {"role": "user",
                     "content": message or ("请描述这张图片" if images else message)}
                if images:
                    m["images"] = [img["b64"] for img in images]
                msgs.append(m)
                stream_ollama(model, msgs, emit)
                emit("done", {"session": ""})

            elif provider == "claude":
                sid, err = stream_claude(model, prompt_with_images(context + "\n\n" + message, images),
                                         session if multi else "",
                                         workdir, readonly, emit, env_extra)
                if err:
                    emit("error", {"message": err})
                else:
                    emit("done", {"session": sid or ""})

            elif provider == "openclaw":
                sid = session if (multi and session) else "aihub-" + uuid.uuid4().hex[:8]
                text, sid, err = call_openclaw(
                    prompt_with_images(context + "\n\n" + message, images), sid)
                if err:
                    emit("error", {"message": err})
                else:
                    emit("delta", {"text": text})
                    emit("done", {"session": sid})

            elif provider.startswith("custom:"):
                tool = tools.get(provider) or {}
                text, err = call_custom_tool(
                    tool, prompt_with_images(context + "\n\n" + message, images), workdir)
                if err:
                    emit("error", {"message": err})
                else:
                    emit("delta", {"text": text})
                    emit("done", {"session": ""})

            elif provider == "http":
                msgs = []
                if multi:
                    for h in history if isinstance(history, list) else []:
                        if not isinstance(h, dict):
                            continue
                        msgs.append({"role": h.get("role") or "user",
                                     "content": h.get("content") or ""})
                msgs.append({"role": "user", "content": message or "请说明这个项目当前的问题"})
                text, _, err = call_http_model(account_id, model_id or model, "",
                                               system=context, messages=msgs, timeout=180)
                if err:
                    emit("error", {"message": err})
                else:
                    emit("delta", {"text": text})
                    emit("done", {"session": ""})

            else:
                emit("error", {"message": "未知后端：%s" % provider})
        except Exception as exc:
            try:
                emit("error", {"message": str(exc)[:400]})
            except Exception:
                pass


def handle_service(payload):
    name = payload.get("name")
    action = payload.get("action")
    cmds = {
        ("ollama", "start"): ["brew", "services", "start", "ollama"],
        ("ollama", "stop"): ["brew", "services", "stop", "ollama"],
        ("ollama", "restart"): ["brew", "services", "restart", "ollama"],
        ("openclaw", "start"): ["openclaw", "gateway", "start"],
        ("openclaw", "stop"): ["openclaw", "gateway", "stop"],
        ("openclaw", "restart"): ["openclaw", "gateway", "restart"],
    }
    args = cmds.get((name, action))
    if not args:
        return {"ok": False, "message": "不支持的操作：%s %s" % (name, action)}
    try:
        code, out, err = run_cmd(args, timeout=120)
        return {"ok": code == 0, "message": (out or err)[-300:]}
    except Exception as exc:
        return {"ok": False, "message": str(exc)}


def handle_openapp(payload):
    name = payload.get("name")
    try:
        if name == "openclaw":
            subprocess.Popen(["openclaw", "dashboard"], env=ENV, cwd=HOME,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        else:
            cmd = "ollama run qwen3:8b" if name == "ollama" else "claude"
            subprocess.Popen(
                ["osascript",
                 "-e", 'tell application "Terminal" to do script "%s"' % cmd,
                 "-e", 'tell application "Terminal" to activate'],
                env=ENV, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return {"ok": True, "message": "已打开"}
    except Exception as exc:
        return {"ok": False, "message": str(exc)}


def main():
    server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    storage.initialize()
    url = "http://127.0.0.1:%d" % PORT
    print("AI Hub %s 已启动：%s" % (__version__, url))
    print("按 Ctrl+C 退出")
    threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n已退出")
