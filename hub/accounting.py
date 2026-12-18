"""Attribute each regular inode once, deepest root first, then lexical path."""
import os
import stat
import time


def measure(items, max_files=20000, max_seconds=10):
    attributed = set()
    roots = {i["real_path"] for i in items if i["real_path"]}
    for item in sorted(items, key=lambda i: (-i["real_path"].count(os.sep), i["real_path"])):
        root = item["real_path"]
        item.update(size=0, total_size=0, allocated_size=0, file_count=0,
                    shared_size=0, exclusive_size=0, exclusive_allocated=0,
                    created_ts=0, modified_ts=0, truncated=False,
                    scan_state="complete" if root else "virtual",
                    nested_assets=bool(root and any(p.startswith(root + os.sep) for p in roots)))
        if not root:
            continue
        seen = set()
        deadline = time.monotonic() + max_seconds

        def count(st):
            key = (st.st_dev, st.st_ino)
            if not stat.S_ISREG(st.st_mode) or key in seen:
                return
            seen.add(key)
            item["total_size"] += st.st_size
            item["modified_ts"] = max(item["modified_ts"], st.st_mtime)
            birth = getattr(st, "st_birthtime", 0) or st.st_mtime
            item["created_ts"] = min(item["created_ts"] or birth, birth)
            if key in attributed:
                return
            attributed.add(key)
            item["file_count"] += 1
            item["size"] += st.st_size
            allocated = st.st_blocks * 512
            item["allocated_size"] += allocated
            if st.st_nlink > 1 or item.get("shared_with", 0) > 1:
                item["shared_size"] += st.st_size
            else:
                item["exclusive_size"] += st.st_size
                item["exclusive_allocated"] += allocated

        try:
            st = os.lstat(root)
        except OSError:
            item.update(scan_state="failed", truncated=True)
            continue
        stack = [root] if stat.S_ISDIR(st.st_mode) else []
        count(st)
        while stack:
            try:
                with os.scandir(stack.pop()) as entries:
                    for entry in entries:
                        if len(seen) >= max_files or time.monotonic() >= deadline:
                            item["truncated"] = True
                            stack.clear()
                            break
                        try:
                            st = entry.stat(follow_symlinks=False)
                        except OSError:
                            item["truncated"] = True
                            continue
                        if stat.S_ISDIR(st.st_mode):
                            stack.append(entry.path)
                        else:
                            count(st)
            except OSError:
                item["truncated"] = True
        if item["truncated"]:
            item["scan_state"] = "partial"
