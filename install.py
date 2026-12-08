#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""新机器一键引导：把本仓库部署成可运行的 Gemini 多账号隔离环境。

用法（在仓库根目录）：

    python install.py                 # 交互式引导
    python install.py --dry-run       # 只演练，不写任何东西
    python install.py --check         # 只做环境预检
    python install.py --with-browser  # 额外安装 Camoufox 浏览器隔离

设计原则
--------
1. 幂等：重复执行不会破坏已有环境，已就绪的步骤会跳过。
2. 先备份：改 Verge 的 profiles.yaml 前一定先留 .bak。
3. 可演练：--dry-run 全程只打印将要做什么。
4. 失败即停：任何一步失败都不继续，避免半成品状态。

重要前提
--------
安装 Clash 增强文件需要改 Verge 自己的 profiles.yaml。Verge 运行时把这个文件
放在内存里，退出时可能整体回写、把我们加的条目冲掉。所以**必须先完全退出
Clash Verge**（含托盘图标）再运行本脚本，装完再重新打开。
"""
import argparse
import json
import os
import re
import secrets
import shutil
import string
import subprocess
import sys
import time

REPO = os.path.dirname(os.path.abspath(__file__))
HOME = os.environ.get("USERPROFILE") or os.path.expanduser("~")
ROOT = os.path.join(HOME, ".gemini-profiles")
BIN = os.path.join(ROOT, "bin")
LOGS = os.path.join(ROOT, "logs")
GEMINI_HOME = os.path.join(HOME, ".gemini")
COCKPIT = os.path.join(HOME, ".cockpit_tools", "current_account.json")

VERGE_DIR = os.path.join(
    os.environ.get("APPDATA", ""), "io.github.clash-verge-rev.clash-verge-rev"
)
PROFILES_DIR = os.path.join(VERGE_DIR, "profiles")
PROFILES_YAML = os.path.join(VERGE_DIR, "profiles.yaml")

# 两个增强文件里都有的注释，用它判断「是不是已经挂了我们这套」
MARKER = "Gemini 多账号隔离系统维护"

DRY = False
FAILED = []


# --------------------------------------------------------------------------
# 输出
# --------------------------------------------------------------------------
def say(msg):
    print(msg, flush=True)


def step(title):
    say("")
    say("=" * 68)
    say(f"  {title}")
    say("=" * 68)


def ok(msg):
    say(f"  [OK]   {msg}")


def skip(msg):
    say(f"  [跳过] {msg}")


def warn(msg):
    say(f"  [注意] {msg}")


def fail(msg):
    say(f"  [失败] {msg}")
    FAILED.append(msg)


def do(action_desc, fn, *a, **kw):
    """dry-run 时只打印不执行。"""
    if DRY:
        say(f"  [演练] {action_desc}")
        return None
    return fn(*a, **kw)


def backup(path):
    """改文件前留一份带时间戳的备份。"""
    if not os.path.isfile(path):
        return None
    dst = f"{path}.bak-{time.strftime('%Y%m%d-%H%M%S')}"
    if DRY:
        say(f"  [演练] 备份 {os.path.basename(path)} -> {os.path.basename(dst)}")
        return dst
    shutil.copy2(path, dst)
    return dst


def new_uid():
    """生成与 Verge 同风格的 12 位 uid。"""
    alphabet = string.ascii_letters + string.digits
    return "".join(secrets.choice(alphabet) for _ in range(12))


# --------------------------------------------------------------------------
# 0. 环境预检
# --------------------------------------------------------------------------
def preflight():
    step("0. 环境预检")
    good = True

    if os.name != "nt":
        fail("本工程只能在 Windows 上运行")
        return False
    ok("操作系统 Windows")

    if sys.version_info < (3, 8):
        fail(f"Python 版本过低：{sys.version.split()[0]}，需要 3.8+")
        good = False
    else:
        ok(f"Python {sys.version.split()[0]}")

    if not os.path.isdir(VERGE_DIR):
        fail(f"找不到 Clash Verge 数据目录：{VERGE_DIR}\n"
             "         请先安装 Clash Verge Rev 并至少启动一次")
        good = False
    else:
        ok("Clash Verge 已安装")

    if not os.path.isfile(PROFILES_YAML):
        fail(f"找不到 {PROFILES_YAML}\n"
             "         请先在 Verge 里添加并启用一个订阅")
        good = False
    else:
        ok("已存在订阅配置")

    # Verge 必须完全退出，否则它退出时会回写 profiles.yaml 冲掉我们的改动
    try:
        out = subprocess.run(["tasklist"], capture_output=True, text=True,
                             errors="replace").stdout.lower()
    except Exception:  # noqa: BLE001
        out = ""
    running = [n for n in ("clash-verge.exe", "clash verge.exe", "verge-mihomo.exe")
               if n in out]
    if running:
        fail("Clash Verge 仍在运行（" + "、".join(running) + "）。\n"
             "         请完全退出 Verge（含右下角托盘图标）后重新运行本脚本，\n"
             "         否则我们写入的增强文件条目会被 Verge 退出时覆盖掉。")
        good = False
    else:
        ok("Clash Verge 已退出")

    if not os.path.isfile(COCKPIT):
        warn(f"未找到 cockpit 账号文件：{COCKPIT}\n"
             "         守护进程靠它感知切号。请先安装并登录 cockpit_tools。")
    else:
        ok("cockpit_tools 已就绪")

    if not os.path.isdir(os.path.join(REPO, "bin")):
        fail("仓库不完整：缺少 bin/ 目录。请在仓库根目录运行本脚本")
        good = False
    else:
        ok("仓库结构完整")

    return good


# --------------------------------------------------------------------------
# 1. 部署脚本
# --------------------------------------------------------------------------
def deploy_scripts():
    step("1. 部署脚本到 %USERPROFILE%\\.gemini-profiles\\bin")

    def _mk():
        for d in (ROOT, BIN, LOGS):
            os.makedirs(d, exist_ok=True)

    do("创建目录结构", _mk)
    if DRY:
        say(f"  [演练] 复制 bin/ -> {BIN}")
        return True

    copied = 0
    for fn in sorted(os.listdir(os.path.join(REPO, "bin"))):
        if not fn.endswith((".py", ".ps1", ".vbs", ".sh")):
            continue
        src = os.path.join(REPO, "bin", fn)
        dst = os.path.join(BIN, fn)
        shutil.copy2(src, dst)
        copied += 1
    ok(f"已部署 {copied} 个脚本")
    return True


# --------------------------------------------------------------------------
# 2. 账号注册表
# --------------------------------------------------------------------------
def setup_profiles(args):
    step("2. 账号注册表 profiles.json")

    dst = os.path.join(ROOT, "profiles.json")
    if os.path.isfile(dst) and not args.force:
        skip(f"已存在 {dst}（加 --force 可覆盖）")
        return True

    if args.accounts_json:
        src = args.accounts_json
        if not os.path.isfile(src):
            fail(f"找不到 --accounts-json 指定的文件：{src}")
            return False
        try:
            data = json.load(open(src, encoding="utf-8"))
        except Exception as e:  # noqa: BLE001
            fail(f"读取 {src} 失败：{e}")
            return False
        profiles = data.get("profiles") if isinstance(data, dict) else data
        if not profiles:
            fail(f"{src} 里没有 profiles 列表")
            return False
    elif DRY:
        # 演练模式不能等交互输入，否则非交互场景会卡死
        say("  [演练] 交互式询问账号数量与邮箱/cockpit_account_id，"
            "或用 --accounts-json 免交互")
        return True
    else:
        say("  请依次填写每个账号的信息（直接回车用默认值）。")
        say("  cockpit_account_id 可在 ~/.cockpit_tools/current_account.json 里看到。")
        profiles = []
        n = ask_int("  账号数量（1-5）", 1, 5, default=1)
        for i in range(1, n + 1):
            alias = input(f"    账号 {i} 别名 [account{i}]: ").strip() or f"account{i}"
            email = input(f"    账号 {i} 邮箱: ").strip()
            cid = input(f"    账号 {i} cockpit_account_id: ").strip()
            profiles.append({
                "id": str(i),
                "alias": alias,
                "email": email,
                "cockpit_account_id": cid,
                "note": "",
                "proxy_group": f"GEMINI-{i}",
            })

    reg = {
        "version": 1,
        "description": "Gemini 账号环境隔离注册表。切换命令请调用 bin/use-gemini.ps1，"
                       "不要直接改 current。所有账号的 API Key 均不在此维护。",
        "root": ROOT,
        "current": profiles[0]["id"],
        "profiles": profiles,
    }

    def _write():
        with open(dst, "w", encoding="utf-8") as f:
            json.dump(reg, f, ensure_ascii=False, indent=2)

    do(f"写入 {dst}", _write)
    if not DRY:
        ok(f"已登记 {len(profiles)} 个账号")
    return True


def ask_int(prompt, lo, hi, default=1):
    while True:
        raw = input(f"{prompt} [{default}]: ").strip()
        if not raw:
            return default
        if raw.isdigit() and lo <= int(raw) <= hi:
            return int(raw)
        say(f"    请输入 {lo}-{hi} 之间的整数")


# --------------------------------------------------------------------------
# 3. Clash 增强文件
# --------------------------------------------------------------------------
def _current_uid(text):
    m = re.search(r"(?m)^current:\s*(\S+)\s*$", text)
    return m.group(1) if m else None


def _profile_block(text, uid):
    m = re.search(rf"(?ms)^- uid: {re.escape(uid)}\n(.*?)(?=^- uid:|\Z)", text)
    return m.group(1) if m else None


def _attached_uid(block, kind):
    m = re.search(rf"(?m)^\s+{kind}:\s*(\S+)\s*$", block)
    return m.group(1) if m else None


def _is_ours(uid):
    if not uid:
        return False
    p = os.path.join(PROFILES_DIR, uid + ".yaml")
    try:
        return MARKER in open(p, encoding="utf-8").read()
    except OSError:
        return False


def setup_clash(args):
    step("3. 安装 Clash 增强文件（代理组 + 规则 + Fail-Closed 守卫）")

    text = open(PROFILES_YAML, encoding="utf-8").read()
    cur = _current_uid(text)
    if not cur:
        fail("profiles.yaml 里读不到 current，Verge 配置可能已损坏")
        return False
    ok(f"当前订阅 uid = {cur}")

    block = _profile_block(text, cur)
    if block is None:
        fail(f"profiles.yaml 里找不到 uid={cur} 的条目")
        return False

    plan = {}
    for kind, src_name in (("groups", "groups.example.yaml"),
                           ("rules", "rules.example.yaml")):
        uid = _attached_uid(block, kind)
        if _is_ours(uid):
            skip(f"{kind} 已挂载本工程文件（uid={uid}）")
            continue
        src = os.path.join(REPO, "clash", src_name)
        if not os.path.isfile(src):
            fail(f"仓库缺少 clash/{src_name}")
            return False
        plan[kind] = (new_uid(), src)

    if not plan:
        ok("无需改动 profiles.yaml")
        return True

    bak = backup(PROFILES_YAML)
    if bak and not DRY:
        ok(f"已备份 profiles.yaml -> {os.path.basename(bak)}")

    ts = int(time.time())
    appended = ""
    for kind, (uid, src) in plan.items():
        dst = os.path.join(PROFILES_DIR, uid + ".yaml")
        do(f"写入增强文件 {kind} -> {os.path.basename(dst)}",
           shutil.copy2, src, dst)
        appended += (f"- uid: {uid}\n"
                     f"  type: {kind}\n"
                     f"  name: null\n"
                     f"  file: {uid}.yaml\n"
                     f"  updated: {ts}\n")

    def _rewrite():
        new = text
        for kind, (uid, _src) in plan.items():
            b = _profile_block(new, cur)
            if b is None:
                raise RuntimeError("重写时丢失了当前订阅块")
            if re.search(rf"(?m)^\s+{kind}:\s*\S+\s*$", b):
                nb = re.sub(rf"(?m)^(\s+){kind}:\s*\S+\s*$",
                            rf"\g<1>{kind}: {uid}", b)
            else:
                # 当前订阅没有这个 option 键，补在 option: 块末尾
                nb = b.rstrip("\n") + f"\n    {kind}: {uid}\n"
            new = new.replace(b, nb, 1)
        if not new.endswith("\n"):
            new += "\n"
        return new + appended

    try:
        new_text = do("改写 profiles.yaml，挂载增强文件", _rewrite)
    except Exception as e:  # noqa: BLE001
        fail(f"改写 profiles.yaml 失败：{e}")
        return False

    if DRY:
        return True

    with open(PROFILES_YAML, "w", encoding="utf-8") as f:
        f.write(new_text)

    # 回读校验：确认两个 option 都指向我们的文件
    chk = open(PROFILES_YAML, encoding="utf-8").read()
    chk_block = _profile_block(chk, cur) or ""
    for kind, (uid, _src) in plan.items():
        got = _attached_uid(chk_block, kind)
        if got != uid or not _is_ours(got):
            fail(f"回读校验失败：{kind} 期望 {uid}，实际 {got}。"
                 f"请用 {os.path.basename(bak) if bak else '备份'} 恢复")
            return False
        ok(f"{kind} 已挂载并校验通过（uid={uid}）")

    return True


# --------------------------------------------------------------------------
# 4. 注入内核并生成 nodes.json
# --------------------------------------------------------------------------
def inject_runtime():
    step("4. 热注入内核配置")

    if DRY:
        say("  [演练] 调用 runtime_cfg.ensure() 并生成 nodes.json")
        return True

    sys.path.insert(0, BIN)
    try:
        import mihomo_api as M
        import runtime_cfg as R
    except Exception as e:  # noqa: BLE001
        fail(f"导入运行时模块失败：{e}")
        return False

    try:
        status = R.ensure(M, force=True)
    except Exception as e:  # noqa: BLE001
        fail(f"注入失败：{e}")
        return False
    ok(f"ensure() -> {status}")

    # 等内核把组建出来
    for _ in range(20):
        if R.groups_present(M):
            break
        time.sleep(0.5)
    if not R.groups_present(M):
        fail("注入后仍查不到 GEMINI-ACTIVE 组。请确认 Verge 已重新启动并启用订阅")
        return False
    ok("GEMINI-ACTIVE 组已存在")

    for name, fn in (("规则", R.rules_present), ("守卫", R.guards_present),
                     ("探测端口", R.listeners_present)):
        try:
            good = fn(M) if fn is not R.listeners_present else fn()
        except Exception as e:  # noqa: BLE001
            fail(f"{name}检查出错：{e}")
            return False
        (ok if good else fail)(f"{name} {'已生效' if good else '未生效'}")
        if not good:
            return False

    # 用内核里的真实选择生成 nodes.json，避免把模板占位符写进去
    nodes_file = os.path.join(ROOT, "nodes.json")
    if os.path.isfile(nodes_file):
        skip("nodes.json 已存在，保留你的节点选择")
    else:
        cur_nodes = R.current_nodes(M)
        if not cur_nodes:
            warn("读不到任何组的当前节点，nodes.json 稍后由守护进程自动生成")
        else:
            with open(nodes_file, "w", encoding="utf-8") as f:
                json.dump({
                    "_说明": "各出口组的节点记录。改节点直接在 Clash Verge 里选即可，"
                             "守护进程会自动采纳并保存到这里。",
                    "nodes": cur_nodes,
                }, f, ensure_ascii=False, indent=2)
            ok(f"已生成 nodes.json（{len(cur_nodes)} 组）")

    return True


# --------------------------------------------------------------------------
# 5. 自启与桌面启动器
# --------------------------------------------------------------------------
def setup_autostart():
    step("5. 开机自启与桌面启动器")

    startup = os.path.join(
        os.environ.get("APPDATA", ""),
        "Microsoft", "Windows", "Start Menu", "Programs", "Startup",
    )
    desktop = os.path.join(HOME, "Desktop")

    if DRY:
        say(f"  [演练] 在 {startup} 生成自启 VBS")
        say(f"  [演练] 在 {desktop} 生成启动器 VBS")
        return True

    sys.path.insert(0, BIN)
    try:
        from pyenv import find_pythonw
    except Exception as e:  # noqa: BLE001
        fail(f"导入 pyenv 失败：{e}")
        return False

    py_daemon = find_pythonw()
    py_panel = find_pythonw(need_tkinter=True)
    if not py_daemon:
        fail("找不到 pythonw.exe，无法生成自启脚本")
        return False
    if not py_panel:
        warn("找不到带 tkinter 的 pythonw.exe，监控面板自启将不可用。"
             "可用环境变量 GEMINI_PYTHONW 指定")

    # VBS 必须纯 ASCII：VBScript 按系统 ANSI 代码页读文件，
    # UTF-8 中文注释会让脚本直接语法错误（历史踩坑）
    daemon_vbs = (
        "' Gemini profile daemon autostart\r\n"
        "' ASCII only - VBScript reads files with the system ANSI code page\r\n"
        "Set sh = CreateObject(\"WScript.Shell\")\r\n"
        f'sh.Run """{py_daemon}"" ""{os.path.join(BIN, "gemini_daemon.py")}""", 0, False\r\n'
    )
    if py_panel:
        monitor_vbs = (
            "' Gemini monitor panel autostart\r\n"
            "' ASCII only - VBScript reads files with the system ANSI code page\r\n"
            "Set sh = CreateObject(\"WScript.Shell\")\r\n"
            f'sh.Run """{py_panel}"" ""{os.path.join(BIN, "gemini_monitor.py")}""", 0, False\r\n'
        )

    def _write(path, content):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="ascii", newline="") as f:
            f.write(content)

    try:
        _write(os.path.join(startup, "gemini-profile-daemon.vbs"), daemon_vbs)
        ok("已生成开机自启：守护进程")
        if py_panel:
            _write(os.path.join(startup, "gemini-monitor.vbs"), monitor_vbs)
            ok("已生成开机自启：监控面板")
    except Exception as e:  # noqa: BLE001
        fail(f"写自启脚本失败：{e}")
        return False

    # 桌面一键启动器（守护进程 + 面板）
    if os.path.isdir(desktop):
        launcher = (
            "' Gemini isolation - one-click launcher (daemon + monitor panel)\r\n"
            "' ASCII only - VBScript reads files with the system ANSI code page\r\n"
            "Set sh = CreateObject(\"WScript.Shell\")\r\n"
            f'sh.CurrentDirectory = "{BIN}"\r\n'
            f'sh.Run """{py_daemon}"" ""{os.path.join(BIN, "gemini_daemon.py")}""", 0, False\r\n'
        )
        if py_panel:
            launcher += (
                f'sh.Run """{py_panel}"" ""{os.path.join(BIN, "gemini_monitor.py")}""", 0, False\r\n'
            )
        try:
            _write(os.path.join(desktop, "start-gemini-monitor.vbs"), launcher)
            ok("已生成桌面启动器：start-gemini-monitor.vbs")
        except Exception as e:  # noqa: BLE001
            warn(f"写桌面启动器失败：{e}")

    return True


# --------------------------------------------------------------------------
# 6. 浏览器隔离（可选）
# --------------------------------------------------------------------------
def setup_browser():
    step("6. 浏览器隔离（Camoufox，可选）")

    browser_dir = os.path.join(ROOT, "_browser")
    venv = os.path.join(browser_dir, "venv")

    if DRY:
        say(f"  [演练] 创建 venv、安装 camoufox + playwright")
        say(f"  [演练] 复制 browser/install_from_local.py -> {browser_dir}")
        say("  [演练] 生成桌面隔离浏览器启动器")
        return True

    os.makedirs(browser_dir, exist_ok=True)

    # 离线安装脚本：浏览器包约 1.3GB，下载容易断流，留一个从本地 zip 安装的口子
    src_local = os.path.join(REPO, "browser", "install_from_local.py")
    if os.path.isfile(src_local):
        shutil.copy2(src_local, os.path.join(browser_dir, "install_from_local.py"))
        ok("已部署 install_from_local.py（支持从本地 zip 安装浏览器包）")

    if os.path.isdir(venv):
        skip(f"已存在 {venv}")
    else:
        try:
            subprocess.run([sys.executable, "-m", "venv", venv], check=True)
            ok("已创建 venv")
            pip = os.path.join(venv, "Scripts", "pip.exe")
            subprocess.run([pip, "install", "--upgrade", "pip"], check=True,
                           capture_output=True)
            subprocess.run([pip, "install", "camoufox", "playwright"], check=True)
            ok("已安装 camoufox + playwright")
        except Exception as e:  # noqa: BLE001
            fail(f"浏览器环境安装失败：{e}")
            return False

    say("  接下来下载浏览器内核（约 1.3GB，容易断流）：")
    say(f"    {os.path.join(venv, 'Scripts', 'python.exe')} -m camoufox fetch")
    say("  若下载反复失败，自行下载 zip 后：")
    say(f"    {os.path.join(venv, 'Scripts', 'python.exe')} "
        f"{os.path.join(browser_dir, 'install_from_local.py')} <zip路径>")

    return _write_browser_launchers(venv)


def _write_browser_launchers(venv):
    """生成桌面隔离浏览器启动器。VBS 必须纯 ASCII。"""
    desktop = os.path.join(HOME, "Desktop")
    if not os.path.isdir(desktop):
        warn("找不到桌面目录，跳过浏览器启动器")
        return True

    pyw = os.path.join(venv, "Scripts", "pythonw.exe")
    script = os.path.join(BIN, "gemini-browser.py")

    cur = (
        "' Gemini isolated browser - current cockpit account\r\n"
        "' ASCII only - VBScript reads scripts using the system ANSI code page,\r\n"
        "' so non-ASCII bytes can break the script.\r\n"
        "Set sh = CreateObject(\"WScript.Shell\")\r\n"
        f'sh.Run """{pyw}"" ""{script}""", 0, False\r\n'
    )
    pick = (
        "' Gemini isolated browser - pick account\r\n"
        "' ASCII only - VBScript reads scripts using the system ANSI code page,\r\n"
        "' so non-ASCII bytes can break the script.\r\n"
        "Set sh = CreateObject(\"WScript.Shell\")\r\n"
        "n = InputBox(\"Account number (1-5):\", \"Gemini isolated browser\")\r\n"
        "If n = \"\" Then WScript.Quit\r\n"
        f'sh.Run """{pyw}"" ""{script}"" " & n, 0, False\r\n'
    )

    try:
        for name, content in (("gemini-browser-current.vbs", cur),
                              ("gemini-browser-pick.vbs", pick)):
            with open(os.path.join(desktop, name), "w",
                      encoding="ascii", newline="") as f:
                f.write(content)
        ok("已生成桌面启动器：gemini-browser-current.vbs / gemini-browser-pick.vbs")
    except Exception as e:  # noqa: BLE001
        warn(f"写浏览器启动器失败：{e}")

    return True


# --------------------------------------------------------------------------
# main
# --------------------------------------------------------------------------
def main():
    global DRY
    ap = argparse.ArgumentParser(description="Gemini 多账号隔离工程安装引导")
    ap.add_argument("--dry-run", action="store_true", help="只演练，不写任何文件")
    ap.add_argument("--check", action="store_true", help="只做环境预检")
    ap.add_argument("--force", action="store_true", help="覆盖已存在的 profiles.json")
    ap.add_argument("--accounts-json", help="从 JSON 文件读取账号列表，免交互")
    ap.add_argument("--with-browser", action="store_true", help="同时安装 Camoufox")
    ap.add_argument("--skip-clash", action="store_true", help="跳过 Clash 增强文件")
    ap.add_argument("--skip-autostart", action="store_true", help="跳过自启脚本")
    args = ap.parse_args()
    DRY = args.dry_run

    say("Gemini 多账号隔离工程 · 安装引导")
    if DRY:
        say("*** 演练模式：不会修改任何文件 ***")

    if not preflight():
        say("")
        say("预检未通过，已中止。")
        return 1
    if args.check:
        say("")
        say("预检通过。")
        return 0

    stages = [
        (deploy_scripts, ()),
        (setup_profiles, (args,)),
    ]
    if not args.skip_clash:
        stages.append((setup_clash, (args,)))
        stages.append((inject_runtime, ()))
    if not args.skip_autostart:
        stages.append((setup_autostart, ()))
    if args.with_browser:
        stages.append((setup_browser, ()))

    for fn, a in stages:
        if not fn(*a):
            say("")
            say(f"阶段「{fn.__name__}」失败，已中止（未继续后续步骤）。")
            return 1

    step("完成")
    if DRY:
        say("  演练结束，未做任何修改。去掉 --dry-run 即可正式安装。")
        return 0

    say("  后续步骤：")
    say("    1. 重新打开 Clash Verge，确认订阅已启用")
    say("    2. 在 cockpit 里登录第一个账号，守护进程会自动建好联接")
    say("    3. 双击桌面 start-gemini-monitor.vbs 启动守护进程与监控面板")
    say("    4. 在 Verge 里为 GEMINI-1..5 各选一个节点（会自动保存到 nodes.json）")
    say("")
    say("  自检命令：")
    say(f'    "{sys.executable}" "{os.path.join(BIN, "verify.py")}" --ip')
    say("")
    if FAILED:
        say(f"  有 {len(FAILED)} 项失败：")
        for m in FAILED:
            say(f"    - {m}")
        return 1
    say("  全部成功。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
