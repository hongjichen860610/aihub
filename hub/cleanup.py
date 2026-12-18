from hub import safety
import os
import re
import time
import uuid
from .assets import (
    _apply_user_meta,
    _load_assets_index,
    handle_assets_scan,
    load_assets_config,
)
from .core import ASSETS_CLEANUP_LOG_FILE, BASE_DIR, HOME
from .projects import normalize_path, is_under, list_listeners, pids_cwd
from .storage import load_runtime
from .storage import load_json_file, write_json_file


# ---- P2 / FR-15：清理建议落地为动作（废纸篓 + 审计 + 撤销）----

CLEANUP_MAX_BATCH = 10       # 单批最多 10 项，避免一次性大范围操作
CLEANUP_ALLOW_LEVELS = ("safe", "caution")
# 系统关键目录与 aihub 自身数据永不清理；这些路径前缀命中即拒绝
CLEANUP_FORBIDDEN_PREFIXES = (
    "/", "/System", "/Library", "/usr", "/bin", "/sbin", "/etc", "/var", "/opt/homebrew",
    os.path.join(HOME, ".Trash"),
    BASE_DIR,
)


def _load_cleanup_log():
    data = load_json_file(ASSETS_CLEANUP_LOG_FILE, {})
    if not isinstance(data, dict) or not isinstance(data.get("entries"), list):
        return {"version": 1, "entries": []}
    return data


def _save_cleanup_log(data):
    entries = data.get("entries") or []
    data["entries"] = entries[-500:]
    write_json_file(ASSETS_CLEANUP_LOG_FILE, data)


def _cleanup_forbidden(path):
    """路径落在系统关键点或 aihub 自身目录时拒绝清理。"""
    p = os.path.realpath(normalize_path(path))
    if not p:
        return True, "路径为空"
    if p == HOME or p == "/":
        return True, "禁止清理用户主目录或根目录"
    for prefix in CLEANUP_FORBIDDEN_PREFIXES:
        pref = os.path.realpath(prefix)
        if p == pref or p.startswith(pref + os.sep):
            return True, "禁止清理系统或 aihub 自身目录：%s" % prefix
    return False, ""


def _cleanup_asset_check(rec):
    """清理前的安全关卡：等级、运行状态、被依赖、用户标记、路径白名单。"""
    if not isinstance(rec, dict):
        return False, "资产不存在"
    level = rec.get("reclaim_level")
    if level not in CLEANUP_ALLOW_LEVELS:
        return False, "该资产不建议回收（%s），不能清理" % (rec.get("reclaim_label") or "不建议回收")
    if rec.get("status") == "running":
        return False, "资产正在运行，禁止清理"
    if (int(rec.get("shared_with") or 0) > 1) or rec.get("parents"):
        return False, "该目录被多个项目引用，禁止清理"
    if rec.get("in_aihub") and rec.get("category") != "dependency":
        return False, "aihub 已登记的资产，禁止清理"
    if rec.get("ignored"):
        return False, "已标记忽略的资产不参与清理"
    path = rec.get("real_path") or rec.get("path") or ""
    if rec.get("scan_state") != "complete" or rec.get("nested_assets"):
        return False, "需完整扫描且不能包含其他资产"
    if not rec.get("reclaimable_size"):
        return False, "未发现可独占回收的空间"
    if not rec.get("identity") or safety.identity(path) != rec["identity"]:
        return False, "身份缺失或路径已变更，请重新扫描"
    if rec.get("path") and os.path.abspath(rec["path"]) != path:
        return False, "不能清理链接路径"
    if not os.path.exists(path):
        return False, "路径已不存在，无需清理"
    blocked, reason = _cleanup_forbidden(path)
    if blocked:
        return False, reason
    return True, ""


def project_active(parent):
    if not parent:
        return False
    for entry in load_runtime().values():
        if isinstance(entry, dict) and safety.owned(entry, {"path": parent}):
            return True
    listeners = list_listeners(force=True)
    return any(is_under(cwd, parent) for cwd in pids_cwd([x["pid"] for x in listeners]).values())


def trash_target(path, operation):
    return os.path.join(HOME, ".Trash", operation + "-" + os.path.basename(path))


def assets_cleanup_log_payload():
    data = _load_cleanup_log()
    entries = data.get("entries") or []
    return {"ok": True, "entries": list(reversed(entries)), "count": len(entries),
            "max_batch": CLEANUP_MAX_BATCH}


@safety.serialized(safety.trash_lock)
def handle_assets_cleanup(payload):
    ids = payload.get("ids") or []
    if isinstance(ids, str):
        ids = [ids]
    ids = [str(x) for x in ids if str(x).strip()]
    if not ids:
        return {"ok": False, "message": "请先选择要清理的资产"}
    if len(ids) > CLEANUP_MAX_BATCH:
        return {"ok": False, "message": "每批最多清理 %d 项，请分批操作" % CLEANUP_MAX_BATCH}
    idx = _load_assets_index()
    by_id = {i.get("id"): i for i in idx["items"] if isinstance(i, dict)}
    cfg = load_assets_config()
    log = _load_cleanup_log()
    results, changed = [], False
    for asset_id in ids:
        rec = _apply_user_meta(by_id.get(asset_id) or {}, cfg)
        ok, reason = _cleanup_asset_check(rec)
        if ok and project_active(rec.get("parent")):
            ok, reason = False, "所属项目仍在运行，请先停止项目"
        if not ok:
            results.append({"id": asset_id, "name": rec.get("name") or asset_id,
                            "ok": False, "message": reason})
            log["entries"].append({
                "id": "c-" + uuid.uuid4().hex[:8], "time": time.time(),
                "action": "cleanup", "asset_id": asset_id,
                "name": rec.get("name") or asset_id, "path": rec.get("path") or "",
                "size": int(rec.get("size") or 0),
                "level": rec.get("reclaim_level") or "", "ok": False, "message": reason,
                "undone": False,
            })
            continue
        path = rec.get("real_path") or rec.get("path")
        operation = "c-" + uuid.uuid4().hex
        target = trash_target(path, operation)

        log["entries"].append({
            "id": operation, "trash_path": target, "identity": rec.get("identity"), "time": time.time(),
            "action": "cleanup", "asset_id": asset_id, "name": rec.get("name") or asset_id,
            "path": path, "size": int(rec.get("size") or 0),
            "level": rec.get("reclaim_level") or "", "ok": False, "message": "操作未确认，请核对废纸篓",
            "undone": False,
        })
        _save_cleanup_log(log)
        moved, msg = safety.move_exact(path, target, rec.get("identity"))
        if moved:
            msg = "已移入废纸篓"
        log["entries"][-1].update(ok=moved, message=msg)
        results.append({"id": asset_id, "name": rec.get("name") or asset_id,
                        "ok": moved, "message": msg})
        if moved:
            _save_cleanup_log(log)
            changed = True
    _save_cleanup_log(log)
    if changed:
        handle_assets_scan({})
    success = sum(1 for r in results if r["ok"])
    return {"ok": success > 0, "results": results, "success": success,
            "message": "已清理 %d 项，跳过 %d 项" % (success, len(results) - success)}


@safety.serialized(safety.trash_lock)
def handle_assets_undo(payload):
    entry_id = str(payload.get("id") or "")
    if not entry_id:
        return {"ok": False, "message": "缺少审计记录 ID"}
    log = _load_cleanup_log()
    entry = next((e for e in log["entries"]
                  if e.get("id") == entry_id and e.get("action") == "cleanup"
                  and e.get("ok") and not e.get("undone")), None)
    if not entry:
        return {"ok": False, "message": "记录不存在或已撤销"}
    path = str(entry.get("path") or "")
    blocked, reason = _cleanup_forbidden(path)
    if blocked:
        return {"ok": False, "message": reason}
    target = trash_target(path, entry_id)
    if not re.fullmatch(r"c-[a-f0-9]{32}", entry_id) or entry.get("trash_path") != target:
        return {"ok": False, "message": "旧记录无法唯一定位，请手动还原"}
    ok, msg = safety.move_exact(target, path, entry.get("identity"))
    if ok:
        msg = "已从废纸篓还原"
        entry["undone"] = True
        entry["undo_time"] = time.time()
        _save_cleanup_log(log)
        handle_assets_scan({})
    return {"ok": ok, "message": msg}
