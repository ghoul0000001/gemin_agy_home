#!/usr/bin/env python3
"""不依赖外部命令的 NTFS 目录联接（junction）创建/查询。

不用 mklink：它在某些 shell/沙箱环境下会把绝对路径误解析成开关。
这里直接调 FSCTL_SET_REPARSE_POINT。
"""
import ctypes
import os
import struct
from ctypes import wintypes

INVALID_HANDLE_VALUE = wintypes.HANDLE(-1).value
GENERIC_WRITE = 0x40000000
FILE_SHARE_ALL = 0x1 | 0x2 | 0x4
OPEN_EXISTING = 3
FILE_FLAG_BACKUP_SEMANTICS = 0x02000000
FILE_FLAG_OPEN_REPARSE_POINT = 0x00200000
FSCTL_SET_REPARSE_POINT = 0x000900A4
IO_REPARSE_TAG_MOUNT_POINT = 0xA0000003

_k32 = ctypes.WinDLL("kernel32", use_last_error=True)

_k32.CreateFileW.argtypes = [
    wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
    wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
]
_k32.CreateFileW.restype = wintypes.HANDLE
_k32.DeviceIoControl.argtypes = [
    wintypes.HANDLE, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD,
    wintypes.LPVOID, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID,
]
_k32.DeviceIoControl.restype = wintypes.BOOL
_k32.CloseHandle.argtypes = [wintypes.HANDLE]
_k32.CloseHandle.restype = wintypes.BOOL


def _build_mount_point_buf(substitute: str, print_name: str) -> ctypes.Array:
    """REPARSE_DATA_BUFFER（MountPoint 变体，无 Flags 字段）。"""
    sub = substitute.encode("utf-16-le")
    prn = print_name.encode("utf-16-le")
    path_buf = sub + b"\x00\x00" + prn + b"\x00\x00"
    data_len = 8 + len(path_buf)  # 4 个 ushort + PathBuffer
    head = struct.pack("<IHH", IO_REPARSE_TAG_MOUNT_POINT, data_len, 0)
    mp = struct.pack("<HHHH", 0, len(sub), len(sub) + 2, len(prn))
    raw = head + mp + path_buf
    return ctypes.create_string_buffer(raw, len(raw))


def is_junction(path: str) -> bool:
    try:
        st = os.lstat(path)
    except OSError:
        return False
    return bool(getattr(st, "st_file_attributes", 0) & 0x400)  # FILE_ATTRIBUTE_REPARSE_POINT


def read_target(path: str) -> str:
    try:
        return os.path.realpath(path)
    except OSError:
        return ""


def remove_junction(path: str) -> None:
    """只删联接本身，不动目标内容。"""
    if not os.path.lexists(path):
        return
    if not is_junction(path):
        raise RuntimeError(f"{path} 不是联接，拒绝删除")
    os.rmdir(path)


def make_junction(link: str, target: str) -> None:
    """在 link 处创建指向 target 的目录联接。link 必须不存在。"""
    if os.path.lexists(link):
        raise RuntimeError(f"{link} 已存在")
    target = os.path.abspath(target)
    if not os.path.isdir(target):
        raise RuntimeError(f"目标目录不存在: {target}")
    os.makedirs(link)
    handle = _k32.CreateFileW(
        link, GENERIC_WRITE, FILE_SHARE_ALL, None, OPEN_EXISTING,
        FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OPEN_REPARSE_POINT, None,
    )
    if handle == INVALID_HANDLE_VALUE:
        err = ctypes.get_last_error()
        try:
            os.rmdir(link)
        except OSError:
            pass
        raise RuntimeError(f"打开目录句柄失败 err={err}")
    try:
        buf = _build_mount_point_buf("\\??\\" + target, target)
        returned = wintypes.DWORD(0)
        ok = _k32.DeviceIoControl(
            handle, FSCTL_SET_REPARSE_POINT, ctypes.cast(buf, wintypes.LPVOID),
            len(buf.raw), None, 0, ctypes.byref(returned), None,
        )
        if not ok:
            err = ctypes.get_last_error()
            raise RuntimeError(f"设置重解析点失败 err={err}")
    except Exception:
        try:
            os.rmdir(link)
        except OSError:
            pass
        raise
    finally:
        _k32.CloseHandle(handle)


def ensure_junction(link: str, target: str, retries: int = 12, delay: float = 0.5) -> str:
    """幂等：已指向目标返回 unchanged，否则重建后返回 linked。"""
    import time
    target_real = os.path.realpath(target)
    if os.path.lexists(link) and is_junction(link):
        if read_target(link).lower() == target_real.lower():
            return "unchanged"
        for i in range(retries):
            try:
                remove_junction(link)
                break
            except OSError as e:
                if i == retries - 1:
                    raise RuntimeError(f"删除旧联接失败（可能被占用）{link}: {e}")
                time.sleep(delay)
    elif os.path.lexists(link):
        raise RuntimeError(f"{link} 是真实目录而非联接，拒绝自动处理")
    make_junction(link, target)
    return "linked"
