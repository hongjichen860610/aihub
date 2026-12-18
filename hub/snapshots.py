import time
from .storage import write_json_file
import os
import re
from .assets import (
    _apply_user_meta,
    _load_assets_index,
    assets_payload,
    assets_summary,
    ensure_evidence,
    load_assets_config,
)
from .core import ASSETS_SNAPSHOT_DIR
from .storage import load_json_file


# ---- 快照差异（P1）----

SNAPSHOT_NAME_RE = re.compile(r"^\d{8}-\d{6}(?:-\d+)?\.json$")
DIFF_MIN_SIZE_DELTA = 1024  # 小于 1KB 的大小变化视为噪声
DIFF_FIELDS = (
    ("size", "大小"), ("file_count", "文件数"), ("name", "名称"),
    ("category", "类别"), ("path", "路径"), ("source", "来源"),
    ("status", "状态"), ("ai_related", "AI 相关"), ("in_aihub", "aihub 收录"),
    ("reclaimable_size", "可回收大小"), ("reclaim_label", "回收建议"),
    ("tags", "标签"), ("note", "备注"), ("ignored", "已忽略"),
)
DIFF_BRIEF_KEYS = ("id", "name", "category", "path", "size", "file_count",
                   "source", "status", "ai_related", "in_aihub", "tags",
                   "note", "ignored", "created", "modified")


def _snapshot_path(name):
    """只允许访问 assets.snapshots/ 下约定格式的文件，避免路径穿越。"""
    base = os.path.basename(str(name or ""))
    if not SNAPSHOT_NAME_RE.match(base):
        return ""
    return os.path.join(ASSETS_SNAPSHOT_DIR, base)


def _snapshot_items(name):
    """返回 (items, timestamp)；快照不存在或损坏时 items 为 None。"""
    if name == "current":
        idx = _load_assets_index()
        cfg = load_assets_config()
        items = [ensure_evidence(_apply_user_meta(dict(i), cfg))
                 for i in idx["items"] if isinstance(i, dict)]
        return items, float(idx.get("updated") or 0)
    path = _snapshot_path(name)
    if not path or not os.path.isfile(path):
        return None, 0
    try:
        snap = load_json_file(path, {})
        raw = snap.get("items") or []
        return [ensure_evidence(dict(i)) for i in raw if isinstance(i, dict)], \
            float(snap.get("created") or 0)
    except Exception:
        return None, 0


def assets_snapshots_payload():
    out = []
    if os.path.isdir(ASSETS_SNAPSHOT_DIR):
        for name in sorted(os.listdir(ASSETS_SNAPSHOT_DIR), reverse=True):
            path = _snapshot_path(name)
            if not path or not os.path.isfile(path):
                continue
            try:
                st = os.stat(path)
                snap = load_json_file(path, {})
                items = snap.get("items") or []
                summary = snap.get("summary") or assets_summary(items)
                out.append({
                    "name": name,
                    "created": float(snap.get("created") or st.st_mtime),
                    "count": len(items),
                    "total_size": int(summary.get("total_size") or 0),
                    "file_size": int(st.st_size),
                })
            except Exception:
                continue
    return {"ok": True, "snapshots": out, "limit": 20}


def handle_assets_snapshot_delete(payload):
    name = str(payload.get("name") or "")
    path = _snapshot_path(name)
    if not path:
        return {"ok": False, "message": "快照名称不合法"}
    if not os.path.isfile(path):
        return {"ok": False, "message": "快照不存在"}
    try:
        os.remove(path)
        return {"ok": True, "message": "快照已删除"}
    except OSError as exc:
        return {"ok": False, "message": "删除失败：%s" % str(exc)[:200]}


def _diff_value(rec, field):
    value = rec.get(field)
    if field == "tags":
        return ",".join(str(x) for x in (value or []))
    if field in ("size", "file_count", "reclaimable_size"):
        return int(value or 0)
    if field in ("ai_related", "in_aihub", "ignored"):
        return bool(value)
    return str(value or "")


def _asset_diff_changes(before, after):
    changes = []
    for field, label in DIFF_FIELDS:
        old_v = _diff_value(before, field)
        new_v = _diff_value(after, field)
        if field == "size":
            delta = new_v - old_v
            if delta:
                changes.append({"field": field, "label": label,
                                "before": old_v, "after": new_v, "delta": delta})
        elif old_v != new_v:
            changes.append({"field": field, "label": label,
                            "before": old_v, "after": new_v})
    size_delta = next((c["delta"] for c in changes if c["field"] == "size"), 0)
    return changes, size_delta


def _diff_brief(rec):
    if not rec:
        return None
    return {k: rec.get(k) for k in DIFF_BRIEF_KEYS}


def _diff_row(kind, asset_id, before, after, changes=None, delta=0):
    main = after or before or {}
    return {
        "id": asset_id,
        "kind": kind,
        "name": main.get("name") or os.path.basename(str(main.get("path") or "")) or asset_id,
        "category": main.get("category") or "other",
        "path": main.get("path") or "",
        "delta": int(delta or 0),
        "before": _diff_brief(before),
        "after": _diff_brief(after),
        "changes": (changes or [])[:16],
    }


def assets_diff_payload(base=None, target=None):
    """对比两个快照（或快照与当前清单）；base 为旧，target 为新。"""
    base = str(base or "current")
    target = str(target or "current")
    if base == target:
        return {"ok": False, "message": "请选择两个不同的对比对象"}
    old_items, old_ts = _snapshot_items(base)
    new_items, new_ts = _snapshot_items(target)
    if old_items is None:
        return {"ok": False, "message": "基准快照不存在或已损坏"}
    if new_items is None:
        return {"ok": False, "message": "对比快照不存在或已损坏"}

    def index(items):
        out = {}
        for it in items:
            rid = str(it.get("id") or it.get("path") or it.get("name") or "")
            if rid:
                out[rid] = it
        return out

    def visible_total(items):
        return sum(int(i.get("size") or 0) for i in items if not i.get("ignored"))

    if old_items and new_items and any("scan_state" not in i for i in old_items) != any("scan_state" not in i for i in new_items):
        return {"ok": False, "message": "统计口径已升级，请选择两份同版本快照"}
    old_map, new_map = index(old_items), index(new_items)
    summary = {"added": 0, "removed": 0, "increased": 0, "decreased": 0,
               "changed": 0, "added_size": 0, "removed_size": 0,
               "total_before": visible_total(old_items),
               "total_after": visible_total(new_items)}
    rows = []
    for rid, before in old_map.items():
        after = new_map.get(rid)
        if after is None:
            summary["removed"] += 1
            summary["removed_size"] += int(before.get("size") or 0)
            rows.append(_diff_row("removed", rid, before, None))
            continue
        changes, delta = _asset_diff_changes(before, after)
        size_change = any(c["field"] == "size" for c in changes)
        if size_change and abs(delta) >= DIFF_MIN_SIZE_DELTA:
            kind = "increased" if delta > 0 else "decreased"
        elif changes:
            kind = "changed"
        else:
            continue
        summary[kind] += 1
        rows.append(_diff_row(kind, rid, before, after, changes, delta))
    for rid, after in new_map.items():
        if rid in old_map:
            continue
        summary["added"] += 1
        summary["added_size"] += int(after.get("size") or 0)
        rows.append(_diff_row("added", rid, None, after, delta=after.get("size") or 0))
    summary["size_delta"] = summary["total_after"] - summary["total_before"]
    rows.sort(key=lambda r: abs(r.get("delta") or 0), reverse=True)
    return {
        "ok": True, "base": base, "target": target,
        "base_time": old_ts, "target_time": new_ts,
        "summary": summary, "rows": rows[:1000],
        "truncated": len(rows) > 1000,
        "min_delta": DIFF_MIN_SIZE_DELTA,
    }


def handle_assets_snapshot(payload):
    idx = assets_payload()
    if not idx["items"]:
        return {"ok": False, "message": "还没有扫描结果，无法保存快照"}
    try:
        os.makedirs(ASSETS_SNAPSHOT_DIR, exist_ok=True)
        base_name = time.strftime("%Y%m%d-%H%M%S")
        name = base_name + ".json"
        path = os.path.join(ASSETS_SNAPSHOT_DIR, name)
        suffix = 1
        while os.path.exists(path):
            name = base_name + "-%d.json" % suffix
            path = os.path.join(ASSETS_SNAPSHOT_DIR, name)
            suffix += 1
        write_json_file(path, {
            "created": time.time(),
            "summary": idx.get("summary") or assets_summary(idx["items"]),
            "items": idx["items"],
        })
        snaps = sorted(n for n in os.listdir(ASSETS_SNAPSHOT_DIR) if SNAPSHOT_NAME_RE.fullmatch(n))
        for old in snaps[:-20]:
            try:
                os.remove(os.path.join(ASSETS_SNAPSHOT_DIR, old))
            except OSError:
                pass
        return {"ok": True, "name": name, "message": "快照已保存"}
    except Exception as exc:
        return {"ok": False, "message": "保存快照失败：%s" % str(exc)[:200]}
