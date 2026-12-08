#!/usr/bin/env python3
"""访问 Clash Verge 的 mihomo API。

优先用 TCP (external-controller)，不可用时回退到 Windows 命名管道
(external-controller-pipe)，这样无需重启内核即可读写代理组状态。

用法:
    python mihomo_api.py GET /version
    python mihomo_api.py GET /proxies/GEMINI-ACTIVE
    python mihomo_api.py PUT /proxies/GEMINI-ACTIVE '{"name":"GEMINI-2"}'
"""
import ctypes
import ctypes.wintypes as wt
import json
import os
import re
import socket
import sys

GENERIC_READ = 0x80000000
GENERIC_WRITE = 0x40000000
OPEN_EXISTING = 3
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

VERGE_DIR = os.path.join(
    os.environ.get("APPDATA", ""), "io.github.clash-verge-rev.clash-verge-rev"
)
RUNTIME_CFG = os.path.join(VERGE_DIR, "clash-verge.yaml")

_k32 = ctypes.WinDLL("kernel32", use_last_error=True)
_k32.CreateFileW.restype = wt.HANDLE
_k32.CreateFileW.argtypes = [
    wt.LPCWSTR, wt.DWORD, wt.DWORD, wt.LPVOID, wt.DWORD, wt.DWORD, wt.HANDLE,
]
_k32.WriteFile.argtypes = [
    wt.HANDLE, wt.LPCVOID, wt.DWORD, ctypes.POINTER(wt.DWORD), wt.LPVOID,
]
_k32.ReadFile.argtypes = [
    wt.HANDLE, wt.LPVOID, wt.DWORD, ctypes.POINTER(wt.DWORD), wt.LPVOID,
]
_k32.CloseHandle.argtypes = [wt.HANDLE]


def read_runtime_cfg():
    """从 Verge 运行时配置里取控制器地址 / 管道 / 密钥。"""
    ctl, pipe, secret = "", "", ""
    try:
        with open(RUNTIME_CFG, encoding="utf-8", errors="replace") as f:
            for line in f:
                s = line.strip()
                if s.startswith("external-controller:"):
                    ctl = s.split(":", 1)[1].strip().strip("'\"")
                elif s.startswith("external-controller-pipe:"):
                    pipe = s.split(":", 1)[1].strip().strip("'\"")
                elif s.startswith("secret:"):
                    secret = s.split(":", 1)[1].strip().strip("'\"")
    except OSError:
        pass
    return ctl, pipe, secret


def discover_pipes():
    """枚举系统里现存的 mihomo 控制管道。

    管道名带构建哈希（verge-mihomo-production-<hash>），随 Verge 版本变化，
    运行时配置里记录的可能是旧的 -sidecar-release- 名，因此必须动态发现。
    """
    found = []
    try:
        for name in os.listdir("\\\\.\\pipe\\"):
            low = name.lower()
            if "mihomo" in low or "clash" in low:
                found.append("\\\\.\\pipe\\" + name)
    except OSError:
        pass
    found.sort(key=lambda p: (0 if "mihomo-production" in p else 1, len(p)))
    return found


def _http_once(method, path, body, base=None, pipe=None, secret=""):
    payload = json.dumps(body).encode("utf-8") if body is not None else b""
    host = base or "localhost"
    req = (
        f"{method} {path} HTTP/1.1\r\n"
        f"Host: {host}\r\n"
        "Accept: application/json\r\n"
        f"Content-Length: {len(payload)}\r\n"
    )
    if secret:
        req += f"Authorization: Bearer {secret}\r\n"
    if body is not None:
        req += "Content-Type: application/json\r\n"
    req += "Connection: close\r\n\r\n"
    raw = req.encode("utf-8") + payload

    if pipe:
        h = _k32.CreateFileW(
            pipe, GENERIC_READ | GENERIC_WRITE, 0, None, OPEN_EXISTING, 0, None
        )
        if h == INVALID_HANDLE_VALUE or h == 0xFFFFFFFF:
            raise OSError("无法打开管道 " + pipe)
        try:
            total = 0
            while total < len(raw):
                written = wt.DWORD(0)
                chunk = raw[total:]
                buf = ctypes.create_string_buffer(chunk, len(chunk))
                if not _k32.WriteFile(h, buf, len(chunk), ctypes.byref(written), None):
                    raise OSError("写管道失败")
                if written.value == 0:
                    raise OSError("管道写入停滞")
                total += written.value
            chunks = []
            while True:
                rd = ctypes.create_string_buffer(65536)
                got = wt.DWORD(0)
                ok = _k32.ReadFile(h, rd, 65536, ctypes.byref(got), None)
                if not ok or got.value == 0:
                    break
                chunks.append(rd.raw[: got.value])
                if len(b"".join(chunks)) > 8 * 1024 * 1024:
                    break
            data = b"".join(chunks)
        finally:
            _k32.CloseHandle(h)
    else:
        hostport = base or "127.0.0.1:9090"
        addr = hostport.split(":") if hostport.count(":") == 1 else (hostport, 9090)
        s = socket.create_connection((addr[0] or "127.0.0.1", int(addr[1])), timeout=10)
        try:
            s.sendall(raw)
            chunks = []
            while True:
                d = s.recv(65536)
                if not d:
                    break
                chunks.append(d)
            data = b"".join(chunks)
        finally:
            s.close()

    head, _, rest = data.partition(b"\r\n\r\n")
    status = int(head.split(b" ")[1]) if b" " in head.split(b"\r\n")[0] else 0
    if b"transfer-encoding: chunked" in head.lower():
        out, buf = [], rest
        while True:
            ln, _, buf = buf.partition(b"\r\n")
            try:
                n = int(ln.strip() or b"0", 16)
            except ValueError:
                break
            if n == 0:
                break
            out.append(buf[:n])
            buf = buf[n + 2:]
        rest = b"".join(out)
    return status, rest


def call(method, path, body=None):
    ctl, pipe, secret = read_runtime_cfg()
    errors = []
    if ctl:
        try:
            return _http_once(method, path, body, base=ctl, secret=secret)
        except Exception as e:  # noqa: BLE001
            errors.append(f"tcp: {e}")
    candidates = []
    if pipe:
        candidates.append(pipe)
    for p in discover_pipes():
        if p not in candidates:
            candidates.append(p)
    last = None
    mihomo_answered = False
    for p in candidates:
        try:
            st, raw = _http_once(method, path, body, pipe=p, secret=secret)
        except Exception as e:  # noqa: BLE001
            errors.append(f"{p.split(chr(92))[-1]}: {e}")
            continue
        # 内核自己的响应就是最终答案（404 表示组/路径不存在，不能被别的服务覆盖）
        if "mihomo" in p.lower():
            if not mihomo_answered:
                mihomo_answered = True
                last = (st, raw)
                if 200 <= st < 300 or st == 204:
                    return st, raw
            continue
        if 200 <= st < 300 or st == 204:
            return st, raw
        last = (st, raw) if last is None else last
        errors.append(f"{p.split(chr(92))[-1]}: HTTP {st}")
    if last:
        return last
    raise RuntimeError("mihomo API 不可用: " + ("; ".join(errors) or "无控制器地址"))


def main():
    if len(sys.argv) < 3:
        print(__doc__)
        return 2
    method, path = sys.argv[1].upper(), sys.argv[2]
    body = json.loads(sys.argv[3]) if len(sys.argv) > 3 else None
    try:
        status, raw = call(method, path, body)
    except Exception as e:  # noqa: BLE001
        print(json.dumps({"ok": False, "error": str(e)}, ensure_ascii=False))
        return 1
    text = raw.decode("utf-8", "replace")
    try:
        parsed = json.loads(text) if text.strip() else None
    except ValueError:
        parsed = text
    print(json.dumps({"ok": 200 <= status < 300, "status": status, "data": parsed},
                     ensure_ascii=False)[:4000])
    return 0 if 200 <= status < 300 else 1


if __name__ == "__main__":
    sys.exit(main())
