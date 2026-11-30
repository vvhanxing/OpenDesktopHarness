"""Harness Python 沙箱运行时护栏（在沙箱子进程中执行，仅依赖标准库）。

本文件会被 ``sandbox.py`` 复制到每次运行的沙箱目录，再由 ``sandbox_runner.py``
在用户脚本执行之前导入。它的目标是「防止 Agent 生成的脚本误伤本机环境」：

- 写操作只允许落在沙箱运行目录内（用户工作目录只读）；
- 默认禁止启动子进程、禁止网络连接、禁止 ctypes 调用本机动态库；
- 通过环境变量按次开关，避免影响用户自己的 Python 环境。

注意：这是尽力而为的护栏，不是针对恶意代码的强安全边界。
"""
from __future__ import annotations

import builtins
import io
import os
import shutil
import socket
import subprocess
import sys

SANDBOX_DIR = os.path.realpath(
    os.path.abspath(os.environ.get("HARNESS_SANDBOX_DIR") or os.getcwd())
)
WORKDIR = os.environ.get("HARNESS_WORKDIR") or ""


class SandboxViolation(PermissionError):
    """沙箱护栏拦截了具有副作用的操作。"""


def _env_flag(name: str, default: str = "0") -> bool:
    return (os.environ.get(name) or default).strip().lower() in {"1", "true", "yes", "on"}


GUARD_WRITES = _env_flag("HARNESS_SANDBOX_GUARD_WRITES", "1")
ALLOW_NETWORK = _env_flag("HARNESS_SANDBOX_NETWORK")
ALLOW_SUBPROCESS = _env_flag("HARNESS_SANDBOX_SUBPROCESS")
ALLOW_CTYPES = _env_flag("HARNESS_SANDBOX_CTYPES")


def _is_within(path: object, root: str) -> bool:
    try:
        target = os.path.normcase(os.path.realpath(os.fspath(path)))
        base = os.path.normcase(os.path.realpath(root))
    except (OSError, ValueError, TypeError):
        return False
    return target == base or target.startswith(base + os.sep)


def _check_write(path: object, action: str = "写入") -> None:
    """写操作前校验：目标必须位于沙箱目录内。"""
    if not GUARD_WRITES or isinstance(path, int):
        return
    try:
        target = os.fspath(path)
    except TypeError:
        return
    if not os.path.isabs(target):
        target = os.path.join(os.getcwd(), target)
    if not _is_within(target, SANDBOX_DIR):
        raise SandboxViolation(
            f"[sandbox] 拒绝{action}沙箱目录之外的路径: {os.path.abspath(target)}\n"
            f"沙箱可写目录: {SANDBOX_DIR}\n"
            "如需处理用户工作目录中的文件，请只读取，或在脚本中把结果写入当前目录。"
        )


def _blocked(name: str, hint: str):
    def _raise(*_args, **_kwargs):
        raise SandboxViolation(f"[sandbox] 已禁止 {name}：{hint}")
    return _raise


def _install_write_guard() -> None:
    if not GUARD_WRITES:
        return

    original_open = builtins.open

    def guarded_open(file, mode="r", *args, **kwargs):
        if isinstance(mode, str) and any(ch in mode for ch in "wax+"):
            _check_write(file, "打开并写入")
        return original_open(file, mode, *args, **kwargs)

    builtins.open = guarded_open
    io.open = guarded_open

    original_os_open = os.open

    def guarded_os_open(path, flags, mode=0o777, *, dir_fd=None):
        write_flags = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND
        if flags & write_flags:
            _check_write(path, "写入")
        return original_os_open(path, flags, mode, dir_fd=dir_fd)

    os.open = guarded_os_open

    original_remove = os.remove

    def guarded_remove(path, *, dir_fd=None):
        _check_write(path, "删除")
        return original_remove(path, dir_fd=dir_fd)

    os.remove = guarded_remove
    os.unlink = guarded_remove

    original_rmdir = os.rmdir

    def guarded_rmdir(path, *, dir_fd=None):
        _check_write(path, "删除目录")
        return original_rmdir(path, dir_fd=dir_fd)

    os.rmdir = guarded_rmdir

    original_mkdir = os.mkdir

    def guarded_mkdir(path, mode=0o777, *, dir_fd=None):
        _check_write(path, "创建目录")
        return original_mkdir(path, mode, dir_fd=dir_fd)

    os.mkdir = guarded_mkdir

    original_rename = os.rename

    def guarded_rename(src, dst, **kwargs):
        _check_write(src, "移动/重命名")
        _check_write(dst, "移动/重命名")
        return original_rename(src, dst, **kwargs)

    os.rename = guarded_rename

    original_replace = os.replace

    def guarded_replace(src, dst, **kwargs):
        _check_write(src, "覆盖")
        _check_write(dst, "覆盖")
        return original_replace(src, dst, **kwargs)

    os.replace = guarded_replace

    original_truncate = os.truncate

    def guarded_truncate(path, length):
        _check_write(path, "截断")
        return original_truncate(path, length)

    os.truncate = guarded_truncate

    for name in ("chmod", "utime"):
        original = getattr(os, name, None)
        if original is None:
            continue

        def _make(func, label):
            def guarded(path, *args, **kwargs):
                _check_write(path, label)
                return func(path, *args, **kwargs)
            return guarded

        setattr(os, name, _make(original, "修改文件属性"))

    os.symlink = _blocked("os.symlink", "沙箱不允许创建符号链接，避免绕过目录限制")
    os.link = _blocked("os.link", "沙箱不允许创建硬链接，避免绕过目录限制")

    original_rmtree = shutil.rmtree

    def guarded_rmtree(path, *args, **kwargs):
        _check_write(path, "递归删除")
        return original_rmtree(path, *args, **kwargs)

    shutil.rmtree = guarded_rmtree

    for name in ("copy", "copy2", "copyfile", "copytree", "move"):
        original = getattr(shutil, name, None)
        if original is None:
            continue

        def _make_copy(func, label):
            def guarded(src, dst, *args, **kwargs):
                _check_write(dst, label)
                return func(src, dst, *args, **kwargs)
            return guarded

        setattr(shutil, name, _make_copy(original, "复制文件"))


def _install_process_guard() -> None:
    if ALLOW_SUBPROCESS:
        return
    subprocess.Popen = _blocked(
        "subprocess.Popen", "沙箱默认禁止启动子进程，可在「设置 → Python 沙箱」中开启")
    for name in ("system", "popen", "execv", "execve", "execvp", "execvpe",
                 "spawnv", "spawnve", "spawnvp", "startfile", "fork", "forkpty",
                 "posix_spawn", "posix_spawnp"):
        if hasattr(os, name):
            setattr(os, name, _blocked(f"os.{name}", "沙箱默认禁止启动子进程"))


def _install_ctypes_guard() -> None:
    if ALLOW_CTYPES:
        return
    try:
        import ctypes
    except Exception:                       # pragma: no cover - 极端环境
        return
    blocked = _blocked("ctypes 调用本机动态库",
                       "沙箱默认禁止 ctypes，可在「设置 → Python 沙箱」中开启")
    for name in ("CDLL", "WinDLL", "OleDLL", "PyDLL", "LibraryLoader"):
        if hasattr(ctypes, name):
            try:
                setattr(ctypes, name, blocked)
            except (AttributeError, TypeError):
                pass
    for loader_name in ("cdll", "windll", "oledll", "pydll", "pythonapi"):
        loader = getattr(ctypes, loader_name, None)
        if loader is None:
            continue
        try:
            loader.LoadLibrary = blocked
        except (AttributeError, TypeError):
            pass


def _install_network_guard() -> None:
    if ALLOW_NETWORK:
        return
    hint = "沙箱默认禁止网络连接，可在「设置 → Python 沙箱」中允许网络访问"

    def guarded_connect(self, address, *args, **kwargs):
        raise SandboxViolation(
            f"[sandbox] 已禁止网络连接: {address!r}（{hint}）")

    socket.socket.connect = guarded_connect
    socket.socket.connect_ex = guarded_connect
    socket.socket.sendto = _blocked("socket.sendto", hint)
    socket.create_connection = _blocked("socket.create_connection", hint)
    socket.getaddrinfo = _blocked("socket.getaddrinfo", hint)


def _install_file_size_limit() -> None:
    """POSIX 下限制单文件写入大小，避免脚本瞬间写满磁盘。"""
    try:
        import resource
    except Exception:                       # Windows / 极端环境
        return
    try:
        limit = int(os.environ.get("HARNESS_SANDBOX_MAX_FILE_BYTES") or 0)
        if limit > 0:
            resource.setrlimit(resource.RLIMIT_FSIZE, (limit, limit))
    except Exception:
        pass


def describe() -> str:
    return (
        "[sandbox] 可写目录: {} | 工作目录(只读): {} | 写限制: {} | 网络: {} | "
        "子进程: {} | ctypes: {}".format(
            SANDBOX_DIR,
            WORKDIR or "(未设置)",
            "开" if GUARD_WRITES else "关",
            "允许" if ALLOW_NETWORK else "禁止",
            "允许" if ALLOW_SUBPROCESS else "禁止",
            "允许" if ALLOW_CTYPES else "禁止",
        )
    )


def install() -> None:
    """安装全部护栏（幂等）。"""
    _install_write_guard()
    _install_process_guard()
    _install_ctypes_guard()
    _install_network_guard()
    _install_file_size_limit()


install()