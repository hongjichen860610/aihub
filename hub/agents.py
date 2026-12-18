"""Local Agent inventory. Discovery never executes candidate binaries."""
import json
import os
from pathlib import Path
import plistlib
import re
import shutil
import subprocess
import time
from xml.parsers.expat import ExpatError

from .cli import claude_settings_drift, claude_shell_conflicts, external_management
from .core import ENV, HOME
from .storage import load_projects

# id, display name, CLI, app bundle names, default config file or data directory
CATALOG = (
    ("claude", "Claude Code", "claude", (), ".claude/settings.json"),
    ("codex", "Codex", "codex", ("Codex",), ".codex/config.toml"),
    ("gemini", "Gemini CLI", "gemini", (), ".gemini/settings.json"),
    ("opencode", "OpenCode", "opencode", ("OpenCode",), ".config/opencode/opencode.json"),
    ("openclaw", "OpenClaw", "openclaw", ("OpenClaw",), ".openclaw/openclaw.json"),
    ("ollama", "Ollama", "ollama", ("Ollama",), ".ollama"),
    ("cursor", "Cursor", "cursor", ("Cursor",), "Library/Application Support/Cursor/User/settings.json"),
    ("trae", "Trae", "trae", ("Trae", "Trae CN"), "Library/Application Support/Trae/User/settings.json"),
    ("workbuddy", "WorkBuddy", "workbuddy", ("WorkBuddy",), ".workbuddy"),
    ("codebuddy", "CodeBuddy", "codebuddy", ("CodeBuddy",), ".codebuddy"),
)
SWITCH = ("cc-switch", "CC Switch", "", ("CC Switch",), ".cc-switch")
APP_DIRS = (Path("/Applications"), Path(HOME) / "Applications")
BUNDLED_CODEX = "ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex"


def bundle(names):
    return next((root / (name + ".app") for root in APP_DIRS for name in names
                 if (root / (name + ".app") / "Contents/Info.plist").is_file()), None)


def binary(command):
    if not command:
        return None
    search = [s for s in ENV.get("PATH", "").split(":") if s.startswith("/")]
    search.extend(str(Path(HOME) / x) for x in (".local/bin", ".npm-global/bin", ".opencode/bin", ".bun/bin"))
    found = shutil.which(command, path=os.pathsep.join(search))
    if found:
        return Path(found)
    if command == "codex":
        return next((d / BUNDLED_CODEX for d in APP_DIRS if (d / BUNDLED_CODEX).is_file()), None)
    return None


def version_of(app, exe):
    if app:
        try:
            with (app / "Contents/Info.plist").open("rb") as f:
                metadata = plistlib.load(f)
                if isinstance(metadata, dict) and metadata.get("CFBundleShortVersionString"):
                    return str(metadata["CFBundleShortVersionString"])[:64]
        except (ValueError, OSError, plistlib.InvalidFileException, ExpatError):
            pass
    if exe:
        # Native release paths and npm package metadata, without running --version.
        real = exe.resolve()
        for part in [real.name, *[p.name for p in list(real.parents)[:3]]]:
            if re.fullmatch(r"v?\d+\.\d+\.\d+[.\w-]*", part):
                return part
        for parent in list(real.parents)[:3]:
            manifest = parent / "package.json"
            try:
                if manifest.is_file() and manifest.stat().st_size < 512000:
                    package = json.loads(manifest.read_text(encoding="utf8"))
                    if isinstance(package, dict) and exe.name in str(package.get("name", "")).lower():
                        return str(package.get("version") or "")[:64]
            except (ValueError, OSError):
                continue
    return ""


def processes():
    try:
        raw = subprocess.check_output(["/bin/ps", "-axo", "pid=,comm="], text=True,
                                      errors="replace", timeout=4, stderr=subprocess.DEVNULL)
        return [(pid, cmd) for line in raw.splitlines() if len(line.split(None, 1)) == 2
                for pid, cmd in [line.split(None, 1)] if pid.isdigit()]
    except (OSError, subprocess.SubprocessError):
        return None


def describe(spec, running, projects):
    aid, label, cmd, names, config = spec
    app, exe = bundle(names), binary(cmd)
    if aid == "trae" and app and app.name == "Trae CN.app":
        config = config.replace("/Trae/", "/Trae CN/")
    path = Path(HOME) / config
    if aid == "codex" and ENV.get("CODEX_HOME"):
        path = Path(ENV["CODEX_HOME"]) / "config.toml"
    if aid == "opencode" and not path.exists() and path.with_suffix(".jsonc").exists():
        path = path.with_suffix(".jsonc")
    try:
        st = path.stat()
        config_state = "目录存在" if path.is_dir() else "文件存在"
        modified = st.st_mtime
    except OSError as exc:
        config_state = "未找到" if isinstance(exc, FileNotFoundError) else "无法访问"
        modified = None
    matches = {n.lower() for n in (*names, cmd, aid) if n}
    pids = None if running is None else [
        pid for pid, proc in running if Path(proc).name.lower() in matches
        or (app and proc.startswith(str(app) + "/Contents/MacOS/"))]
    try:
        size = exe.stat().st_size if exe else None
        version = version_of(app, exe)
    except (OSError, RuntimeError):
        size, version = None, ""
    return dict(id=aid, name=label, app=str(app or ""), cli=str(exe or ""), version=version,
                config=str(path), config_state=config_state, modified=modified, binary_bytes=size,
                pids=pids, projects=[{"id": p["id"], "name": p.get("name") or p["id"]}
                                     for p in projects if aid in (p.get("linked_tools") or [])])


def inventory():
    running, projects = processes(), load_projects()
    drift = claude_settings_drift()
    return {"agents": [describe(spec, running, projects) for spec in CATALOG],
            "switch": describe(SWITCH, running, []), "external": external_management(),
            "drift": {"state": drift["state"], "keys": drift["keys"]},
            "conflicts": claude_shell_conflicts(), "updated": time.time()}


def open_switch():
    app = bundle(SWITCH[3])
    if not app:
        return {"ok": False, "message": "未发现 CC Switch.app"}
    try:
        subprocess.run(["/usr/bin/open", str(app)], timeout=8, check=True, capture_output=True)
        return {"ok": True, "message": "已请求打开 CC Switch"}
    except (OSError, subprocess.SubprocessError):
        return {"ok": False, "message": "打开失败，请检查应用是否可用"}
