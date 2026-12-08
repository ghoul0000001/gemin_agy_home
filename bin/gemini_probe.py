#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Gemini 多账号隔离 —— 状态采集核心（只读）。

本模块只做「读」，绝不写任何配置、目录或进程状态。
面板（gemini_monitor.py）与告警都基于这里的数据。

采集分三层，各自有独立刷新周期，避免慢操作拖慢界面：
  fast  (2s)  守护进程 / 账号一致性 / 联接 / 令牌 / 出口指针
  mid   (30s) 各组节点 / 探测端口 / 规则表
  slow  (60s) 出口 IP（走各账号的 socks5 探测端口）
"""
import base64
import json
import os
import re
import socket
import sys
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
try:
    import runtime_cfg as RC   # 只用它读增强文件与 panic 状态，不调用任何写操作
except Exception:  # noqa: BLE001
    RC = None

ROOT = os.path.join(os.environ.get("USERPROFILE", os.path.expanduser("~")), ".gemini-profiles")
GEMINI_HOME = os.path.join(os.environ.get("USERPROFILE", os.path.expanduser("~")), ".gemini")
COCKPIT_STATE = os.path.join(
    os.environ.get("USERPROFILE", os.path.expanduser("~")), ".cockpit_tools", "current_account.json"
)
VERGE_DIR = os.path.join(
    os.environ.get("APPDATA", ""), "io.github.clash-verge-rev.clash-verge-rev"
)
RUNTIME_CFG = os.path.join(VERGE_DIR, "clash-verge.yaml")
PID_FILE = os.path.join(ROOT, "logs", "daemon.pid")
LOG_FILE = os.path.join(ROOT, "logs", "daemon.log")
PANIC_FILE = os.path.join(ROOT, "logs", "panic.json")

LISTEN_PORT = {"1": 7911, "2": 7912, "3": 7913, "4": 7914, "5": 7915}
CODEX_PORT = 7916
EXPECT_RULES = {"GEMINI-ACTIVE": 51, "CODEX-FIXED": 6}   # 读不到增强文件时的兜底期望


def _expected():
    """从规则增强文件动态算期望条数与守卫清单，避免硬编码漂移。"""
    exp = {"GEMINI-ACTIVE": 0, "CODEX-FIXED": 0}
    guard_payloads = set()
    rf = RC._option_file("rules") if RC else None
    if not rf:
        return dict(EXPECT_RULES), 0, guard_payloads
    for ln in RC._prepend_items(rf).splitlines():
        s = ln.strip()
        if not s.startswith("- "):
            continue
        body = s[2:]
        parts = body.split(",")
        if body.endswith(",REJECT"):
            if len(parts) >= 2:
                guard_payloads.add(parts[1].strip())   # 内核只回报载荷
        elif "GEMINI-ACTIVE" in body:
            exp["GEMINI-ACTIVE"] += 1
        elif "CODEX-FIXED" in body:
            exp["CODEX-FIXED"] += 1
    if not exp["GEMINI-ACTIVE"] and not exp["CODEX-FIXED"]:
        return dict(EXPECT_RULES), len(guard_payloads), guard_payloads
    return exp, len(guard_payloads), guard_payloads

# 严重度
CRIT, WARN, OK = "crit", "warn", "ok"


# ---------------------------------------------------------------- 基础读工具

def read_json(path, default=None):
    try:
        with open(path, encoding="utf-8-sig") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def token_email(path):
    """从 agy OAuth 令牌解出归属邮箱（与守护进程同一套解析）。"""
    d = read_json(path)
    if not d:
        return None
    tok = d.get("id_token") or ""
    try:
        body = tok.split(".")[1]
        body += "=" * (-len(body) % 4)
        return (json.loads(base64.urlsafe_b64decode(body)).get("email") or "").lower() or None
    except Exception:
        return None


def is_junction(path):
    try:
        return os.path.isjunction(path)
    except AttributeError:
        try:
            return bool(os.readlink(path))
        except OSError:
            return False


def pid_alive(pid):
    """用 OpenProcess 判断进程是否存活（比 tasklist 快且无子进程开销）。"""
    if not pid:
        return False
    try:
        import ctypes
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        h = ctypes.windll.kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if h:
            ctypes.windll.kernel32.CloseHandle(h)
            return True
        return False
    except Exception:
        return False


# ---------------------------------------------------------------- mihomo API

_ctl_cache = {"t": 0.0, "ctl": "", "secret": ""}


def read_controller():
    """从 Verge 运行时配置读 external-controller 与 secret（5 秒缓存）。"""
    now = time.time()
    if now - _ctl_cache["t"] < 5 and _ctl_cache["ctl"]:
        return _ctl_cache["ctl"], _ctl_cache["secret"]
    ctl, secret = "", ""
    try:
        with open(RUNTIME_CFG, encoding="utf-8", errors="replace") as f:
            for ln in f:
                s = ln.strip()
                if s.startswith("external-controller:"):
                    ctl = s.split(":", 1)[1].strip().strip("'\"")
                elif s.startswith("secret:"):
                    secret = s.split(":", 1)[1].strip().strip("'\"")
                if ctl and secret:
                    break
    except OSError:
        pass
    if ctl and not ctl.startswith("http"):
        ctl = "http://" + ctl
    _ctl_cache.update({"t": now, "ctl": ctl, "secret": secret})
    return ctl, secret


def api_get(path, timeout=3):
    """只读 GET。返回 dict/list，失败返回 None。"""
    ctl, secret = read_controller()
    if not ctl:
        return None
    req = urllib.request.Request(ctl + path)
    if secret:
        req.add_header("Authorization", "Bearer " + secret)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8", "replace"))
    except Exception:
        return None


def proxy_now(group):
    d = api_get("/proxies/" + group)
    return (d or {}).get("now") or None


# ---------------------------------------------------------------- 出口 IP

def egress_ip(port, timeout=8):
    """经指定 socks5 探测端口取真实出口 IP 信息。"""
    try:
        import socks  # PySocks，若缺失则降级为不支持
    except ImportError:
        return {"error": "no_pysocks"}
    try:
        s = socks.socksocket()
        s.set_proxy(socks.SOCKS5, "127.0.0.1", port)
        s.settimeout(timeout)
        s.connect(("ipinfo.io", 80))
        req = b"GET /json HTTP/1.1\r\nHost: ipinfo.io\r\nUser-Agent: curl/8\r\nConnection: close\r\n\r\n"
        s.sendall(req)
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
    except Exception as e:
        return {"error": type(e).__name__}


def egress_ip_raw(port, timeout=8):
    """不依赖 PySocks 的 socks5 手工握手版本（默认用这个，零依赖）。"""
    try:
        s = socket.create_connection(("127.0.0.1", port), timeout=timeout)
        s.settimeout(timeout)
        # socks5 握手：无认证
        s.sendall(b"\x05\x01\x00")
        if s.recv(2) != b"\x05\x00":
            s.close()
            return {"error": "socks5_handshake"}
        # CONNECT ipinfo.io:80（域名走远程解析）
        host = b"ipinfo.io"
        s.sendall(b"\x05\x01\x00\x03" + bytes([len(host)]) + host + (80).to_bytes(2, "big"))
        resp = s.recv(10)
        if len(resp) < 2 or resp[1] != 0x00:
            s.close()
            return {"error": "socks5_connect"}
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
    except Exception as e:
        return {"error": type(e).__name__}


# ---------------------------------------------------------------- 采集

def collect_fast():
    """2 秒级：守护进程 / 账号 / 联接 / 令牌 / 出口指针。"""
    snap = {"t": time.time(), "alerts": []}

    def alert(sev, key, title, detail):
        snap["alerts"].append({"sev": sev, "key": key, "title": title, "detail": detail})

    # --- 守护进程
    pid = None
    try:
        with open(PID_FILE, encoding="utf-8") as f:
            pid = int(f.read().strip())
    except (OSError, ValueError):
        pid = None
    alive = pid_alive(pid)
    snap["daemon_pid"] = pid
    snap["daemon_alive"] = alive
    if not alive:
        alert(CRIT, "daemon_dead", "守护进程未运行",
              f"PID 文件={pid or '无'}，进程不存在。cockpit 切号不会联动。")

    # --- cockpit 现场账号
    cst = read_json(COCKPIT_STATE, {}) or {}
    cockpit_email = (cst.get("email") or "").strip()
    snap["cockpit_email"] = cockpit_email

    # --- 注册表
    reg = read_json(os.path.join(ROOT, "profiles.json"), {}) or {}
    by_email = {p["email"].lower(): p for p in reg.get("profiles", []) if p.get("email")}
    acct = by_email.get(cockpit_email.lower()) if cockpit_email else None
    snap["registered"] = acct is not None
    if cockpit_email and not acct:
        alert(WARN, "unregistered", "cockpit 账号未注册",
              f"{cockpit_email} 不在 profiles.json 中，守护进程会跳过。")

    # --- current.json（守护进程视角）
    cur = read_json(os.path.join(ROOT, "current.json"), {}) or {}
    snap["current"] = cur
    cur_id = str(cur.get("id") or "")
    snap["cur_id"] = cur_id
    snap["cur_alias"] = cur.get("alias")
    snap["cur_email"] = cur.get("email")
    snap["switched_at"] = cur.get("switched_at")
    snap["source"] = cur.get("source")
    if acct and cur_id and cur_id != str(acct.get("id")):
        alert(CRIT, "state_mismatch", "状态文件与 cockpit 不一致",
              f"cockpit={acct.get('alias')}(id {acct.get('id')})，current.json=id {cur_id}")

    # --- 目录联接
    want_id = str(acct.get("id")) if acct else cur_id
    links = {}
    for label, link, sub in (
        ("config", os.path.join(GEMINI_HOME, "config"), "gemini-config"),
        ("antigravity-cli", os.path.join(GEMINI_HOME, "antigravity-cli"), "agy-home"),
    ):
        info = {"exists": os.path.exists(link), "junction": is_junction(link), "target": ""}
        if info["exists"]:
            try:
                info["target"] = os.path.realpath(link)
            except OSError:
                info["target"] = ""
        want = os.path.realpath(os.path.join(ROOT, want_id, sub)) if want_id else ""
        info["ok"] = bool(info["junction"] and want and info["target"].lower() == want.lower())
        links[label] = info
        if not info["ok"]:
            alert(CRIT, f"link_{label}", f"目录联接异常：{label}",
                  f"应为 {want or '(未知)'}，实际 {info['target'] or '(缺失)'}，联接={info['junction']}")
    snap["links"] = links

    # --- IDE 会话目录必须保持真实目录（设计要求永不动）
    ide = os.path.join(GEMINI_HOME, "antigravity")
    ide_junction = is_junction(ide)
    snap["ide_is_junction"] = ide_junction
    if ide_junction:
        alert(CRIT, "ide_linked", "IDE 会话目录被联接",
              "~/.gemini/antigravity 应为真实目录（各账号共用、不隔离），现在变成了联接。")

    # --- 令牌归属
    tok_path = os.path.join(ROOT, want_id, "agy-home", "antigravity-oauth-token") if want_id else ""
    tok_owner = token_email(tok_path) if tok_path and os.path.isfile(tok_path) else None
    snap["token_owner"] = tok_owner
    snap["token_present"] = bool(tok_owner)
    if tok_owner and cockpit_email and tok_owner != cockpit_email.lower():
        alert(WARN, "token_foreign", "令牌归属与当前账号不符",
              f"profile {want_id} 内令牌属于 {tok_owner}，当前账号为 {cockpit_email}")

    # --- 出口指针
    active = proxy_now("GEMINI-ACTIVE")
    snap["gemini_active"] = active
    if want_id and active and active != f"GEMINI-{want_id}":
        alert(CRIT, "proxy_mismatch", "出口指针与当前账号不符",
              f"GEMINI-ACTIVE 指向 {active}，应为 GEMINI-{want_id}")
    if want_id and active is None:
        alert(WARN, "proxy_unreadable", "读取出口指针失败",
              "mihomo 控制器无响应或 GEMINI-ACTIVE 组不存在。")

    # --- Fail-Closed 状态（panic 阻断 / 对账连续失败）
    pan = read_json(PANIC_FILE, {}) or {}
    snap["panic"] = pan
    if pan.get("active"):
        alert(CRIT, "panic_active", "Fail-Closed 阻断中",
              f"隔离无法保证（原因：{pan.get('reason') or '未知'}），Gemini/Codex 流量已被阻断。"
              f"故障排除后守护进程会自动解除。")
    else:
        streak = int(pan.get("streak") or 0)
        thr = getattr(RC, "PANIC_THRESHOLD", 2) if RC else 2
        if streak > 0:
            alert(WARN, "panic_pending", "出口对账连续失败",
                  f"原因：{pan.get('reason') or '未知'}。再失败 {max(1, thr - streak)} 轮"
                  f"将触发 Fail-Closed 阻断。")

    return snap


def collect_mid():
    """30 秒级：各组节点 / 探测端口 / 规则表。"""
    snap = {"t": time.time(), "alerts": []}

    def alert(sev, key, title, detail):
        snap["alerts"].append({"sev": sev, "key": key, "title": title, "detail": detail})

    nodes = {}
    for g in ["GEMINI-1", "GEMINI-2", "GEMINI-3", "GEMINI-4", "GEMINI-5", "CODEX-FIXED"]:
        nodes[g] = proxy_now(g)
    snap["nodes"] = nodes
    if not any(nodes.values()):
        alert(WARN, "groups_missing", "出口组读取失败",
              "7 个组均无法读取，可能 Verge 重生成配置后尚未由守护进程补齐。")

    # 节点记录核对：手动改动会在 15 秒内被守护进程采纳并写回 nodes.json，
    # 所以这里只提示、不当作故障。真正要命的是多组共用同一节点。
    want_nodes = RC.read_nodes() if RC else {}
    drift = [(g, nodes.get(g), w) for g, w in want_nodes.items() if nodes.get(g) != w]
    snap["nodes_drift"] = drift
    if drift:
        detail = "；".join(f"{g} 实际 {now or '?'} 记录 {w}" for g, now, w in drift)
        alert(WARN, "nodes_changed", "节点与记录不符",
              detail + "。若是你在 Clash 里手动改的，守护进程会在 15 秒内采纳并保存；"
                       "若是配置重载冲掉的，守护进程会按记录恢复。")

    # 多组共用同一节点 = 隔离失效（账号之间、或账号与 Codex 共用出口 IP）
    by_node = {}
    for g, now in nodes.items():
        if now:
            by_node.setdefault(now, []).append(g)
    dup = {n: gs for n, gs in by_node.items() if len(gs) > 1}
    snap["nodes_dup"] = dup
    if dup:
        detail = "；".join(f"{n} ← {'、'.join(gs)}" for n, gs in dup.items())
        alert(CRIT, "nodes_dup", "多个出口组共用同一节点",
              detail + "。共用节点意味着这些账号与 Codex 从同一个 IP 出去，隔离失效。")

    ports = {}
    for pid, p in LISTEN_PORT.items():
        ports[str(pid)] = _port_open(p)
    ports["codex"] = _port_open(CODEX_PORT)
    snap["ports"] = ports
    closed = [k for k, v in ports.items() if not v]
    if closed:
        alert(WARN, "ports_closed", "探测端口未监听",
              f"未监听：{', '.join(closed)}。守护进程会在 15 秒内补齐；持续缺失说明它没在跑。")

    rules = api_get("/rules", timeout=6) or {}
    rl = rules.get("rules") or []
    cnt = {"GEMINI-ACTIVE": 0, "CODEX-FIXED": 0}
    for r in rl:
        p = r.get("proxy")
        if p in cnt:
            cnt[p] += 1
    snap["rules_total"] = len(rl)
    snap["rules_count"] = cnt
    exp, guard_want, guard_payloads = _expected()
    snap["rules_expect"] = exp
    for g, want in exp.items():
        if want and cnt[g] < want:
            alert(WARN, f"rules_{g}", f"分流规则不足：{g}",
                  f"实际 {cnt[g]} 条，应为 {want} 条。缺规则会让部分流量走错出口。")

    # Fail-Closed 守卫：平时被前面的规则完全遮蔽，缺了它才会静默降级
    got_guard = sum(1 for r in rl
                    if r.get("proxy") == "REJECT" and r.get("payload") in guard_payloads)
    snap["guard_count"] = got_guard
    snap["guard_expect"] = guard_want
    if guard_want and got_guard < guard_want:
        alert(WARN, "guard_missing", "Fail-Closed 守卫未生效",
              f"实际 {got_guard}/{guard_want} 条。守卫缺失时，一旦 Gemini 规则丢失，"
              f"Google 流量会静默落到订阅默认出口而不是被阻断。")

    return snap


def collect_slow():
    """60 秒级：经探测端口取各账号真实出口 IP。"""
    snap = {"t": time.time(), "ip": {}, "alerts": []}
    seen = {}
    for pid, port in list(LISTEN_PORT.items()) + [("codex", CODEX_PORT)]:
        info = egress_ip_raw(port)
        if "error" in info:
            snap["ip"][pid] = {"error": info["error"]}
            continue
        ip = info.get("ip") or ""
        snap["ip"][pid] = {
            "ip": ip,
            "city": info.get("city") or "",
            "region": info.get("region") or "",
            "country": info.get("country") or "",
            "org": info.get("org") or "",
        }
        if ip:
            seen.setdefault(ip, []).append(pid)
    dup = {ip: ids for ip, ids in seen.items() if len(ids) > 1}
    if dup:
        detail = "；".join(f"{ip} 被 {'/'.join(ids)} 共用" for ip, ids in dup.items())
        snap["alerts"].append({
            "sev": WARN, "key": "ip_collision", "title": "出口 IP 重复",
            "detail": detail + "。若为不同账号，说明出口未真正隔离。",
        })
    return snap


def _port_open(port, timeout=0.3):
    s = socket.socket()
    s.settimeout(timeout)
    try:
        s.connect(("127.0.0.1", port))
        return True
    except OSError:
        return False
    finally:
        s.close()


def collect_all():
    """一次性全量采集（供自测与「立即体检」按钮用）。"""
    out = {}
    out["fast"] = collect_fast()
    out["mid"] = collect_mid()
    out["slow"] = collect_slow()
    return out


# ---------------------------------------------------------------- 渲染辅助

def fmt_uptime(snap_fast):
    """守护进程已运行时长（自 current.json 的 switched_at 起算，仅作参考）。"""
    return ""


if __name__ == "__main__":
    import pprint
    d = collect_all()
    print("=== FAST ===")
    pprint.pprint(d["fast"], width=110)
    print("\n=== MID ===")
    pprint.pprint(d["mid"], width=110)
    print("\n=== SLOW ===")
    pprint.pprint(d["slow"], width=110)
