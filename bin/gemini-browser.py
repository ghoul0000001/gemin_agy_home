#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Gemini 多账号隔离 —— 每账号独立指纹浏览器（Camoufox）。

为什么需要：日常浏览器切 Google 账号时，Cookie / 指纹 / 出口 IP 会交叉污染，
登录、过验证、申诉这类动作尤其敏感。这里给每个账号一个独立环境：

    * 独立 profile 目录   -> Cookie / 登录态 / 本地存储互不相干
    * 强制走该账号出口     -> socks5 127.0.0.1:791N（per-account listener，永不分流）
    * 指纹对齐出口 IP      -> geoip=True，时区 / 语言 / 地理位置 / WebRTC IP 全部跟随出口

Fail-Closed：启动前先确认该账号的探测端口在监听、且出口组存在；任何一项不满足
就直接拒绝启动，绝不给你一个「悄悄走别的出口」的浏览器。

用法：
    python gemini-browser.py            # 当前 cockpit 账号
    python gemini-browser.py 3          # 指定账号 3
    python gemini-browser.py 3 https://accounts.google.com
    python gemini-browser.py --check    # 只做环境自检，不启动浏览器
"""
import json
import os
import socket
import sys
import time

ROOT = os.path.join(os.environ.get("USERPROFILE", os.path.expanduser("~")), ".gemini-profiles")
PROFILES_JSON = os.path.join(ROOT, "profiles.json")
CURRENT_JSON = os.path.join(ROOT, "current.json")
LISTEN_PORT = {"1": 7911, "2": 7912, "3": 7913, "4": 7914, "5": 7915}
DEFAULT_URL = "https://accounts.google.com/"


def read_json(path, default=None):
    try:
        with open(path, encoding="utf-8-sig") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def port_open(port, timeout=0.5):
    s = socket.socket()
    s.settimeout(timeout)
    try:
        s.connect(("127.0.0.1", port))
        return True
    except OSError:
        return False
    finally:
        s.close()


def egress_ip(port, timeout=10):
    """经该账号的 socks5 端口取真实出口 IP（零依赖手工握手）。"""
    try:
        s = socket.create_connection(("127.0.0.1", port), timeout=timeout)
        s.settimeout(timeout)
        s.sendall(b"\x05\x01\x00")
        if s.recv(2) != b"\x05\x00":
            s.close()
            return None
        host = b"ipinfo.io"
        s.sendall(b"\x05\x01\x00\x03" + bytes([len(host)]) + host + (80).to_bytes(2, "big"))
        resp = s.recv(10)
        if len(resp) < 2 or resp[1] != 0x00:
            s.close()
            return None
        s.sendall(b"GET /json HTTP/1.1\r\nHost: ipinfo.io\r\nUser-Agent: curl/8\r\n"
                  b"Accept: */*\r\nConnection: close\r\n\r\n")
        buf = b""
        while True:
            chunk = s.recv(4096)
            if not chunk:
                break
            buf += chunk
            if len(buf) > 32768:
                break
        s.close()
        body = buf.split(b"\r\n\r\n", 1)[-1]
        return json.loads(body.decode("utf-8", "replace"))
    except Exception:
        return None


def _msgbox(text, title="Gemini 隔离浏览器"):
    """无控制台（pythonw）时也要让用户看见失败原因。"""
    try:
        import ctypes
        ctypes.windll.user32.MessageBoxW(0, text, title, 0x10)  # MB_ICONERROR
    except Exception:  # noqa: BLE001
        pass


def fail(msg, code=2):
    print("✗ " + msg)
    _msgbox(msg)
    return code


def resolve_account(arg):
    """返回 (pid, alias, email)。arg 为空则取当前 cockpit 账号。"""
    reg = read_json(PROFILES_JSON, {}) or {}
    profiles = {str(p.get("id")): p for p in reg.get("profiles", []) if p.get("id")}
    if arg:
        pid = str(arg)
        if pid not in profiles:
            raise SystemExit(f"账号 {pid} 不在 profiles.json 中（可选：{', '.join(sorted(profiles))}）")
    else:
        cur = read_json(CURRENT_JSON, {}) or {}
        pid = str(cur.get("id") or "")
        if pid not in profiles:
            raise SystemExit("读不到当前账号，请显式指定序号，例如：gemini-browser.py 1")
    p = profiles[pid]
    return pid, p.get("alias"), p.get("email")


def preflight(pid):
    """Fail-Closed 前置检查。返回 (ok, 出口信息, 错误列表)。"""
    errs = []
    port = LISTEN_PORT.get(pid)
    if not port:
        return False, None, [f"账号 {pid} 没有对应的探测端口配置"]
    if not port_open(port):
        errs.append(f"账号 {pid} 的出口端口 {port} 未监听 —— 守护进程没在跑或内核缺 listeners。"
                    f"为避免浏览器悄悄走别的出口，已拒绝启动。")
        return False, None, errs
    info = egress_ip(port)
    if not info or not info.get("ip"):
        errs.append(f"经端口 {port} 取不到出口 IP —— 该账号的出口节点可能不可达。"
                    f"已拒绝启动（Fail-Closed）。")
        return False, None, errs
    return True, info, errs


def main():
    args = [a for a in sys.argv[1:] if a.strip()]
    if "--check" in args:
        args.remove("--check")
        check_only = True
    else:
        check_only = False

    try:
        pid, alias, email = resolve_account(args[0] if args else "")
    except SystemExit as e:
        return fail(str(e))
    url = args[1] if len(args) > 1 else DEFAULT_URL

    ok, info, errs = preflight(pid)
    print(f"账号 {pid}  {alias or ''}  {email or ''}")
    if not ok:
        return fail("\n".join(errs))
    print(f"✓ 出口端口 {LISTEN_PORT[pid]} 正常")
    print(f"✓ 出口 IP {info.get('ip')}  {info.get('city') or ''} {info.get('country') or ''}"
          f"  {info.get('org') or ''}")

    profile_dir = os.path.join(ROOT, pid, "browser-profile")
    os.makedirs(profile_dir, exist_ok=True)
    print(f"✓ 独立 profile 目录 {profile_dir}")

    try:
        from camoufox.sync_api import Camoufox
    except ImportError as e:
        return fail(f"未安装 camoufox：{e}", 3)

    if check_only:
        print("自检通过（未启动浏览器）")
        return 0

    print("正在拉起隔离浏览器…")
    try:
        ctx = Camoufox(
            persistent_context=True,
            user_data_dir=profile_dir,
            proxy={"server": f"socks5://127.0.0.1:{LISTEN_PORT[pid]}"},
            geoip=True,
            os="windows",
            headless=False,
        ).__enter__()
    except Exception as e:  # noqa: BLE001
        return fail(f"浏览器启动失败：{e}", 4)

    try:
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        try:
            page.goto(url, timeout=60000)
        except Exception as e:  # noqa: BLE001
            print(f"打开首页失败：{e}")
        # 保持进程存活，直到用户关掉窗口
        while True:
            try:
                if not ctx.pages:
                    break
            except Exception:  # noqa: BLE001
                break
            time.sleep(1.0)
    finally:
        try:
            ctx.close()
        except Exception:  # noqa: BLE001
            pass
    print("浏览器已关闭")
    return 0


if __name__ == "__main__":
    sys.exit(main())
