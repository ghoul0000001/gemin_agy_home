#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""切号演练：真实切到目标账号，验证全链路联动，再切回原账号。

用法:
    python verify-switch.py 2          # 切到账号 2，验证后切回原账号
    python verify-switch.py 2 --keep   # 切到账号 2 并保持

验证内容:
    1. cockpit 账号确实变了
    2. 目录联接在 15 秒内自动重指
    3. current.json / 出口指针同步
    4. 目标 profile 里只有本人的令牌
    5. Codex 出口全程未变（切号不该碰它）
    6. 切回后状态完全复原
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time

ROOT = os.path.expanduser("~/.gemini-profiles")
BIN = os.path.join(ROOT, "bin")
PY = sys.executable
VERIFY = os.path.join(BIN, "verify.py")
SWITCH = os.path.join(BIN, "cockpit_switch.py")


def read_json(p, d=None):
    try:
        with open(p, encoding="utf-8-sig") as f:
            return json.load(f)
    except Exception:
        return d


def mihomo():
    sys.path.insert(0, BIN)
    import mihomo_api as M
    return M


def proxies():
    M = mihomo()
    return json.loads(M.call("GET", "/proxies")[1])["proxies"]


def links():
    sys.path.insert(0, BIN)
    import junction as J
    out = {}
    for n in ("config", "antigravity-cli"):
        p = os.path.join(os.path.expanduser("~/.gemini"), n)
        out[n] = os.path.basename(os.path.dirname(J.read_target(p) or "")) \
            if J.is_junction(p) else "(非联接)"
    return out


def wait_until(fn, timeout=25, interval=1.0):
    end = time.time() + timeout
    while time.time() < end:
        try:
            if fn():
                return True
        except Exception:
            pass
        time.sleep(interval)
    return False


def switch_to(acct_id: str) -> bool:
    r = subprocess.run([PY, SWITCH, acct_id], capture_output=True, text=True,
                       errors="replace", timeout=90)
    ok = r.returncode == 0
    if not ok:
        print(f"   切号命令失败: {(r.stdout + r.stderr)[:200]}")
    return ok


def main() -> int:
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    keep = "--keep" in sys.argv
    if not args:
        print("用法: python verify-switch.py <账号编号> [--keep]")
        return 2
    target = args[0]

    reg = read_json(os.path.join(ROOT, "profiles.json"), {}) or {}
    by_id = {str(p["id"]): p for p in reg.get("profiles", [])}
    if target not in by_id:
        print(f"账号 {target} 不在注册表里")
        return 2

    origin = str((read_json(os.path.join(ROOT, "current.json"), {}) or {}).get("id", "1"))
    checks: list[tuple[str, bool, str]] = []

    def rec(name, ok, detail=""):
        checks.append((name, ok, detail))
        print(f"  [{'PASS' if ok else 'FAIL'}] {name:<26s} {detail}")

    print(f"\n切号演练: {origin} -> {target}"
          f"（{by_id[target]['alias']}）{'，保持' if keep else '，之后切回'}")
    print("-" * 70)

    before_codex = proxies().get("CODEX-FIXED", {}).get("now")

    # --- 执行切换 ---
    if not switch_to(by_id[target]["cockpit_account_id"]):
        return 1

    changed = wait_until(lambda: str(
        (read_json(os.path.join(ROOT, "current.json"), {}) or {}).get("id")) == target)
    rec("守护进程已响应切号", changed, f"用时 ≤ {25}s" if changed else "超时未联动")
    if not changed:
        print("\n切号未联动，中止演练（当前状态可能需要人工检查）")
        return 1

    lk = links()
    rec("目录联接已重指", lk.get("config") == target and lk.get("antigravity-cli") == target,
        f"config->{lk.get('config')} cli->{lk.get('antigravity-cli')}")

    cur = read_json(os.path.join(ROOT, "current.json"), {}) or {}
    rec("current.json 记录正确", str(cur.get("email", "")).lower() == by_id[target]["email"].lower(),
        f"{cur.get('alias')} / {cur.get('email')}")
    rec("出口指针已切换", str(cur.get("proxy_group", "")).endswith(f"GEMINI-{target}"),
        str(cur.get("proxy_group")))

    p = proxies()
    rec("内核 GEMINI-ACTIVE 已跟随", p.get("GEMINI-ACTIVE", {}).get("now") == f"GEMINI-{target}",
        str(p.get("GEMINI-ACTIVE", {}).get("now")))
    node = str(p.get(f"GEMINI-{target}", {}).get("now") or "")
    rec(f"账号 {target} 出口节点", bool(node), node)

    after_codex = p.get("CODEX-FIXED", {}).get("now")
    rec("Codex 出口未被影响", after_codex == before_codex,
        f"{before_codex} -> {after_codex}")

    # 目标 profile 令牌归属
    tok = os.path.join(ROOT, target, "agy-home", "antigravity-oauth-token")
    if os.path.isfile(tok):
        import base64
        try:
            t = json.load(open(tok, encoding="utf-8"))["id_token"].split(".")[1]
            t += "=" * (-len(t) % 4)
            owner = json.loads(base64.urlsafe_b64decode(t)).get("email")
        except Exception:
            owner = None
        rec("目标令牌属于本人", (owner or "").lower() == by_id[target]["email"].lower(),
            owner or "无法解析")
    else:
        rec("目标令牌属于本人", True, "无令牌（尚未登录过）")

    # 静态体检（在新账号状态下）
    print("\n  新账号状态下完整体检:")
    r = subprocess.run([PY, VERIFY], capture_output=True, text=True, errors="replace")
    tail = [l for l in r.stdout.splitlines() if l.startswith("通过")]
    print(f"    {tail[0] if tail else '（体检未产出结论）'}")

    # --- 切回 ---
    restored = True
    if not keep:
        print(f"\n切回账号 {origin} …")
        if not switch_to(by_id[origin]["cockpit_account_id"]):
            restored = False
        else:
            restored = wait_until(lambda: str(
                (read_json(os.path.join(ROOT, "current.json"), {}) or {}).get("id")) == origin)
        p2 = proxies()
        rec("已切回原账号", restored,
            f"GEMINI-ACTIVE={p2.get('GEMINI-ACTIVE', {}).get('now')}")
        rec("切回后 Codex 仍为日本 01",
            p2.get("CODEX-FIXED", {}).get("now") == before_codex,
            str(p2.get("CODEX-FIXED", {}).get("now")))

    fails = [c for c in checks if not c[1]]
    print("-" * 70)
    print(f"演练结论: 通过 {len(checks) - len(fails)} / {len(checks)}"
          + ("   ✅" if not fails else "   ❌ 存在失败项"))
    for n, _, d in fails:
        print(f"  · {n}: {d}")
    return 0 if not fails else 1


if __name__ == "__main__":
    sys.exit(main())
