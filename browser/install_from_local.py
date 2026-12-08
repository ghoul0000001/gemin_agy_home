#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
从本地已下载的 zip 安装 Camoufox（跳过浏览器包的网络下载）。

用法：
  1. 自行下载浏览器包（camoufox fetch 会给出地址），放到本脚本同目录的
     downloads/ 下，或任意位置
  2. 运行：
       python install_from_local.py [zip 路径]
     不给路径时默认找 downloads/camoufox-*.zip

实现方式：把 camoufox 的 pkgman.webdl 换成「读本地文件」，
sha256 校验、解压、version.json 写入、config.json 激活
全部仍走 camoufox 官方流程，不做任何绕过。

注意：geoip 数据库与 fpgen 模型是小文件，仍走原生联网下载。
"""
import shutil
import sys
from io import BytesIO
from pathlib import Path

BASE = Path(__file__).resolve().parent
DL_DIR = BASE / "downloads"

# 已实测通过的版本及其官方包大小。命中则强制校验大小，防止下到一半的包。
KNOWN_SIZES = {
    "camoufox-158.0.1-beta.41-win.x86_64.zip": 1320075455,
}

LOCAL_ZIP = None


def _default_zip():
    if not DL_DIR.is_dir():
        return None
    cands = sorted(DL_DIR.glob("camoufox-*.zip"))
    return cands[0] if cands else None


def local_webdl(url, desc=None, buffer=None, bar=True, progress_callback=None):
    """与 pkgman.webdl 签名兼容：直接交付本地 zip 内容。"""
    name = url.split("?")[0].rstrip("/").split("/")[-1]
    if LOCAL_ZIP is None or name != LOCAL_ZIP.name:
        raise RuntimeError(
            f"camoufox 请求了意料之外的文件：{name}\n"
            f"本脚本只准备了 {LOCAL_ZIP.name if LOCAL_ZIP else '(未指定)'}"
        )
    if not LOCAL_ZIP.exists():
        raise RuntimeError(
            f"找不到本地包：{LOCAL_ZIP}\n"
            "请先把 zip 下载到该路径（文件名保持不变）。"
        )

    size = LOCAL_ZIP.stat().st_size
    print(f"  使用本地包 {LOCAL_ZIP}（{size / 1048576:.0f} MB）", flush=True)

    expect = KNOWN_SIZES.get(LOCAL_ZIP.name)
    if expect is None:
        print("  [注意] 未知版本，跳过大小校验。"
              "请自行确认 zip 下载完整（可解压测试）。", flush=True)
    elif size != expect:
        raise RuntimeError(
            f"本地包大小 {size} 字节，与官方 {expect} 不符，"
            "可能没下完或已损坏。"
        )
    else:
        print("  大小与官方一致", flush=True)

    if buffer is None:
        buffer = BytesIO()
    with open(LOCAL_ZIP, "rb") as f:
        shutil.copyfileobj(f, buffer)
    buffer.seek(0)
    return buffer


def main():
    global LOCAL_ZIP
    args = [a for a in sys.argv[1:] if a.strip()]
    if args:
        LOCAL_ZIP = Path(args[0]).expanduser().resolve()
    else:
        LOCAL_ZIP = _default_zip()

    if LOCAL_ZIP is None or not LOCAL_ZIP.exists():
        print(f"✗ 找不到本地包：{LOCAL_ZIP or DL_DIR / 'camoufox-*.zip'}", flush=True)
        print("  用法：install_from_local.py [zip 路径]", flush=True)
        return 2
    if not LOCAL_ZIP.name.startswith("camoufox-") or LOCAL_ZIP.suffix != ".zip":
        print(f"✗ 文件名应形如 camoufox-<版本>-<平台>.zip，当前为 {LOCAL_ZIP.name}",
              flush=True)
        return 2

    import camoufox.pkgman as pkgman

    # 只替换浏览器包的下载通道（pkgman.webdl）。
    # geoip 数据库与 fpgen 模型是小文件，仍走原生联网下载。
    pkgman.webdl = local_webdl
    print("webdl 已替换为本地文件读取（仅浏览器包）", flush=True)

    from camoufox.__main__ import fetch
    # fetch 被 click 装饰成了命令行对象，直接调用会把 sys.argv 当版本号解析；
    # .callback 才是原始函数。
    fn = getattr(fetch, "callback", fetch)
    fn(None)

    print("\n=== 安装结果 ===", flush=True)
    from camoufox.multiversion import list_installed, BROWSERS_DIR
    print("BROWSERS_DIR:", BROWSERS_DIR, flush=True)
    try:
        for v in list_installed():
            print("  已安装:", v, flush=True)
    except Exception as e:  # noqa: BLE001
        print("  列举失败:", e, flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
