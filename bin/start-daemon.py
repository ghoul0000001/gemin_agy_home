#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""以脱离当前 shell / Job Object 的方式启动守护进程。

WorkBuddy 的终端会把子进程挂在 Job Object 里,shell 退出时整体回收,
普通 DETACHED_PROCESS 逃不出去,必须加 CREATE_BREAKAWAY_FROM_JOB。
"""
import os
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from pyenv import require_pythonw  # noqa: E402

SCRIPT = os.path.expanduser(r"~\.gemini-profiles\bin\gemini_daemon.py")
PID_FILE = os.path.expanduser(r"~\.gemini-profiles\logs\daemon.pid")

DETACHED_PROCESS = 0x00000008
CREATE_NEW_PROCESS_GROUP = 0x00000200
CREATE_BREAKAWAY_FROM_JOB = 0x01000000


def alive(pid: int) -> bool:
    out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"],
                         capture_output=True, text=True, errors="replace").stdout
    return str(pid) in out


def current_pid() -> int | None:
    try:
        pid = int(open(PID_FILE, encoding="utf-8").read().strip())
    except Exception:
        return None
    return pid if alive(pid) else None


def main() -> int:
    pid = current_pid()
    if pid:
        print(f"守护进程已在运行: PID {pid}")
        return 0

    PYW = require_pythonw()   # 守护进程不需要 tkinter
    flags = DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP | CREATE_BREAKAWAY_FROM_JOB
    try:
        p = subprocess.Popen(
            [PYW, SCRIPT], cwd=os.path.dirname(SCRIPT), creationflags=flags,
            close_fds=True, stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
    except OSError as e:
        # 某些 Job Object 不允许 breakaway,降级重试
        print(f"breakaway 失败({e}),降级为普通 DETACHED 重试")
        flags = DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
        p = subprocess.Popen(
            [PYW, SCRIPT], cwd=os.path.dirname(SCRIPT), creationflags=flags,
            close_fds=True, stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )

    time.sleep(6)
    ok = alive(p.pid)
    print(f"已拉起 PID {p.pid} — {'存活' if ok else '已退出（查看 daemon.log）'}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
