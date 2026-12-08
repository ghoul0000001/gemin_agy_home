#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""定位可用的 pythonw.exe（无控制台解释器）。

为什么需要：不同机器上 Python 装的位置不一样，原工程把两个解释器路径
写死了（守护进程用 WorkBuddy 内置 3.13，面板用系统 3.14）。这里改成
按优先级自动探测，并允许用环境变量覆盖。

优先级：
1. 环境变量 GEMINI_PYTHONW（想指定就用这个，填 pythonw.exe 完整路径）
2. 当前解释器同目录下的 pythonw.exe（用哪个 python 跑本脚本就用哪个）
3. PATH 里的 pythonw
4. 常见安装位置通配扫描

need_tkinter=True 时会逐个实测 `import tkinter`，只返回真正带 tkinter 的
那个 —— 监控面板必须用它，否则起不来。
"""
import glob
import os
import subprocess
import sys

ENV_KEY = "GEMINI_PYTHONW"


def _candidates():
    out = []
    env = os.environ.get(ENV_KEY, "").strip()
    if env:
        out.append(env)

    base = os.path.dirname(sys.executable)
    out.append(os.path.join(base, "pythonw.exe"))

    from shutil import which
    w = which("pythonw")
    if w:
        out.append(w)

    up = os.environ.get("USERPROFILE", "")
    la = os.environ.get("LOCALAPPDATA", "")
    for pat in (
        os.path.join(la, "Programs", "Python", "Python3*", "pythonw.exe"),
        os.path.join(up, ".workbuddy", "binaries", "python", "versions", "*", "pythonw.exe"),
        os.path.join(la, "Programs", "Python", "Python*", "pythonw.exe"),
        r"C:\Python3*\pythonw.exe",
    ):
        # 版本号大的排前面（Python314 > Python39）
        out.extend(sorted(glob.glob(pat), reverse=True))

    seen, uniq = set(), []
    for p in out:
        k = os.path.normcase(os.path.abspath(p))
        if k not in seen:
            seen.add(k)
            uniq.append(p)
    return uniq


def _has_tkinter(pyw):
    """用同目录的 python.exe 实测 tkinter 是否可导入。"""
    py = pyw.replace("pythonw.exe", "python.exe")
    if py == pyw or not os.path.isfile(py):
        return False
    try:
        r = subprocess.run([py, "-c", "import tkinter"],
                           capture_output=True, timeout=60)
        return r.returncode == 0
    except Exception:  # noqa: BLE001
        return False


def find_pythonw(need_tkinter=False):
    """返回可用的 pythonw.exe 路径；找不到返回 None。"""
    for exe in _candidates():
        if not os.path.isfile(exe):
            continue
        if need_tkinter and not _has_tkinter(exe):
            continue
        return exe
    return None


def require_pythonw(need_tkinter=False):
    """找不到就抛错，错误信息里给出可操作的补救办法。"""
    exe = find_pythonw(need_tkinter)
    if exe:
        return exe
    what = "带 tkinter 的 pythonw.exe" if need_tkinter else "pythonw.exe"
    raise SystemExit(
        f"找不到{what}。\n"
        f"请安装 Python 3（{what}）后重试，"
        f"或用环境变量 {ENV_KEY} 指定完整路径，例如：\n"
        f'  set {ENV_KEY}=C:\\Path\\To\\pythonw.exe'
    )


if __name__ == "__main__":
    print("当前解释器 :", sys.executable)
    print("pythonw    :", find_pythonw() or "(未找到)")
    print("pythonw+tk :", find_pythonw(need_tkinter=True) or "(未找到)")
