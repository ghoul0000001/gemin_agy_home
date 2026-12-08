#!/usr/bin/env python3
"""Gemini 多账号隔离守护进程。

唯一职责：盯着 cockpit 的当前账号，一旦变化就自动把本机环境切到位。
用户日常只操作 cockpit 一个入口，其余全部由本进程完成：

    1. 目录联接  ~/.gemini/config、~/.gemini/antigravity-cli 指向 profiles/<id>/
    2. 凭据对齐  profile 里的 agy OAuth 令牌与当前账号身份不一致时清掉/搬对
    3. 出口切换  mihomo 的 GEMINI-ACTIVE 组切到 GEMINI-<id>
    4. 状态留痕  current.json / current.env / 日志

设计要点：
- 只轮询 ~/.cockpit_tools/current_account.json，不依赖 cockpit 内部协议
- 每步幂等，重复触发无副作用
- 联接用 os.rmdir 删除（只删联接本身，不碰目标目录内容）
- IDE 数据目录 ~/.gemini/antigravity 永不触碰
"""
import base64
import json
import os
import shutil
import subprocess
import sys
import time
import traceback

ROOT = os.path.join(os.environ["USERPROFILE"], ".gemini-profiles")
GEMINI_HOME = os.path.join(os.environ["USERPROFILE"], ".gemini")
COCKPIT_STATE = os.path.join(
    os.environ["USERPROFILE"], ".cockpit_tools", "current_account.json"
)
LOG_DIR = os.path.join(ROOT, "logs")
LOG_FILE = os.path.join(LOG_DIR, "daemon.log")
POLL_SECONDS = 1.0

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
try:
    import mihomo_api as M
    import runtime_cfg as R
except Exception:  # noqa: BLE001
    M = None
    R = None

try:
    import junction as J
except Exception:  # noqa: BLE001
    J = None


def log(msg):
    os.makedirs(LOG_DIR, exist_ok=True)
    line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}"
    try:
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


def read_json(path, default=None):
    try:
        with open(path, encoding="utf-8-sig") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def load_profiles():
    reg = read_json(os.path.join(ROOT, "profiles.json"), {}) or {}
    return reg, {p["email"].lower(): p for p in reg.get("profiles", []) if p.get("email")}


def cockpit_email():
    st = read_json(COCKPIT_STATE, {}) or {}
    return (st.get("email") or "").strip(), st.get("updated_at")


def token_email(path):
    """从 agy 的 OAuth 令牌里解出它属于哪个账号。"""
    d = read_json(path)
    if not d:
        return None
    tok = d.get("id_token") or ""
    try:
        body = tok.split(".")[1]
        body += "=" * (-len(body) % 4)
        claims = json.loads(base64.urlsafe_b64decode(body))
        return (claims.get("email") or "").lower() or None
    except Exception:  # noqa: BLE001
        return None


def is_junction(path):
    try:
        return os.path.isjunction(path)  # Python 3.12+
    except AttributeError:
        try:
            return bool(os.readlink(path))
        except OSError:
            return False


def link_target(path):
    try:
        return os.path.realpath(path)
    except OSError:
        return ""


def relink(link_path, target_path, label):
    """把 link_path 变成指向 target_path 的目录联接（幂等）。"""
    if J is None:
        raise RuntimeError("junction 模块不可用")
    os.makedirs(os.path.dirname(link_path), exist_ok=True)
    try:
        return J.ensure_junction(link_path, target_path)
    except Exception as e:  # noqa: BLE001
        raise RuntimeError(f"创建联接失败 {label}: {e}")


def ensure_profile(pid):
    """目标 profile 缺失骨架时从 _skeleton 补齐。"""
    base = os.path.join(ROOT, pid)
    skel = os.path.join(ROOT, "_skeleton")
    created = []
    for sub in ("gemini-config", "agy-home"):
        dst = os.path.join(base, sub)
        src = os.path.join(skel, sub)
        if not os.path.isdir(dst) and os.path.isdir(src):
            os.makedirs(base, exist_ok=True)
            shutil.copytree(src, dst)
            created.append(sub)
    return created


def align_token(pid, email):
    """让目标 profile 的 agy 令牌与当前 cockpit 账号一致。

    cockpit 切号时可能把新令牌写进「旧」profile（因为联接还没换），
    所以先在所有 profile 里找属于当前账号的最新令牌搬过来；
    找不到且目标里那份是别人的，就删掉，避免用错身份。
    """
    email = email.lower()
    target = os.path.join(ROOT, pid, "agy-home", "antigravity-oauth-token")
    best, best_mtime = None, -1
    for name in os.listdir(ROOT):
        p = os.path.join(ROOT, name, "agy-home", "antigravity-oauth-token")
        if not os.path.isfile(p):
            continue
        mt = os.path.getmtime(p)
        if token_email(p) == email and mt > best_mtime:
            best, best_mtime = p, mt
    if best and os.path.realpath(best) != os.path.realpath(target):
        os.makedirs(os.path.dirname(target), exist_ok=True)
        shutil.copy2(best, target)
        return f"copied_from:{os.path.basename(os.path.dirname(os.path.dirname(best)))}"
    if os.path.isfile(target):
        owner = token_email(target)
        if owner and owner != email:
            os.remove(target)
            return "removed_mismatch"
        return "ok"
    return "absent"


def clean_foreign_tokens():
    """清掉各 profile 里不属于自己的令牌副本，避免切号后留他人凭据。"""
    reg, _ = load_profiles()
    removed = []
    for p in reg.get("profiles", []):
        pid, email = p.get("id"), (p.get("email") or "").lower()
        if not pid or not email:
            continue
        f = os.path.join(ROOT, pid, "agy-home", "antigravity-oauth-token")
        if not os.path.isfile(f):
            continue
        owner = token_email(f)
        if owner and owner != email:
            try:
                os.remove(f)
                removed.append(f"{pid}:{owner}")
            except OSError:
                pass
    return ",".join(removed) if removed else "clean"


def switch_proxy(pid):
    if M is None:
        return "mihomo_api_missing"
    group = f"GEMINI-{pid}"
    try:
        # 内核重启或 Verge 重生成配置后，组 / 规则 / 探测端点都可能消失。
        # ensure 内部逐项对账，只补缺失的部分，完整时立即返回 present。
        if R is not None:
            repaired = R.ensure(M)
            if repaired not in ("present", "reloaded"):
                log(f"出口组件对账: {repaired}")
            elif repaired == "reloaded":
                log("出口组件缺失，已热重建")
            st_p = R.read_panic()
            if st_p.get("active"):
                log(f"Fail-Closed 生效中: 原因={st_p.get('reason')} "
                    f"时间={st_p.get('at')}（Gemini/Codex 流量已阻断）")
        st, raw = M.call("PUT", "/proxies/GEMINI-ACTIVE", {"name": group})
        if 200 <= st < 300:
            return f"ok:{group}"
        return f"http_{st}:{raw.decode('utf-8', 'replace')[:80]}"
    except Exception as e:  # noqa: BLE001
        return f"error:{e}"


def apply_account(pid, acct, source):
    ensure_profile(pid)
    cfg_link = os.path.join(GEMINI_HOME, "config")
    agy_link = os.path.join(GEMINI_HOME, "antigravity-cli")
    r1 = relink(cfg_link, os.path.join(ROOT, pid, "gemini-config"), "config")
    r2 = relink(agy_link, os.path.join(ROOT, pid, "agy-home"), "antigravity-cli")
    tok = align_token(pid, acct.get("email", ""))
    cleaned = clean_foreign_tokens()
    proxy = switch_proxy(pid)

    state = {
        "id": pid,
        "alias": acct.get("alias"),
        "email": acct.get("email"),
        "switched_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "source": source,
        "links": {"config": r1, "antigravity-cli": r2},
        "token": tok,
        "token_cleanup": cleaned,
        "proxy_group": proxy,
    }
    with open(os.path.join(ROOT, "current.json"), "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)
    with open(os.path.join(ROOT, "current.env"), "w", encoding="utf-8") as f:
        f.write("# generated by gemini profile daemon\n")
    with open(os.path.join(ROOT, "current-env.json"), "w", encoding="utf-8") as f:
        json.dump({"profile_id": pid, "email": acct.get("email"), "env": {}}, f,
                  ensure_ascii=False, indent=2)

    log(f"切到 profile {pid} ({acct.get('alias')}/{acct.get('email')}) "
        f"source={source} links={r1}/{r2} token={tok} cleanup={cleaned} proxy={proxy}")
    return state


def quick_ok(pid):
    """轻量校验：两个联接是否已指向目标 profile。"""
    for sub, link in (("gemini-config", os.path.join(GEMINI_HOME, "config")),
                      ("agy-home", os.path.join(GEMINI_HOME, "antigravity-cli"))):
        want = os.path.realpath(os.path.join(ROOT, pid, sub)).lower()
        if not os.path.exists(link) or not is_junction(link):
            return False
        if link_target(link).lower() != want:
            return False
    return True


def proxy_ok(pid):
    """校验 GEMINI-ACTIVE 是否已选中该账号的出口组。"""
    if M is None:
        return True
    try:
        st, raw = M.call("GET", "/proxies/GEMINI-ACTIVE")
        if not (200 <= st < 300):
            return False
        return (json.loads(raw).get("now") or "") == f"GEMINI-{pid}"
    except Exception:  # noqa: BLE001
        return False


def main():
    pid_file = os.path.join(LOG_DIR, "daemon.pid")
    os.makedirs(LOG_DIR, exist_ok=True)
    # 单实例保护
    if os.path.isfile(pid_file):
        try:
            old = int(open(pid_file, encoding="utf-8").read().strip())
            r = subprocess.run(["tasklist", "/FI", f"PID eq {old}", "/NH"],
                               capture_output=True, text=True)
            if str(old) in (r.stdout or ""):
                log(f"已有实例在运行 (PID {old})，本次退出")
                return
        except (OSError, ValueError):
            pass
    with open(pid_file, "w", encoding="utf-8") as f:
        f.write(str(os.getpid()))

    log(f"daemon 启动 PID={os.getpid()}")
    last_email = None
    applied = None
    last_verify = 0.0
    last_deep = 0.0
    last_stale = 0.0
    while True:
        try:
            email, _ = cockpit_email()
            if email:
                reg, by_email = load_profiles()
                acct = by_email.get(email.lower())
                if not acct:
                    if email != last_email:
                        log(f"当前 cockpit 账号 {email} 未在 profiles.json 注册，跳过")
                        last_email = email
                else:
                    pid = acct["id"]
                    changed = email != last_email
                    need_verify = (time.time() - last_verify) > 15
                    if changed or applied != pid:
                        apply_account(pid, acct, "cockpit" if changed else "reconcile")
                        applied = pid
                        last_verify = time.time()
                    elif need_verify:
                        last_verify = time.time()
                        healthy = quick_ok(pid) and proxy_ok(pid)
                        if healthy and R is not None:
                            # 探测端点轻量、每轮都查；规则表较重，一分钟查一次
                            if not R.listeners_present():
                                healthy = False
                            elif time.time() - last_deep > 60:
                                last_deep = time.time()
                                if not (R.rules_present(M) and R.guards_present(M)):
                                    healthy = False
                            # 节点处理：刚重载过才按记录复位；否则差异视为
                            # 用户在 Clash 里手动改的，采纳并写回 nodes.json
                            if time.time() - R.LAST_RELOAD_TS < 20:
                                fixed = R.enforce_nodes(M)
                                if fixed:
                                    log("重载后节点已按记录复位: " + ", ".join(fixed))
                            else:
                                adopted = R.adopt_nodes(M)
                                if adopted:
                                    log("已采纳手动节点变更: " + ", ".join(
                                        f"{g}: {o} -> {n}" for g, o, n in adopted))
                            # 已存在的连接不会随组选择改道，切换节点期间建立的
                            # 连接会一直走旧出口，必须主动掐掉让其重连
                            if time.time() - last_stale > 60:
                                last_stale = time.time()
                                stale = R.close_stale(M)
                                if stale:
                                    log("已掐掉走旧出口的连接: " + ", ".join(stale))
                        if not healthy:
                            apply_account(pid, acct, "reconcile")
                    if changed:
                        log(f"检测到 cockpit 账号变化 -> {email}")
                    last_email = email
        except Exception:  # noqa: BLE001
            log("异常:\n" + traceback.format_exc())
        time.sleep(POLL_SECONDS)


if __name__ == "__main__":
    main()
