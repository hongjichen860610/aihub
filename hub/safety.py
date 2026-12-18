"""Identity checks for managed process groups and macOS Trash operations."""
import ctypes
import functools
import os
import signal
import subprocess
import sys
import threading
import time


def serialized(lock):
    def wrap(fn):
        @functools.wraps(fn)
        def guarded(*args, **kwargs):
            with lock:
                return fn(*args, **kwargs)
        return guarded
    return wrap


config_lock = threading.RLock()
project_lock = threading.RLock()
trash_lock = threading.RLock()
_children = {}


def leader_stamp(pid):
    if type(pid) is not int or pid <= 1 or pid == os.getpgrp():
        return None
    child = _children.get(pid)
    if child and child.poll() is not None:
        _children.pop(pid, None)
        return None
    try:
        stamp = subprocess.check_output(
            ["ps", "-p", str(pid), "-o", "lstart="], timeout=2,
            env=dict(os.environ, LC_ALL="C"), stderr=subprocess.DEVNULL,
            text=True).strip()
        if stamp and os.getpgid(pid) == pid:
            return stamp
    except (OSError, subprocess.SubprocessError):
        pass
    return None


def remember(proc, path, command):
    _children[proc.pid] = proc
    return dict(pid=proc.pid, started=time.time(), stamp=leader_stamp(proc.pid),
                directory=os.path.realpath(path), command=command)


def owned(entry, project):
    return bool(entry.get("stamp") and
                entry.get("directory") == os.path.realpath(os.path.expanduser(project.get("path") or "")) and
                leader_stamp(entry.get("pid")) == entry["stamp"])


def terminate(entry, project):
    if not owned(entry, project):
        return False
    pid = entry["pid"]
    os.killpg(pid, signal.SIGTERM)
    for _ in range(50):
        child = _children.get(pid)
        if child and child.poll() is not None:
            _children.pop(pid, None)
        try:
            os.killpg(pid, 0)
        except ProcessLookupError:
            return True
        except PermissionError:
            # Darwin may return EPERM while the last group member is exiting.
            try:
                groups = subprocess.check_output(["ps", "-axo", "pgid="],
                                                 text=True, timeout=2).split()
            except (OSError, subprocess.SubprocessError):
                return False
            if not groups or not all(g.isdigit() for g in groups):
                return False
            if str(pid) not in groups:
                return True
        time.sleep(0.1)
    return False  # Never escalate against a group whose leader may have exited.


def identity(path):
    try:
        st = os.lstat(path)
        return [st.st_dev, st.st_ino, getattr(st, "st_birthtime", None)]
    except OSError:
        return None


def move_exact(source, destination, expected):
    if not expected or identity(source) != expected or os.path.islink(source):
        return False, "对象已变化或缺少身份记录，请重新扫描或手动处理"
    if os.path.lexists(destination):
        return False, "目标已存在，不能覆盖"
    if sys.platform != "darwin":
        return False, "仅支持 macOS 废纸篓"
    try:
        # Darwin RENAME_EXCL prevents overwrites even if a target appears mid-operation.
        rename = ctypes.CDLL(None, use_errno=True).renamex_np
        if rename(os.fsencode(source), os.fsencode(destination), 4):
            return False, os.strerror(ctypes.get_errno())
    except (AttributeError, OSError) as exc:
        return False, str(exc)
    return True, "已移动"
