#!/usr/bin/env python3
"""把 Merge 层里的 GEMINI-* 组与规则注入 Verge 的运行时配置，并通过 API 热重载。

为什么需要：Clash Verge 只在用户在界面点「应用配置」时才会把 merge 文件
合并进内核配置，而那段运行时目录在 ProgramData 下、普通权限改不了。
本模块读取 Verge 已经生成好的 clash-verge.yaml（含 TUN / DNS / 控制器等
关键段落），把 merge 文件中的 prepend 块原样插进去，再用 payload 方式
热重载内核。这样既不动订阅、也不需要重启内核或改系统权限。

注意：必须以 clash-verge.yaml 为基底。用订阅原文重载会丢掉 TUN 和 DNS，
导致透明代理失效（实测过）。
"""
import json
import os
import re
import time

VERGE_DIR = os.path.join(
    os.environ.get("APPDATA", ""), "io.github.clash-verge-rev.clash-verge-rev"
)
PROFILES_DIR = os.path.join(VERGE_DIR, "profiles")
RUNTIME_CFG = os.path.join(VERGE_DIR, "clash-verge.yaml")
PROFILES_YAML = os.path.join(VERGE_DIR, "profiles.yaml")
MARK = "# gemini-profiles-injected"

# ---------------------------------------------------------------------------
# Fail-Closed（panic 模式）
#
# 背景：规则一旦没生效，Google 流量会落到订阅自带的 GEOSITE,google -> 🧲 海外AI，
# 流量照样通、但出口已经不是账号绑定的那个，用户完全无感 —— 这就是「静默降级」。
#
# 策略：ensure() 连续失败达到阈值后，把本机所有指向我们组的规则连同内置核心域名
# 清单一起改写成 REJECT，让流量直接断掉。宁可连不上，也不串号。
# 故障排除后，下一轮巡检会自动重建正常规则并解除 panic。
# ---------------------------------------------------------------------------
PROFILES_ROOT = os.path.join(os.environ.get("USERPROFILE", ""), ".gemini-profiles")
LOG_FILE = os.path.join(PROFILES_ROOT, "logs", "daemon.log")
PANIC_FILE = os.path.join(PROFILES_ROOT, "logs", "panic.json")
NODES_FILE = os.path.join(PROFILES_ROOT, "nodes.json")
PANIC_THRESHOLD = 2      # 连续失败几轮才阻断（避免一次 API 抖动就断网）
PANIC_COOLDOWN = 60      # panic 生效期间，最少隔多少秒才允许再次注入

OUR_GROUPS = {"GEMINI-ACTIVE", "CODEX-FIXED"} | {f"GEMINI-{i}" for i in range(1, 6)}

# 内置核心域名清单：即使增强文件整个丢了（这正是 panic 的典型诱因），
# 也能保证 Gemini / Codex 链路被阻断而不是漏到别的出口。
CORE_GUARD = [
    "DOMAIN,accounts.google.com",
    "DOMAIN-SUFFIX,googleapis.com",
    "DOMAIN-SUFFIX,google.com",
    "DOMAIN-SUFFIX,gstatic.com",
    "DOMAIN-SUFFIX,googleusercontent.com",
    "DOMAIN-SUFFIX,withgoogle.com",
    "DOMAIN,apis.google.com",
    "DOMAIN-SUFFIX,antigravity.google",
    "DOMAIN-SUFFIX,antigravity-unleash.goog",
    "DOMAIN-SUFFIX,run.app",
    "DOMAIN-SUFFIX,ai.studio",
    "DOMAIN,ai.google.dev",
    "DOMAIN-SUFFIX,deepmind.com",
    "DOMAIN-SUFFIX,gemini.google.com",
    "DOMAIN-SUFFIX,generativelanguage.googleapis.com",
    "DOMAIN-SUFFIX,cloudaicompanion.googleapis.com",
    "DOMAIN,antigravity.googleapis.com",
    "DOMAIN,antigravity-pa.googleapis.com",
    "DOMAIN,cloudcode-pa.googleapis.com",
    "DOMAIN-KEYWORD,openai",
    "DOMAIN-SUFFIX,chatgpt.com",
    "DOMAIN-SUFFIX,oaistatic.com",
    "DOMAIN-SUFFIX,oaiusercontent.com",
    "DOMAIN-SUFFIX,ai.com",
]


def _log(msg):
    try:
        os.makedirs(os.path.dirname(LOG_FILE), exist_ok=True)
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}\n")
    except OSError:
        pass


def read_panic():
    try:
        with open(PANIC_FILE, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def write_panic(d):
    try:
        os.makedirs(os.path.dirname(PANIC_FILE), exist_ok=True)
        with open(PANIC_FILE, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False, indent=2)
    except OSError:
        pass


def _reject_target(line):
    """把一条指向我们组的规则改写成 REJECT；其它规则原样返回。"""
    s = line.strip()
    if not s.startswith("- "):
        return line
    head, sep, tail = s.rpartition(",")
    if not sep or tail.strip().strip("\"'") not in OUR_GROUPS:
        return line
    indent = line[: len(line) - len(line.lstrip())]
    return f"{indent}- {head[2:].strip()},REJECT"


def _panic_guard_rules():
    """内置清单 + 增强文件里现有的专用规则，去重后统一改成 REJECT。"""
    seen, out = set(), []

    def add(rule):
        r = rule.strip()
        if r and r not in seen:
            seen.add(r)
            out.append(r)

    for r in CORE_GUARD:
        add(r)
    rf = _option_file("rules")
    if rf:
        items = _prepend_items(
            rf, keep=lambda s: "GEMINI-ACTIVE" in s or "CODEX-FIXED" in s)
        for ln in items.splitlines():
            s = ln.strip()
            if not s.startswith("- "):
                continue
            head, sep, _ = s.rpartition(",")
            if sep:
                add(head[2:])
    return out


def build_panic_payload():
    """生成「全部阻断」配置：Gemini / Codex 相关流量一律 REJECT。

    不注入任何组、也不带 listeners（它们引用可能已不存在的组，会让内核拒绝加载）。
    """
    try:
        base = open(RUNTIME_CFG, encoding="utf-8", newline="").read()
    except OSError:
        return None
    out = _strip_listeners(base)
    for key in ("prepend-proxy-groups", "prepend-rules"):
        out = _strip_key(out, key)
    m = re.search(r"(?ms)^rules:[ \t]*\r?\n(.*?)(?=^[A-Za-z][\w-]*:|\Z)", out)
    if not m:
        return None
    nl = "\r\n" if "\r\n" in out else "\n"
    indent = " " * _list_indent(out, "rules")
    block = m.group(1)
    rewritten = [_reject_target(ln) for ln in block.splitlines()]
    guard = [f"{indent}- {r},REJECT" for r in _panic_guard_rules()]
    new_block = nl.join(guard + rewritten) + nl
    return out[: m.start(1)] + new_block + out[m.end(1):]


def _api_alive(M):
    try:
        st, _ = M.call("GET", "/version")
        return 200 <= st < 300
    except Exception:  # noqa: BLE001
        return False


# ---------------------------------------------------------------------------
# 节点选择守护
#
# 实测坑：PUT /configs 热重载后，mihomo 会把各组的选择重置成内核默认值。
# 2026-12-08 就因为这个踩过一次：重载后 GEMINI-1 变成「日本 01」，
# 与 CODEX-FIXED 同出口，账号 1 与 Codex 共用 IP，隔离直接失效。
#
# 策略（2026-12-08 修正）：
#   - 刚发生重载      -> 按 nodes.json 摆回去（重载把选择冲掉了）
#   - 没重载却不一样  -> 判定为用户在 Clash 里手动改的，采纳并写回 nodes.json
#
# 早先版本是「只要不一致就摆回去」，等于把节点写死，用户在 Verge 里选的
# 节点 15 秒内就被改回（17:00 孟加拉被改回香港家宽 01 就是这个）。
# ---------------------------------------------------------------------------
LAST_RELOAD_TS = 0.0


def read_nodes():
    try:
        with open(NODES_FILE, encoding="utf-8-sig") as f:
            d = json.load(f)
        n = d.get("nodes") if isinstance(d, dict) else None
        return {str(k): str(v) for k, v in (n or {}).items()}
    except (OSError, ValueError):
        return {}


def write_nodes(mapping, note=""):
    """把节点记录写回 nodes.json，保留说明字段并留一份上一版。"""
    try:
        with open(NODES_FILE, encoding="utf-8-sig") as f:
            doc = json.load(f)
    except (OSError, ValueError):
        doc = {}
    if not isinstance(doc, dict):
        doc = {}
    old = {str(k): str(v) for k, v in (doc.get("nodes") or {}).items()}
    if old:
        doc["_previous"] = old
    doc["nodes"] = {str(k): str(v) for k, v in mapping.items()}
    doc["_updated"] = time.strftime("%Y-%m-%d %H:%M:%S")
    if note:
        doc["_last_change"] = note
    tmp = NODES_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(doc, f, ensure_ascii=False, indent=2)
        f.write("\n")
    os.replace(tmp, NODES_FILE)


def current_nodes(M):
    """读出各托管组当前选中的节点。"""
    out = {}
    for g in read_nodes():
        try:
            st, raw = M.call("GET", f"/proxies/{g}")
            if not (200 <= st < 300):
                continue
            now = json.loads(raw).get("now")
        except Exception:  # noqa: BLE001
            continue
        if now:
            out[g] = now
    return out


def adopt_nodes(M):
    """把内核里的手动改动记进 nodes.json。返回 [(组, 旧, 新)]。"""
    saved = read_nodes()
    if not saved:
        return []
    changes = [(g, saved[g], now) for g, now in current_nodes(M).items()
               if g in saved and now != saved[g]]
    if not changes:
        return []
    merged = dict(saved)
    for g, _old, new in changes:
        merged[g] = new
    note = "; ".join(f"{g}: {o} -> {n}" for g, o, n in changes)
    try:
        write_nodes(merged, note=note)
    except OSError as e:
        _log(f"节点记录写入失败: {e}")
        return []
    for g, o, n in changes:
        _log(f"采纳手动节点变更 {g}: {o} -> {n}")
    return changes


def duplicate_nodes(M):
    """返回被多个托管组共用的节点 {节点: [组...]}，即隔离失效的信号。"""
    seen = {}
    for g, now in current_nodes(M).items():
        seen.setdefault(now, []).append(g)
    return {n: gs for n, gs in seen.items() if len(gs) > 1}


def nodes_drift(M):
    """返回 [(组, 实际, 期望)]，空列表表示全部符合记录。"""
    drift = []
    for g, want in read_nodes().items():
        try:
            st, raw = M.call("GET", f"/proxies/{g}")
            if not (200 <= st < 300):
                continue
            now = json.loads(raw).get("now")
        except Exception:  # noqa: BLE001
            continue
        if now != want:
            drift.append((g, now, want))
    return drift


def enforce_nodes(M):
    """把各组节点选择摆回 nodes.json。返回实际改动列表。"""
    changed = []
    for g, now, want in nodes_drift(M):
        try:
            st, raw = M.call("PUT", f"/proxies/{g}", {"name": want})
        except Exception as e:  # noqa: BLE001
            changed.append(f"{g}:{now}->{want}:error:{e}")
            continue
        ok = 200 <= st < 300
        changed.append(f"{g}:{now}->{want}:{'ok' if ok else st}")
        if ok:
            _log(f"节点选择已复位 {g}: {now} -> {want}")
    return changed


# ---------------------------------------------------------------------------
# 陈旧连接清理
#
# mihomo 在连接建立那一刻就绑定了出口节点，之后改组的选择**不会**让已存在
# 的连接改道。所以节点漂移被复位后，漂移期间建立的连接会继续走错误出口。
# 长连接尤其危险：Google GCM 的 mtalk.google.com 能活数小时。
# 2026-12-08 实测抓到两条：一条走日本 01（GEMINI-1），一条走日本 03（GEMINI-3，
# 当时 GEMINI-ACTIVE 指向账号 3），分别存活 31 和 170 分钟。
# 因此复位节点后必须主动掐掉这些连接，让客户端按正确节点重连。
# ---------------------------------------------------------------------------
_NON_NODE_LEAVES = {"DIRECT", "REJECT", "PASS", "COMPATIBLE", "GLOBAL"}


def stale_connections(M):
    """找出经过托管组、但出口节点与 nodes.json 不符的连接。"""
    want = read_nodes()
    if not want:
        return []
    try:
        st, raw = M.call("GET", "/connections")
        if not (200 <= st < 300):
            return []
        conns = (json.loads(raw) or {}).get("connections") or []
    except Exception:  # noqa: BLE001
        return []

    stale = []
    for c in conns:
        chains = c.get("chains") or []
        if not chains:
            continue
        leaf = chains[0]
        if leaf in _NON_NODE_LEAVES:
            continue
        # chains 是「叶子在前」，所以第一个托管组就是最贴近出口的那个
        groups = [g for g in chains if g in want]
        if not groups:
            continue
        # 叶子本身是组名（没落到具体节点）时不处理，避免误杀
        if leaf in want:
            continue
        expect = want[groups[0]]
        if leaf != expect:
            md = c.get("metadata") or {}
            stale.append({
                "id": c.get("id"),
                "host": md.get("host") or md.get("destinationIP") or "?",
                "port": md.get("destinationPort"),
                "chains": list(chains),
                "expect": expect,
            })
    return stale


def close_stale(M):
    """掐掉出口节点不符的连接。返回实际关闭的描述列表。"""
    closed = []
    for s in stale_connections(M):
        cid = s.get("id")
        if not cid:
            continue
        try:
            st, _ = M.call("DELETE", f"/connections/{cid}")
        except Exception as e:  # noqa: BLE001
            closed.append(f"{s['host']}:error:{e}")
            continue
        if 200 <= st < 300 or st == 204:
            chain = " / ".join(s["chains"])
            closed.append(f"{s['host']}:{s['port']}({chain})")
            _log(f"掐掉走错出口的连接 {s['host']}:{s['port']} "
                 f"[{chain}] 应为 {s['expect']}")
        else:
            closed.append(f"{s['host']}:http{st}")
    return closed


def panic(M, reason=""):
    """把内核切到阻断态。返回状态字符串。"""
    global LAST_RELOAD_TS
    if not _api_alive(M):
        # 控制器都连不上，说明内核本身没在跑 —— TUN 也就没接管流量，
        # 天然不可能串号，此时不需要（也无法）注入阻断规则。
        return "panic_skipped_api_down"
    payload = build_panic_payload()
    if not payload:
        return "panic_no_payload"
    st, raw = M.call("PUT", "/configs", {"payload": payload})
    if not (200 <= st < 300 or st == 204):
        return f"panic_failed:{st}:{str(raw)[:80]}"
    LAST_RELOAD_TS = time.time()
    return "panic_active"


def _track(M, status):
    """按 ensure() 的结果维护失败计数，达标即进入 panic。"""
    s = read_panic()
    now = time.time()
    if status in ("present", "reloaded"):
        if s.get("active") or s.get("streak"):
            _log(f"Fail-Closed 解除（对账恢复正常: {status}）")
        write_panic({"active": False, "streak": 0, "reason": "",
                     "recovered_at": time.strftime("%Y-%m-%d %H:%M:%S")})
        return

    streak = int(s.get("streak") or 0) + 1
    if streak < PANIC_THRESHOLD:
        write_panic({"active": bool(s.get("active")), "streak": streak,
                     "reason": status,
                     "at": time.strftime("%Y-%m-%d %H:%M:%S")})
        return

    last = float(s.get("epoch") or 0)
    if s.get("active") and now - last < PANIC_COOLDOWN:
        return  # 冷却中，避免每轮巡检都重载一次内核
    res = panic(M, reason=status)
    active = res == "panic_active"
    write_panic({"active": active, "streak": streak, "reason": status,
                 "result": res, "epoch": now,
                 "at": time.strftime("%Y-%m-%d %H:%M:%S")})
    if active:
        _log(f"Fail-Closed 生效：隔离无法保证（{status}），"
             f"Gemini/Codex 流量已阻断（连续失败 {streak} 轮）")
    else:
        _log(f"Fail-Closed 未能生效: {res}（原因 {status}）")

# 固定出口探测端点：每个出口组一个本地 socks 口。
# 用途一：验证时能直接拿到「这一组从哪个 IP 出去」的铁证（不依赖活动连接快照）。
# 用途二：将来要两个账号同时跑时，可让不同进程绑定不同端口。
LISTEN_PORT = {"1": 7911, "2": 7912, "3": 7913, "4": 7914, "5": 7915}
CODEX_PORT = 7916


def _listeners_yaml(nl="\n"):
    lines = ["listeners:"]
    for pid, port in LISTEN_PORT.items():
        lines += [f"- name: gemini-{pid}-out", "  type: socks",
                  f"  port: {port}", "  listen: 127.0.0.1",
                  f"  proxy: GEMINI-{pid}"]
    lines += ["- name: codex-out", "  type: socks",
              f"  port: {CODEX_PORT}", "  listen: 127.0.0.1",
              "  proxy: CODEX-FIXED"]
    return nl.join(lines) + nl


def _strip_listeners(text):
    """去掉配置里已有的 listeners 段（可位于任意位置），保证幂等。"""
    out, skipping = [], False
    for ln in text.splitlines(True):
        body = ln.rstrip("\r\n")
        if not skipping and re.fullmatch(r"listeners:\s*", body):
            skipping = True
            continue
        if skipping:
            s = body.strip()
            if not s or s.startswith("- ") or body[:1] in (" ", "\t"):
                continue
            skipping = False
        out.append(ln)
    return "".join(out)


def _strip_key(text, key):
    """删掉 Verge 原样倒进来的 prepend-* 裸键块（内核不认，会当未知字段）。

    Verge 导出的列表项是零缩进的（`- name: ...` 顶格），所以不能拿「下一行顶格」
    当块结束标志，必须逐行判断：列表项 / 缩进行 / 空行都算块内。
    """
    out, skipping = [], False
    for ln in text.splitlines(True):
        body = ln.rstrip("\r\n")
        if not skipping and re.fullmatch(rf"{re.escape(key)}:\s*", body):
            skipping = True
            continue
        if skipping:
            s = body.strip()
            if not s or s.startswith("- ") or body[:1] in (" ", "\t"):
                continue
            skipping = False  # 碰到下一个顶层键，块结束
        out.append(ln)
    return "".join(out)


def _merge_file():
    """定位当前订阅实际启用的 merge 文件。"""
    try:
        txt = open(PROFILES_YAML, encoding="utf-8").read()
    except OSError:
        return None
    m = re.search(r"(?m)^current:\s*(\S+)\s*$", txt)
    if not m:
        return None
    cur = m.group(1)
    m2 = re.search(rf"(?ms)^- uid: {re.escape(cur)}\n(.*?)(?=^- uid:|\Z)", txt)
    if not m2:
        return None
    m3 = re.search(r"(?m)^\s+merge:\s*(\S+)\s*$", m2.group(1))
    if not m3:
        return None
    p = os.path.join(PROFILES_DIR, m3.group(1) + ".yaml")
    return p if os.path.isfile(p) else None


def _block(merge_text, key):
    m = re.search(rf"(?ms)^{re.escape(key)}:\n(.*?)(?=^\S|\Z)", merge_text)
    return m.group(1).rstrip("\n") + "\n" if m else ""


def _list_indent(text, key):
    """探测某个顶层 key 下列表项的实际缩进（Verge 生成的是 0，订阅原文是 2）。"""
    m = re.search(rf"(?m)^{re.escape(key)}:[ \t]*\r?\n(-+ |[ \t]+- )", text)
    if not m:
        return 2
    token = m.group(1)
    return token.index("-")


def _reindent(block, target):
    """把 2 空格缩进的 YAML 片段改成目标缩进。"""
    out = []
    for line in block.splitlines():
        if not line.strip():
            out.append(line)
            continue
        cur = len(line) - len(line.lstrip(" "))
        new = max(0, cur - 2 + target)
        out.append(" " * new + line.lstrip(" "))
    return "\n".join(out) + "\n"


def _option_file(kind):
    """定位当前订阅挂的增强文件：kind = groups / rules / merge。"""
    try:
        txt = open(PROFILES_YAML, encoding="utf-8").read()
    except OSError:
        return None
    m = re.search(r"(?m)^current:\s*(\S+)\s*$", txt)
    if not m:
        return None
    cur = m.group(1)
    m2 = re.search(rf"(?ms)^- uid: {re.escape(cur)}\n(.*?)(?=^- uid:|\Z)", txt)
    if not m2:
        return None
    m3 = re.search(rf"(?m)^\s+{kind}:\s*(\S+)\s*$", m2.group(1))
    if not m3:
        return None
    p = os.path.join(PROFILES_DIR, m3.group(1) + ".yaml")
    return p if os.path.isfile(p) else None


def _prepend_items(path, keep=None):
    """取增强文件 prepend 段里的列表项（原样保留 2 空格缩进）。"""
    try:
        lines = open(path, encoding="utf-8").read().splitlines()
    except OSError:
        return ""
    out, inside = [], False
    for ln in lines:
        if re.fullmatch(r"prepend:\s*", ln):
            inside = True
            continue
        if inside:
            if re.match(r"^[A-Za-z]", ln):  # append:/delete: 等顶层键
                break
            if ln.strip().startswith("- "):
                if keep is None or keep(ln):
                    out.append(ln)
            elif ln.startswith("  ") and out and not ln.strip().startswith("#"):
                out.append(ln)
    return "\n".join(out) + "\n" if out else ""


def _split_group_blocks(items):
    """把一个包含多个组的 YAML 片段拆成「每组的行列表」。"""
    blocks, cur = [], []
    for ln in items.splitlines():
        if ln.strip().startswith("- name:"):
            if cur:
                blocks.append(cur)
            cur = [ln]
        elif cur:
            cur.append(ln)
    if cur:
        blocks.append(cur)
    return [b for b in blocks if b]


def _filter_groups(items, existing):
    """去掉 base 里已经存在的组（Verge 原生生成过就不要重复注入）。"""
    kept = []
    for blk in _split_group_blocks(items):
        name = re.search(r"- name:\s*(.+?)\s*$", blk[0])
        if name and name.group(1).strip("\"'") in existing:
            continue
        kept.extend(blk)
    return "\n".join(kept) + "\n" if kept else ""


def _filter_rules(items, existing_text):
    """只保留 base 规则表里还没有的条目。"""
    kept = [ln for ln in items.splitlines() if ln.strip() and ln.strip() not in existing_text]
    return "\n".join(kept) + "\n" if kept else ""


def build_payload():
    """返回注入了 GEMINI 组与规则的完整配置文本；失败返回 None。

    幂等：Verge 通过原生「组 / 规则」增强文件生成配置后，这些条目本来就
    已经在 base 里了，此时只补缺口，不会重复注入（重复会导致内核
    duplicate group name 报错并整体拒绝加载）。
    """
    try:
        base = open(RUNTIME_CFG, encoding="utf-8", newline="").read()
    except OSError:
        return None
    if MARK in base:
        return base

    gf, rf = _option_file("groups"), _option_file("rules")
    if not gf or not rf:
        return None

    have_groups = set(re.findall(
        r"(?m)^\s*- name:\s*[\"']?(GEMINI-[1-5]|GEMINI-ACTIVE|CODEX-FIXED)[\"']?\s*$", base))
    # 注意：列表项是零缩进的，块结束只能靠「下一个顶层键」判断，
    # 不能写成 ^\S（那会在第一个 "- " 处就截断，导致误判为「全都不存在」）
    gm = re.search(r"(?ms)^rules:[ \t]*\r?\n(.*?)(?=^[A-Za-z][\w-]*:|\Z)", base)
    rules_section = gm.group(1) if gm else ""

    groups = _filter_groups(_prepend_items(gf), have_groups)
    rules = _filter_rules(
        _prepend_items(rf, keep=lambda s: "GEMINI-ACTIVE" in s or "CODEX-FIXED" in s
                       or s.strip().endswith(",REJECT")),
        rules_section,
    )
    if not groups and not rules:
        if "listeners:" in base:
            return base  # 组、规则、探测端点都齐全，无需重载
        groups = rules = ""  # 仍需补充探测端点，继续往下走

    nl = "\r\n" if "\r\n" in base else "\n"
    if groups:
        groups = _reindent(groups, _list_indent(base, "proxy-groups")).replace("\n", nl)
    if rules:
        rules = _reindent(rules, _list_indent(base, "rules")).replace("\n", nl)

    # 清掉 Verge 原样倒出来的 prepend-* 裸键，它们只会让内核多报未知字段
    out = base
    for key in ("prepend-proxy-groups", "prepend-rules"):
        out = _strip_key(out, key)

    g = re.search(r"(?m)^proxy-groups:[ \t]*\r?\n", out)
    r = re.search(r"(?m)^rules:[ \t]*\r?\n", out)
    if not g or not r:
        return None
    if groups:
        out = out[: g.end()] + f"{MARK}{nl}" + groups + out[g.end():]
    r = re.search(r"(?m)^rules:[ \t]*\r?\n", out)
    if rules:
        out = out[: r.end()] + f"{MARK}-rules{nl}" + rules + out[r.end():]

    # 固定出口探测端点（每个出口组一个本地 socks 口）
    out = _strip_listeners(out).rstrip("\r\n") + nl + _listeners_yaml(nl)
    return out


def groups_present(M):
    try:
        st, raw = M.call("GET", "/proxies/GEMINI-ACTIVE")
        if not (200 <= st < 300):
            return False
        d = json.loads(raw)
        return bool(d.get("now"))
    except Exception:  # noqa: BLE001
        return False


def _expected_rule_count():
    rf = _option_file("rules")
    if not rf:
        return 0
    items = _prepend_items(rf, keep=lambda s: "GEMINI-ACTIVE" in s or "CODEX-FIXED" in s)
    return sum(1 for ln in items.splitlines() if ln.strip().startswith("- "))


def rules_present(M):
    """我们的专用规则是否已经全部生效（缺规则会导致部分流量从别人的出口出去）。"""
    want = _expected_rule_count()
    if want <= 0:
        return True
    try:
        rules = json.loads(M.call("GET", "/rules")[1])["rules"]
    except Exception:  # noqa: BLE001
        return False
    got = sum(1 for r in rules if r.get("proxy") in ("GEMINI-ACTIVE", "CODEX-FIXED"))
    return got >= want


def _guard_items():
    """增强文件里的 Fail-Closed 守卫规则（目标为 REJECT 的那些）。"""
    rf = _option_file("rules")
    if not rf:
        return ""
    return _prepend_items(rf, keep=lambda s: s.strip().endswith(",REJECT"))


def _expected_guard_count():
    items = _guard_items()
    return sum(1 for ln in items.splitlines() if ln.strip().startswith("- "))


def guards_present(M):
    """Fail-Closed 守卫是否已在内核里生效。

    守卫平时被前面的 GEMINI 规则完全遮蔽，对流量零影响；缺了它，一旦
    Gemini 规则丢失就会静默落到订阅的 🧲 海外AI。
    """
    want = _expected_guard_count()
    if want <= 0:
        return True
    try:
        rules = json.loads(M.call("GET", "/rules")[1])["rules"]
    except Exception:  # noqa: BLE001
        return False
    want_payloads = set()
    for ln in _guard_items().splitlines():
        s = ln.strip()
        if not s.startswith("- "):
            continue
        parts = s[2:].split(",")
        if len(parts) >= 2:
            want_payloads.add(parts[1].strip())   # 内核只回报载荷，不含规则类型
    got = sum(1 for r in rules
              if r.get("proxy") == "REJECT" and r.get("payload") in want_payloads)
    return got >= want


def listeners_present():
    """固定出口探测端点是否在监听（用于判断是否需要重新注入）。"""
    import socket
    for port in list(LISTEN_PORT.values()) + [CODEX_PORT]:
        s = socket.socket()
        s.settimeout(0.3)
        try:
            s.connect(("127.0.0.1", port))
        except OSError:
            return False
        finally:
            s.close()
    return True


def _ensure_once(M, force=False):
    """确保内核里有 GEMINI 组与全套规则；缺失则热重载。

    返回 (状态字符串, 是否发生了重载)。
    """
    global LAST_RELOAD_TS
    if not force and (groups_present(M) and rules_present(M)
                      and guards_present(M) and listeners_present()):
        return "present", False
    payload = build_payload()
    if not payload:
        return "no_payload", False
    st, raw = M.call("PUT", "/configs", {"payload": payload})
    if not (200 <= st < 300 or st == 204):
        return f"reload_failed:{st}:{raw[:80]}", False
    LAST_RELOAD_TS = time.time()
    # 重载是异步的，给它几秒再确认组真的出现了
    for _ in range(10):
        if groups_present(M):
            return "reloaded", True
        time.sleep(0.5)
    return "reloaded_but_groups_missing", True


def ensure(M, force=False):
    """对账入口：正常时立即返回，异常时累计失败并在达标后进入 Fail-Closed。

    节点处理分两种情况：
      - 刚重载过 -> 按 nodes.json 摆回去（重载会把组选择重置成内核默认值）
      - 没重载   -> 差异视为用户手动改动，采纳并写回 nodes.json
    """
    try:
        status, did_reload = _ensure_once(M, force)
    except Exception as e:  # noqa: BLE001
        status, did_reload = f"error:{e}", False
    try:
        if did_reload:
            enforce_nodes(M)
        else:
            adopt_nodes(M)
    except Exception:  # noqa: BLE001
        pass
    try:
        _track(M, status)
    except Exception:  # noqa: BLE001
        pass
    return status
