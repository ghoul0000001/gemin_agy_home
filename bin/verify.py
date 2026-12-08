#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Gemini 多账号隔离 —— 一键体检

用法:
    python verify.py           # 静态体检（只读，几秒）
    python verify.py --live    # 额外抓取真实出站链路（需同时运行 agy/IDE）
    python verify.py --json    # 机器可读输出

退出码: 0 全部通过 / 1 存在失败项
"""
from __future__ import annotations

import base64
import json
import os
import subprocess
import sys
import time
from datetime import datetime

ROOT = os.path.expanduser("~/.gemini-profiles")
BIN = os.path.join(ROOT, "bin")
HOME = os.path.expanduser("~/.gemini")
COCKPIT_STATE = os.path.expanduser("~/.cockpit_tools/current_account.json")

# 设计与账号编号的对应关系（可在 profiles.json 里用 "proxy" 字段覆盖）
DEFAULT_NODES = {
    "1": "香港家宽 01",
    "2": "香港家宽 02",
    "3": "香港家宽 03",
    "4": "香港家宽 04",
    "5": "香港 01",
}
CODEX_NODE = "日本 01"

RESULTS: list[tuple[str, bool, str]] = []


def add(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, ok, detail))


def read_json(path, default=None):
    try:
        with open(path, encoding="utf-8-sig") as f:
            return json.load(f)
    except Exception:
        return default


def token_email(path: str) -> str | None:
    """从 antigravity-oauth-token 的 id_token 里解出邮箱。"""
    try:
        with open(path, encoding="utf-8") as f:
            tok = json.load(f).get("id_token")
        if not tok:
            return None
        payload = tok.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        return json.loads(base64.urlsafe_b64decode(payload)).get("email")
    except Exception:
        return None


# ---------------------------------------------------------------- 1. 守护进程
def check_daemon() -> None:
    pid_file = os.path.join(ROOT, "logs", "daemon.pid")
    if not os.path.isfile(pid_file):
        add("守护进程运行中", False, "找不到 daemon.pid")
        return
    try:
        pid = int(open(pid_file, encoding="utf-8").read().strip())
    except Exception:
        add("守护进程运行中", False, "daemon.pid 内容非法")
        return
    out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"],
                         capture_output=True, text=True, errors="replace").stdout
    alive = str(pid) in out
    add("守护进程运行中", alive, f"PID {pid}" + ("" if alive else "（进程已消失）"))

    # 只看「本次启动」之后的日志,历史异常不算当前故障
    log = os.path.join(ROOT, "logs", "daemon.log")
    if os.path.isfile(log):
        lines = open(log, encoding="utf-8", errors="replace").read().splitlines()
        start = 0
        for i in range(len(lines) - 1, -1, -1):
            if "daemon 启动" in lines[i]:
                start = i
                break
        seg = lines[start:]
        bad = sum(1 for l in seg if "Traceback" in l or "异常" in l)
        add("本次启动后无异常", bad == 0,
            f"{len(seg)} 行日志，命中 {bad} 处")


# ------------------------------------------------------------ 2. 状态一致性
def check_consistency(reg, cur) -> str:
    """返回当前 profile id（用于后续检查）。"""
    cockpit = read_json(COCKPIT_STATE, {}) or {}
    email = (cockpit.get("email") or "").lower()
    by_email = {p["email"].lower(): p for p in reg.get("profiles", [])}
    acct = by_email.get(email)

    if not acct:
        add("cockpit 账号已注册", False, f"cockpit 当前 {email or '(空)'} 不在注册表")
        return str(cur.get("id", "1"))

    add("cockpit 账号已注册", True, f"{acct['alias']} / {acct['email']}")

    cur_id = str(cur.get("id", ""))
    ok = cur_id == str(acct["id"])
    add("current.json 与 cockpit 一致", ok,
        f"current={cur_id} cockpit={acct['id']}")

    # 守护进程记录的出口组是否对应当前账号
    grp = str(cur.get("proxy_group", ""))
    add("current.json 出口组对应账号",
        grp.endswith(f"GEMINI-{acct['id']}") or grp == "ok:" + grp.split(":")[-1],
        grp or "(空)")
    return str(acct["id"])


# ---------------------------------------------------------------- 3. 目录联接
def check_links(pid: str) -> None:
    sys.path.insert(0, BIN)
    try:
        import junction as J
    except Exception as e:  # noqa: BLE001
        add("联接检查", False, f"无法加载 junction.py: {e}")
        return

    expect = {
        "config": os.path.join(ROOT, pid, "gemini-config"),
        "antigravity-cli": os.path.join(ROOT, pid, "agy-home"),
    }
    for name, target in expect.items():
        link = os.path.join(HOME, name)
        if not os.path.lexists(link):
            add(f"联接 {name}", False, "不存在")
            continue
        if not J.is_junction(link):
            add(f"联接 {name}", False, "是真实目录，不是联接")
            continue
        actual = J.read_target(link) or ""
        # expanduser 会保留正斜杠,必须规范化后再比
        same = os.path.normcase(os.path.normpath(actual)) == \
            os.path.normcase(os.path.normpath(target))
        short = os.path.basename(os.path.normpath(actual))
        add(f"联接 {name}", same, f"-> profiles/{short}")

    # IDE 数据必须保持独立真实目录
    ide = os.path.join(HOME, "antigravity")
    if os.path.lexists(ide):
        add("IDE 会话目录未被联接", not J.is_junction(ide),
            "独立真实目录" if not J.is_junction(ide) else "被做成了联接")
    else:
        add("IDE 会话目录未被联接", True, "不存在（尚未打开过 IDE）")


# ------------------------------------------------------------ 4. 目录卫生
FORBIDDEN = ("conversation_summaries.db", "conversation_summaries.db-wal",
             "conversation_summaries.db-shm", "history.jsonl",
             "jetbox_summaries_proto.pb", "jetski_state.pbtxt")


def scan_for_foreign(path: str, foreign: list[str]) -> list[str]:
    """在文件里找别的账号邮箱 —— 这是串号最直接的物证。"""
    try:
        raw = open(path, "rb").read(8 * 1024 * 1024).lower()
    except OSError:
        return []
    return [e for e in foreign if e.encode().lower() in raw]


def check_hygiene(reg) -> None:
    profiles = reg.get("profiles", [])
    emails = {p["id"]: p["email"].lower() for p in profiles}
    primary = str(reg.get("primary") or "1")  # 主账号保留自有全量历史,不参与清空判定

    for pid in sorted(emails):
        base = os.path.join(ROOT, pid)
        agy = os.path.join(base, "agy-home")
        gem = os.path.join(base, "gemini-config")
        if not os.path.isdir(agy):
            add(f"profile {pid} 目录完整", False, "agy-home 缺失")
            continue

        mine = emails[pid]
        foreign = [e for i, e in emails.items() if i != pid]

        # 1) 会话文件里是否混入其他人的邮箱
        leaks, total_mb = [], 0.0
        for rel in FORBIDDEN + ("brain", "annotations"):
            p = os.path.join(agy, rel)
            if os.path.isfile(p):
                total_mb += os.path.getsize(p) / 1048576
                leaks += [f"{rel}<{e}>" for e in scan_for_foreign(p, foreign)]
            elif os.path.isdir(p):
                for root, _, files in os.walk(p):
                    for f in files[:200]:
                        fp = os.path.join(root, f)
                        try:
                            total_mb += os.path.getsize(fp) / 1048576
                        except OSError:
                            continue
                        leaks += scan_for_foreign(fp, foreign)
        if os.path.isdir(os.path.join(gem, "projects")):
            for root, _, files in os.walk(os.path.join(gem, "projects")):
                for f in files:
                    leaks += scan_for_foreign(os.path.join(root, f), foreign)

        if pid == primary:
            add(f"profile {pid} 主账号自有历史", True,
                f"{total_mb:.1f} MB（主账号，保留全量）")
        else:
            add(f"profile {pid} 无他人会话数据", not leaks,
                "、".join(sorted(set(leaks))[:3]) if leaks
                else f"{total_mb:.1f} MB，仅本人数据")

        tok = os.path.join(agy, "antigravity-oauth-token")
        if os.path.isfile(tok):
            owner = token_email(tok)
            add(f"profile {pid} 令牌归属正确", (owner or "").lower() == mine,
                owner or "无法解析")
        else:
            add(f"profile {pid} 令牌归属正确", True, "无令牌（切换时由 cockpit 写入）")


# ------------------------------------------------------------ 5. 安装指纹
def check_installation_id(reg) -> None:
    vals = {}
    for p in reg.get("profiles", []):
        f = os.path.join(ROOT, p["id"], "agy-home", "installation_id")
        if os.path.isfile(f):
            vals[p["id"]] = open(f, encoding="utf-8").read().strip()
    dup = len(vals) - len(set(vals.values()))
    add("各账号安装指纹互不相同", dup == 0,
        f"{len(vals)} 份，重复 {dup} 组" if dup else f"{len(vals)} 份均唯一")


# ------------------------------------------------------------ 6. Clash 组
def check_clash_groups(reg, cur_id: str) -> None:
    sys.path.insert(0, BIN)
    try:
        import mihomo_api as M
        proxies = json.loads(M.call("GET", "/proxies")[1])["proxies"]
    except Exception as e:  # noqa: BLE001
        add("读取 mihomo 内核", False, str(e)[:100])
        return

    want = [f"GEMINI-{i}" for i in range(1, 6)] + ["GEMINI-ACTIVE", "CODEX-FIXED"]
    missing = [n for n in want if n not in proxies]
    add("7 个出口组存在", not missing, "缺失: " + "、".join(missing) if missing else "全部就位")

    if "GEMINI-ACTIVE" in proxies:
        now = proxies["GEMINI-ACTIVE"].get("now")
        add("GEMINI-ACTIVE 指向当前账号", now == f"GEMINI-{cur_id}",
            f"{now}（应为 GEMINI-{cur_id}）")

    overrides = {p["id"]: p.get("proxy") for p in reg.get("profiles", [])}
    for i in range(1, 6):
        g = f"GEMINI-{i}"
        if g not in proxies:
            continue
        now = str(proxies[g].get("now") or "")
        keyword = overrides.get(str(i)) or DEFAULT_NODES.get(str(i), "")
        ok = keyword in now
        add(f"GEMINI-{i} 出口节点符合设计", ok, f"{now}（期望含「{keyword}」）")

    if "CODEX-FIXED" in proxies:
        now = str(proxies["CODEX-FIXED"].get("now") or "")
        add("CODEX-FIXED 固定日本 01", CODEX_NODE in now, now)


# ------------------------------------------------------------ 7. 分流规则
CRITICAL_HOSTS = [
    "accounts.google.com", "oauth2.googleapis.com", "www.googleapis.com",
    "play.googleapis.com", "cloudcode-pa.googleapis.com",
    "daily-cloudcode-pa.googleapis.com", "generativelanguage.googleapis.com",
    "antigravity.googleapis.com", "gemini.google.com",
    "lh3.googleusercontent.com", "www.gstatic.com",
    "api.openai.com", "chatgpt.com",
]


def check_clash_rules() -> None:
    sys.path.insert(0, BIN)
    try:
        import mihomo_api as M
        rules = json.loads(M.call("GET", "/rules")[1])["rules"]
    except Exception as e:  # noqa: BLE001
        add("读取规则表", False, str(e)[:100])
        return

    gem = [i for i, r in enumerate(rules) if r.get("proxy") == "GEMINI-ACTIVE"]
    cdx = [i for i, r in enumerate(rules) if r.get("proxy") == "CODEX-FIXED"]
    add("Gemini 分流规则已加载", len(gem) >= 40, f"{len(gem)} 条")
    add("Codex 分流规则已加载", len(cdx) >= 4, f"{len(cdx)} 条")
    if not gem or not cdx:
        return

    head = min(gem + cdx)
    # 专用规则必须排在最前,否则会被通用 google/openai 规则抢走
    steal = [i for i, r in enumerate(rules[:head])
             if any(k in str(r.get("payload", "")).lower()
                    for k in ("gemini", "antigravity", "cloudcode",
                              "googleapis", "openai", "chatgpt"))]
    add("专用规则优先于通用规则", not steal,
        f"其前有 {len(steal)} 条会抢占" if steal else f"占据第 1–{max(gem + cdx)} 位")

    # 登录链 + 业务链是否被完整覆盖（漏一条就会从别的账号出口出去）
    def covered(host: str) -> bool:
        h = host.lower()
        for i in gem + cdx:
            r = rules[i]
            p = str(r.get("payload", "")).lower()
            t = str(r.get("type", ""))
            if t == "Domain" and p == h:
                return True
            if t == "DomainSuffix" and (h == p or h.endswith("." + p)):
                return True
            if t == "DomainKeyword" and p in h:
                return True
            if t == "GeoSite" and "google" in p:
                return True
        return False

    miss = [h for h in CRITICAL_HOSTS if not covered(h)]
    add("关键域名全覆盖", not miss,
        "漏: " + "、".join(miss[:4]) if miss else f"{len(CRITICAL_HOSTS)} 个关键域名均命中")


# ------------------------------------------------------------ 8. 内核 TUN
def check_tun() -> None:
    sys.path.insert(0, BIN)
    try:
        import mihomo_api as M
        cfg = json.loads(M.call("GET", "/configs")[1])
    except Exception as e:  # noqa: BLE001
        add("内核配置可读", False, str(e)[:100])
        return
    tun = cfg.get("tun") or {}
    add("TUN 模式生效", bool(tun.get("enable")),
        f"enable={tun.get('enable')} stack={tun.get('stack')} mode={cfg.get('mode')}")


# ------------------------------------------------------------ 9. 用户级变量
def check_env() -> None:
    ps = ("[Environment]::GetEnvironmentVariable('GEMINI_API_KEY','User')")
    try:
        out = subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                             capture_output=True, text=True, errors="replace",
                             timeout=30).stdout.strip()
    except Exception as e:  # noqa: BLE001
        add("用户级 GEMINI_API_KEY 未被改动", False, f"读取失败: {e}")
        return
    ok = out.startswith("AQ.") and 40 <= len(out) <= 70
    add("用户级 GEMINI_API_KEY 未被改动", ok,
        f"len={len(out)} prefix={out[:6]}..." if out else "为空（可能已被改动）")


# ------------------------------------------------------------ 10. 真实出口 IP
def egress_ip(port: int, timeout: int = 18) -> dict:
    """通过指定的固定出口端点访问 ipinfo，返回 {ip, country, city, org}。"""
    try:
        r = subprocess.run(
            ["curl", "-s", "--socks5-hostname", f"127.0.0.1:{port}",
             "--max-time", str(timeout), "https://ipinfo.io/json"],
            capture_output=True, text=True, errors="replace", timeout=timeout + 5,
        )
        return json.loads(r.stdout) if r.stdout.strip().startswith("{") else {}
    except Exception:  # noqa: BLE001
        return {}


def check_egress_ip(reg) -> None:
    sys.path.insert(0, BIN)
    try:
        import runtime_cfg as R
    except Exception as e:  # noqa: BLE001
        add("出口 IP 探测", False, f"无法加载端口表: {e}")
        return

    seen = {}
    for pid, port in sorted(R.LISTEN_PORT.items()):
        info = egress_ip(port)
        if not info.get("ip"):
            add(f"账号 {pid} 出口可连通", False, f"端口 {port} 无响应")
            continue
        seen[pid] = info["ip"]
        add(f"账号 {pid} 出口 IP", True,
            f"{info['ip']}  {info.get('country')}/{info.get('city')}  "
            f"{str(info.get('org'))[:26]}  (:{port})")

    dup = len(seen) - len(set(seen.values()))
    add("5 个账号出口 IP 互不相同", dup == 0,
        f"重复 {dup} 组" if dup else f"{len(seen)} 个 IP 均唯一")

    cdx = egress_ip(R.CODEX_PORT)
    if cdx.get("ip"):
        clash = [v for v in seen.values() if v == cdx["ip"]]
        add("Codex 出口与 Gemini 相互独立", not clash,
            f"{cdx['ip']}  {cdx.get('country')}/{cdx.get('city')}")
    else:
        add("Codex 出口与 Gemini 相互独立", False,
            f"端口 {R.CODEX_PORT} 无响应")


def check_live() -> None:
    sys.path.insert(0, BIN)
    try:
        import mihomo_api as M
        conns = json.loads(M.call("GET", "/connections")[1]).get("connections") or []
    except Exception as e:  # noqa: BLE001
        add("抓取活动连接", False, str(e)[:100])
        return

    keys = ("google", "gemini", "antigravity", "run.app", "openai", "chatgpt")
    rows = []
    for c in conns:
        m = c.get("metadata") or {}
        host = str(m.get("host") or m.get("destinationIP") or "")
        if any(k in host.lower() for k in keys):
            chain = " > ".join(c.get("chains") or [])
            rows.append((host, chain))

    if not rows:
        add("真实出站链路", True, "当前无 AI 相关连接（运行 agy 或打开 IDE 后重试）")
        return

    gem = [r for r in rows if any(k in r[1] for k in ("GEMINI-",))]
    bad_gem = [r for r in gem if "GEMINI-ACTIVE" not in r[1]]
    add("Gemini 流量走专用出口", not bad_gem,
        f"{len(gem)} 条连接" + (f"，{len(bad_gem)} 条未走 GEMINI-ACTIVE" if bad_gem else ""))

    cdx = [r for r in rows if "CODEX-FIXED" in r[1]]
    for host, chain in (cdx or rows)[:3]:
        add(f"  样本 {host[:32]}", True, chain)


# ---------------------------------------------------------------- 主流程
def main() -> int:
    live = "--live" in sys.argv
    do_ip = "--ip" in sys.argv or "--full" in sys.argv
    as_json = "--json" in sys.argv

    reg = read_json(os.path.join(ROOT, "profiles.json"), {}) or {}
    cur = read_json(os.path.join(ROOT, "current.json"), {}) or {}

    check_daemon()
    pid = check_consistency(reg, cur)
    check_links(pid)
    check_hygiene(reg)
    check_installation_id(reg)
    check_clash_groups(reg, pid)
    check_clash_rules()
    check_tun()
    check_env()
    if live:
        check_live()
    if do_ip:
        check_egress_ip(reg)

    fails = [r for r in RESULTS if not r[1]]
    if as_json:
        print(json.dumps({"profile": pid, "pass": len(RESULTS) - len(fails),
                          "fail": len(fails),
                          "items": [{"name": n, "ok": o, "detail": d}
                                    for n, o, d in RESULTS]},
                         ensure_ascii=False, indent=2))
        return 0 if not fails else 1

    print(f"\nGemini 多账号隔离 · 体检报告   {datetime.now():%Y-%m-%d %H:%M:%S}")
    print(f"当前 profile: {pid}   项数: {len(RESULTS)}\n" + "-" * 78)
    for name, ok, detail in RESULTS:
        mark = "PASS" if ok else "FAIL"
        print(f"[{mark}] {name:<28s} {detail}")
    print("-" * 78)
    print(f"通过 {len(RESULTS) - len(fails)} / {len(RESULTS)}"
          + (f"   ❌ {len(fails)} 项未通过" if fails else "   ✅ 全部通过"))
    if fails:
        print("\n未通过项:")
        for n, _, d in fails:
            print(f"  · {n}: {d}")
    return 0 if not fails else 1


if __name__ == "__main__":
    sys.exit(main())
