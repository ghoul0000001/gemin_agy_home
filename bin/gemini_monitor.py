#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Gemini 多账号隔离 —— 实时状态面板 + 告警通知。

常驻小窗口，只读采集（见 gemini_probe.py），发现异常时：
  1. 面板状态灯变红/变黄，告警区列出条目
  2. 发一条原生 Windows Toast（同一条告警去重，不重复弹；恢复后发「已恢复」）

运行：pythonw.exe gemini_monitor.py   （无控制台窗口）
退出：关闭窗口，或写 stop 标志文件。
"""
import ctypes
import json
import os
import queue
import subprocess
import sys
import threading
import time
import tkinter as tk
from tkinter import font as tkfont

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import gemini_probe as P          # noqa: E402
import gemini_toast as T          # noqa: E402

ROOT = P.ROOT
POS_FILE = os.path.join(ROOT, "monitor_pos.json")
STOP_FILE = os.path.join(ROOT, "monitor.stop")
MON_PID = os.path.join(ROOT, "logs", "monitor.pid")

FAST_SEC, MID_SEC, SLOW_SEC = 2, 30, 60

# ---- 主题（跟随系统浅色/深色）
def _light_theme():
    try:
        adv = ctypes.windll.advapi32
        h = ctypes.c_void_p()
        rc = adv.RegOpenKeyExW(0x80000001,
                               r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize",
                               0, 0x20019, ctypes.byref(h))
        if rc != 0:
            return True
        v = ctypes.c_ulong()
        cb = ctypes.c_ulong(4)
        t = ctypes.c_ulong()
        rc2 = adv.RegQueryValueExW(h, "AppsUseLightTheme", None, ctypes.byref(t),
                                   ctypes.byref(v), ctypes.byref(cb))
        adv.RegCloseKey(h)
        return rc2 != 0 or v.value == 1
    except Exception:
        return True


LIGHT = _light_theme()
if LIGHT:
    C = dict(bg="#F6F7F9", card="#FFFFFF", line="#E3E6EA", fg="#1F2328",
             dim="#656D76", ok="#1A7F37", warn="#9A6700", crit="#CF222E",
             accent="#0969DA", head="#FFFFFF")
else:
    C = dict(bg="#16181C", card="#1F2227", line="#2E3238", fg="#E6EDF3",
             dim="#9198A1", ok="#3FB950", warn="#D29922", crit="#F85149",
             accent="#4493F8", head="#1F2227")

SEV_COLOR = {"ok": C["ok"], "warn": C["warn"], "crit": C["crit"]}
SEV_TEXT = {"ok": "正常", "warn": "警告", "crit": "严重"}


# ---------------------------------------------------------------- 采集线程

class Collector(threading.Thread):
    """后台采集，把结果丢进队列，界面线程只管取。"""

    def __init__(self, q, stop_evt):
        super().__init__(daemon=True)
        self.q = q
        self.stop = stop_evt
        self.last = {"fast": 0.0, "mid": 0.0, "slow": 0.0}
        self.snap = {"fast": None, "mid": None, "slow": None}

    def run(self):
        while not self.stop.is_set():
            now = time.time()
            try:
                if now - self.last["fast"] >= FAST_SEC:
                    self.snap["fast"] = P.collect_fast()
                    self.last["fast"] = now
                    self.q.put(("fast", self.snap["fast"]))
                if now - self.last["mid"] >= MID_SEC:
                    self.snap["mid"] = P.collect_mid()
                    self.last["mid"] = now
                    self.q.put(("mid", self.snap["mid"]))
                if now - self.last["slow"] >= SLOW_SEC:
                    self.snap["slow"] = P.collect_slow()
                    self.last["slow"] = now
                    self.q.put(("slow", self.snap["slow"]))
            except Exception as e:  # 采集异常不能拖死面板
                self.q.put(("error", f"{type(e).__name__}: {e}"))
            self.stop.wait(0.5)


class Alerter:
    """告警去重：同 key 只弹一次；消失后发一次「已恢复」。"""

    def __init__(self):
        self.active = {}      # key -> alert
        self.muted = False

    def update(self, alerts, notify=True):
        now_keys = {a["key"] for a in alerts}
        events = []
        for a in alerts:
            if a["key"] not in self.active:
                events.append(("new", a))
            self.active[a["key"]] = a
        for k in list(self.active):
            if k not in now_keys:
                events.append(("resolved", self.active.pop(k)))
        if not notify:
            return events
        for kind, a in events:
            if self.muted:
                continue
            if kind == "new":
                sev = "严重" if a["sev"] == P.CRIT else "警告"
                T.notify(f"[{sev}] {a['title']}", a["detail"], a["key"])
            else:
                T.notify(f"[已恢复] {a['title']}", "该项已回到正常状态。", a["key"] + "-ok")
        return events


# ---------------------------------------------------------------- 界面

class Panel:
    def __init__(self):
        self.q = queue.Queue()
        self.stop_evt = threading.Event()
        self.alert = Alerter()
        self.snap = {"fast": None, "mid": None, "slow": None}
        self.alerts = []
        self.daemon_since = None

        self.root = tk.Tk()
        self.root.title("Gemini 账号隔离监控")
        self.root.configure(bg=C["bg"])
        self.root.attributes("-topmost", True)
        self.root.resizable(False, False)
        self._restore_pos()

        self.f_title = tkfont.Font(family="Microsoft YaHei UI", size=11, weight="bold")
        self.f_lab = tkfont.Font(family="Microsoft YaHei UI", size=9)
        self.f_val = tkfont.Font(family="Microsoft YaHei UI", size=9, weight="bold")
        self.f_small = tkfont.Font(family="Microsoft YaHei UI", size=8)
        self.f_mono = tkfont.Font(family="Consolas", size=9)

        self._build()
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

        self.collector = Collector(self.q, self.stop_evt)
        self.collector.start()
        self._pump()

    # ---- 布局
    def _build(self):
        r = self.root
        head = tk.Frame(r, bg=C["head"], padx=12, pady=8)
        head.pack(fill="x")
        self.lamp = tk.Canvas(head, width=14, height=14, bg=C["head"],
                              highlightthickness=0)
        self.lamp.pack(side="left", padx=(0, 8))
        self._draw_lamp("ok")
        tk.Label(head, text="Gemini 账号隔离监控", font=self.f_title,
                 bg=C["head"], fg=C["fg"]).pack(side="left")
        self.lbl_state = tk.Label(head, text="检测中…", font=self.f_small,
                                  bg=C["head"], fg=C["dim"])
        self.lbl_state.pack(side="right")

        body = tk.Frame(r, bg=C["bg"], padx=12, pady=4)
        body.pack(fill="both")

        self.rows = {}
        self._section(body, "当前账号")
        for key, label in (("alias", "账号"), ("email", "邮箱"),
                           ("chain", "出口链路"), ("node", "出口节点"),
                           ("ip", "出口 IP"), ("codex", "Codex 固定出口")):
            self._row(body, key, label)

        self._section(body, "隔离与健康")
        for key, label in (("daemon", "守护进程"), ("links", "目录联接"),
                           ("ide", "IDE 会话目录"), ("token", "OAuth 令牌"),
                           ("ports", "探测端口"), ("rules", "分流规则"),
                           ("guard", "Fail-Closed")):
            self._row(body, key, label)

        self._section(body, "告警")
        self.alert_box = tk.Frame(body, bg=C["card"], padx=10, pady=8)
        self.alert_box.pack(fill="x", pady=(2, 6))
        self.lbl_noalert = tk.Label(
            self.alert_box, text="无异常", font=self.f_lab,
            bg=C["card"], fg=C["ok"], anchor="w", justify="left")
        self.lbl_noalert.pack(fill="x")

        foot = tk.Frame(r, bg=C["bg"], padx=12)
        foot.pack(fill="x", pady=(0, 10))
        self.btn_mute = None
        for text, cmd in (("立即体检", self._on_refresh),
                          ("打开日志", self._on_log),
                          ("静音告警", self._on_mute)):
            b = tk.Label(foot, text=text, font=self.f_small, bg=C["card"],
                         fg=C["accent"], padx=10, pady=4, cursor="hand2")
            b.pack(side="left", padx=(0, 6))
            b.bind("<Button-1>", lambda e, c=cmd: c())
            if text == "静音告警":
                self.btn_mute = b
        self.lbl_upd = tk.Label(foot, text="", font=self.f_small,
                                bg=C["bg"], fg=C["dim"])
        self.lbl_upd.pack(side="right")

    def _section(self, parent, title):
        tk.Label(parent, text=title, font=self.f_small, bg=C["bg"],
                 fg=C["dim"], anchor="w").pack(fill="x", pady=(8, 2))

    def _row(self, parent, key, label):
        fr = tk.Frame(parent, bg=C["card"], padx=10, pady=5)
        fr.pack(fill="x", pady=1)
        # 用固定像素宽度而非字符宽度：中文标签按字符算会被截断
        lab = tk.Label(fr, text=label, font=self.f_lab, bg=C["card"], fg=C["dim"],
                       anchor="w", width=14)
        lab.pack(side="left")
        v = tk.Label(fr, text="—", font=self.f_val, bg=C["card"], fg=C["fg"],
                     anchor="w", justify="left")
        v.pack(side="left", fill="x", expand=True)
        self.rows[key] = v

    def _draw_lamp(self, sev):
        self.lamp.delete("all")
        self.lamp.create_oval(2, 2, 12, 12, fill=SEV_COLOR[sev], outline="")

    def _set(self, key, text, color=None):
        w = self.rows.get(key)
        if not w:
            return
        w.configure(text=text, fg=color or C["fg"])

    # ---- 数据泵
    def _pump(self):
        try:
            while True:
                kind, data = self.q.get_nowait()
                if kind == "error":
                    self.lbl_state.configure(text="采集异常", fg=C["warn"])
                else:
                    self.snap[kind] = data
                    self._render()
        except queue.Empty:
            pass
        self.root.after(400, self._pump)

    def _render(self):
        f, m, s = self.snap["fast"], self.snap["mid"], self.snap["slow"]
        if not f:
            return

        # 账号
        self._set("alias", f"{f.get('cur_alias') or '—'}  (profile {f.get('cur_id') or '?'})")
        self._set("email", f.get("cur_email") or "—")

        # 出口链路
        act = f.get("gemini_active") or "—"
        self._set("chain", f"GEMINI-ACTIVE → {act}",
                  C["ok"] if act == f"GEMINI-{f.get('cur_id')}" else C["crit"])
        node = (m or {}).get("nodes", {}).get(act) if m else None
        self._set("node", node or "—")

        # 出口 IP
        if s:
            ipinfo = s.get("ip", {}).get(f.get("cur_id") or "", {})
            if ipinfo.get("ip"):
                loc = " ".join(x for x in (ipinfo.get("city"), ipinfo.get("country")) if x)
                self._set("ip", f"{ipinfo['ip']}   {loc}")
            elif ipinfo.get("error"):
                self._set("ip", f"探测失败（{ipinfo['error']}）", C["warn"])
        else:
            self._set("ip", "探测中…", C["dim"])

        # Codex
        if m:
            cn = m.get("nodes", {}).get("CODEX-FIXED") or "—"
            cip = ""
            if s:
                ci = s.get("ip", {}).get("codex", {})
                if ci.get("ip"):
                    cip = f"   {ci['ip']}"
            self._set("codex", f"{cn}{cip}")

        # 守护进程
        if f.get("daemon_alive"):
            if self.daemon_since is None:
                self.daemon_since = time.time()
            up = int(time.time() - self.daemon_since)
            self._set("daemon", f"运行中  PID {f.get('daemon_pid')}  ·  面板已观察 {up//60}分{up%60}秒",
                      C["ok"])
        else:
            self.daemon_since = None
            self._set("daemon", f"未运行（PID 文件 {f.get('daemon_pid') or '无'}）", C["crit"])

        # 联接
        lk = f.get("links", {})
        parts = []
        for k in ("config", "antigravity-cli"):
            info = lk.get(k, {})
            parts.append(("✓ " if info.get("ok") else "✗ ") + k)
        allok = all(lk.get(k, {}).get("ok") for k in ("config", "antigravity-cli"))
        self._set("links", "   ".join(parts), C["ok"] if allok else C["crit"])

        # IDE
        self._set("ide", "真实目录（各账号共用，不隔离）" if not f.get("ide_is_junction")
                  else "异常：已变成联接", C["ok"] if not f.get("ide_is_junction") else C["crit"])

        # 令牌
        owner = f.get("token_owner")
        if owner:
            self._set("token", f"归属正确  {owner}",
                      C["ok"] if owner == (f.get("cockpit_email") or "").lower() else C["warn"])
        else:
            self._set("token", "未找到令牌", C["warn"])

        # 端口 / 规则
        if m:
            ports = m.get("ports", {})
            n_ok = sum(1 for v in ports.values() if v)
            self._set("ports", f"{n_ok}/{len(ports)} 监听中",
                      C["ok"] if n_ok == len(ports) else C["warn"])
            rc = m.get("rules_count", {})
            ex = m.get("rules_expect") or {"GEMINI-ACTIVE": 51, "CODEX-FIXED": 6}
            g, c = rc.get("GEMINI-ACTIVE", 0), rc.get("CODEX-FIXED", 0)
            gw, ge = m.get("guard_expect", 0), m.get("guard_count", 0)
            self._set("rules", f"Gemini {g}/{ex.get('GEMINI-ACTIVE', 51)}   "
                               f"Codex {c}/{ex.get('CODEX-FIXED', 6)}",
                      C["ok"] if (g >= ex.get("GEMINI-ACTIVE", 51)
                                  and c >= ex.get("CODEX-FIXED", 6)) else C["warn"])

        # Fail-Closed
        pan = f.get("panic") or {}
        if pan.get("active"):
            self._set("guard", f"阻断中 · {pan.get('reason') or '隔离无法保证'}", C["crit"])
        elif int(pan.get("streak") or 0) > 0:
            self._set("guard", f"对账失败 {pan.get('streak')} 轮 · {pan.get('reason') or ''}",
                      C["warn"])
        elif m:
            gw, ge = m.get("guard_expect", 0), m.get("guard_count", 0)
            if gw:
                self._set("guard", f"待命 · 守卫 {ge}/{gw} 条已生效",
                          C["ok"] if ge >= gw else C["warn"])
            else:
                self._set("guard", "待命 · 未配置守卫", C["warn"])

        # 告警汇总
        alerts = []
        for part in (f, m, s):
            if part:
                alerts += part.get("alerts", [])
        self.alerts = alerts
        self.alert.update(alerts)
        self._render_alerts(alerts)

        worst = "ok"
        if any(a["sev"] == P.CRIT for a in alerts):
            worst = "crit"
        elif alerts:
            worst = "warn"
        self._draw_lamp(worst)
        self.lbl_state.configure(
            text=("正常" if worst == "ok" else f"{len(alerts)} 项异常"),
            fg=SEV_COLOR[worst])
        self.lbl_upd.configure(text="更新 " + time.strftime("%H:%M:%S"))

    def _render_alerts(self, alerts):
        for w in self.alert_box.winfo_children():
            w.destroy()
        if not alerts:
            tk.Label(self.alert_box, text="无异常", font=self.f_lab, bg=C["card"],
                     fg=C["ok"], anchor="w").pack(fill="x")
            return
        for a in alerts[:6]:
            col = SEV_COLOR.get(a["sev"], C["warn"])
            fr = tk.Frame(self.alert_box, bg=C["card"])
            fr.pack(fill="x", pady=1)
            tk.Label(fr, text=SEV_TEXT.get(a["sev"], ""), font=self.f_small,
                     bg=col, fg="#FFFFFF", padx=4, pady=1).pack(side="left", padx=(0, 6))
            tk.Label(fr, text=a["title"], font=self.f_val, bg=C["card"],
                     fg=C["fg"], anchor="w").pack(side="left")
            tk.Label(self.alert_box, text=a["detail"], font=self.f_small,
                     bg=C["card"], fg=C["dim"], anchor="w", justify="left",
                     wraplength=330).pack(fill="x", padx=(0, 0), pady=(0, 3))

    # ---- 交互
    def _on_refresh(self):
        """立即全量重采（走后台线程，不卡界面）。"""
        def work():
            try:
                self.q.put(("fast", P.collect_fast()))
                self.q.put(("mid", P.collect_mid()))
                self.q.put(("slow", P.collect_slow()))
            except Exception as e:
                self.q.put(("error", f"{type(e).__name__}: {e}"))
        threading.Thread(target=work, daemon=True).start()

    def _on_log(self):
        try:
            os.startfile(P.LOG_FILE)
        except Exception:
            pass

    def _on_mute(self):
        self.alert.muted = not self.alert.muted
        if self.btn_mute:
            self.btn_mute.configure(
                text="恢复告警" if self.alert.muted else "静音告警",
                fg=C["warn"] if self.alert.muted else C["accent"])

    def _restore_pos(self):
        try:
            with open(POS_FILE, encoding="utf-8") as f:
                d = json.load(f)
            self.root.geometry(f"+{d['x']}+{d['y']}")
        except Exception:
            self.root.geometry("+60+60")

    def _on_close(self):
        try:
            g = self.root.geometry()
            parts = g.split("+")
            with open(POS_FILE, "w", encoding="utf-8") as f:
                json.dump({"x": int(parts[-2]), "y": int(parts[-1])}, f)
        except Exception:
            pass
        self.stop_evt.set()
        try:
            if os.path.isfile(MON_PID):
                os.remove(MON_PID)
        except OSError:
            pass
        self.root.destroy()

    def run(self):
        self.root.mainloop()


# ---------------------------------------------------------------- 入口

def main():
    # 单实例
    if os.path.isfile(MON_PID):
        try:
            old = int(open(MON_PID, encoding="utf-8").read().strip())
            if P.pid_alive(old):
                return 0
        except (OSError, ValueError):
            pass
    os.makedirs(os.path.dirname(MON_PID), exist_ok=True)
    with open(MON_PID, "w", encoding="utf-8") as f:
        f.write(str(os.getpid()))

    T.ensure_aumid()
    Panel().run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
