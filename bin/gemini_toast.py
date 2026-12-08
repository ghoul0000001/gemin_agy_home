#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Windows 原生 Toast 通知（WinRT，零第三方依赖）。

实现路径：注册自有 AUMID（让通知显示「Gemini 账号隔离监控」而不是 PowerShell），
再通过 powershell.exe 调用 WinRT ToastNotificationManager 发送。
PowerShell 启动约 0.3–0.6 秒，对告警这种低频场景完全可接受。
"""
import ctypes
import os
import subprocess
import tempfile
from ctypes import wintypes

AUMID = "GeminiIsolationMonitor"
DISPLAY_NAME = "Gemini 账号隔离监控"
AUMID_KEY = r"Software\Classes\AppUserModelId\\" + AUMID

HKEY_CURRENT_USER = 0x80000001
KEY_WRITE = 0x20006
KEY_READ = 0x20019
REG_SZ = 1

_PS = r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"


def _adv():
    adv = ctypes.windll.advapi32
    adv.RegCreateKeyExW.restype = ctypes.c_long
    adv.RegOpenKeyExW.restype = ctypes.c_long
    return adv


def ensure_aumid():
    """确保 AUMID 已注册并带 DisplayName（幂等）。返回是否成功。"""
    try:
        adv = _adv()
        h = wintypes.HKEY()
        rc = adv.RegCreateKeyExW(HKEY_CURRENT_USER, AUMID_KEY, 0, None, 0,
                                 KEY_WRITE, None, ctypes.byref(h), None)
        if rc != 0:
            return False
        val = DISPLAY_NAME
        adv.RegSetValueExW(h, "DisplayName", 0, REG_SZ, val,
                           len(val.encode("utf-16-le")) + 2)
        adv.RegCloseKey(h)
        return True
    except Exception:
        return False


def _esc(s):
    """转义为 XML 文本安全内容。"""
    return (str(s).replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;").replace('"', "&quot;"))


def _ps_script(title, body, tag):
    return (
        "$ErrorActionPreference='Stop'\n"
        "[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType=WindowsRuntime] | Out-Null\n"
        "[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType=WindowsRuntime] | Out-Null\n"
        f"$xml = New-Object Windows.Data.Xml.Dom.XmlDocument\n"
        f"$xml.LoadXml('<toast launch=\"{_esc(tag)}\"><visual><binding template=\"ToastGeneric\">"
        f"<text>{_esc(title)}</text><text>{_esc(body)}</text>"
        f"</binding></visual></toast>')\n"
        f"$t = New-Object Windows.UI.Notifications.ToastNotification $xml\n"
        f"$t.Tag = '{_esc(tag)}'\n"
        f"[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('{AUMID}').Show($t)\n"
    )


def notify(title, body, tag="gemini-monitor", timeout=12):
    """发送一条 Toast。返回 (成功与否, 错误信息)。"""
    if not ensure_aumid():
        return False, "aumid_register_failed"
    script = _ps_script(title, body, tag)
    fd, path = tempfile.mkstemp(suffix=".ps1", prefix="gm_toast_")
    try:
        with os.fdopen(fd, "w", encoding="utf-8-sig") as f:
            f.write(script)
        r = subprocess.run(
            [_PS, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", path],
            capture_output=True, text=True, errors="replace", timeout=timeout,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000),
        )
        if r.returncode == 0:
            return True, ""
        return False, (r.stderr or r.stdout or f"rc={r.returncode}").strip()[:300]
    except Exception as e:
        return False, f"{type(e).__name__}: {e}"
    finally:
        try:
            os.remove(path)
        except OSError:
            pass


if __name__ == "__main__":
    import sys
    print("AUMID 注册:", ensure_aumid())
    ok, err = notify("Gemini 账号隔离监控", "通知通路自检：如果你看到这条，说明告警可用。", "selftest")
    print("发送结果:", ok, err)
    sys.exit(0 if ok else 1)
