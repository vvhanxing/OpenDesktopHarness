"""随包分发的 Python 运行环境（``./python3.12.10``）定位与环境注入。

设计目标：
- 打包后 ``python3.12.10`` 目录与 ``Harness.exe`` 同级分发，程序**默认**使用
  它来执行 ``python`` / ``pip`` 以及 Python 沙箱脚本，而不是用户本机的 Python；
- 源码运行时同样优先使用项目根目录下的 ``./python3.12.10``；
- 兼容 PyInstaller 单文件（``sys._MEIPASS``）、目录模式（``_internal``）以及
  直接运行 exe 三种情形。

本模块只依赖标准库，可被 UI / 执行器 / 沙箱共同调用。
"""
from __future__ import annotations

import os
import sys
from typing import Any, List

# 与项目根目录下的文件夹名保持一致
BUNDLED_DIR_NAME = "python3.12.10"

# 源码运行时的项目根目录（harness/ 的上一级）
SOURCE_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# 环境变量：暴露给子进程，便于脚本自查「我是不是在用内置环境」
ENV_PYTHON = "HARNESS_BUNDLED_PYTHON"
ENV_PYTHON_HOME = "HARNESS_PYTHON_HOME"


def app_base_dirs() -> List[str]:
    """返回可能存放 ``python3.12.10`` 的应用根目录（按优先级排序）。"""
    exe_dir = os.path.dirname(os.path.abspath(sys.executable or ""))
    candidates = [
        exe_dir,
        os.path.join(exe_dir, "_internal") if exe_dir else "",
        getattr(sys, "_MEIPASS", ""),
        SOURCE_ROOT,
        os.getcwd(),
    ]
    bases: List[str] = []
    for path in candidates:
        if path and path not in bases and os.path.isdir(path):
            bases.append(path)
    return bases


def _python_names() -> tuple:
    if os.name == "nt":
        return ("python.exe", "python3.exe")
    return ("python3", "python")


def _has_python(root: str) -> bool:
    if not root or not os.path.isdir(root):
        return False
    return any(os.path.isfile(os.path.join(root, name)) for name in _python_names())


def bundled_python_dir() -> str:
    """定位随包分发的 Python 根目录；找不到返回空字符串。

    先查各应用目录下的 ``python3.12.10`` 子目录（优先），再退化为应用目录本身
    就是一个 Python 环境的情况。
    """
    bases = app_base_dirs()
    for base in bases:
        root = os.path.join(base, BUNDLED_DIR_NAME)
        if _has_python(root):
            return os.path.abspath(root)
    for base in bases:
        if _has_python(base):
            return os.path.abspath(base)
    return ""


def bundled_python_exe() -> str:
    """返回随包分发的 ``python.exe`` 绝对路径；不存在返回空字符串。"""
    root = bundled_python_dir()
    if not root:
        return ""
    for name in _python_names():
        path = os.path.join(root, name)
        if os.path.isfile(path):
            return path
    return ""


def python_path_entries(root: str | None = None) -> List[str]:
    """返回内置 Python 需要加入 PATH 的目录（已过滤不存在的目录）。"""
    root = root or bundled_python_dir()
    if not root:
        return []
    entries = [
        root,
        os.path.join(root, "Scripts"),
        os.path.join(root, "DLLs"),
        os.path.join(root, "Library", "bin"),
        os.path.join(root, "libs"),
    ]
    seen: List[str] = []
    for entry in entries:
        if entry and os.path.isdir(entry) and entry not in seen:
            seen.append(entry)
    return seen


def _env_get(env: Any, name: str) -> str:
    """兼容 dict / QProcessEnvironment 的取值（Windows 下键名大小写不敏感）。"""
    getter = getattr(env, "value", None)
    if callable(getter):
        return str(getter(name) or "")
    if hasattr(env, "items"):
        upper = name.upper()
        for key, value in env.items():
            if str(key).upper() == upper:
                return str(value or "")
    return ""


def _env_set(env: Any, name: str, value: str) -> None:
    """兼容 dict / QProcessEnvironment 的写入，并清理大小写不同的同名键。"""
    inserter = getattr(env, "insert", None)
    if callable(inserter):
        inserter(name, value)
        return
    upper = name.upper()
    for key in [k for k in env if str(k).upper() == upper and k != name]:
        del env[key]
    env[name] = value


def prepend_python_paths(env: Any, root: str | None = None) -> str:
    """把内置 Python 目录前置到 ``env['PATH']``，返回所用的根目录。

    这样 shell 里直接写 ``python`` / ``pip`` 也会命中内置环境；同时写入
    ``HARNESS_BUNDLED_PYTHON`` / ``HARNESS_PYTHON_HOME`` 便于排查。
    """
    root = root or bundled_python_dir()
    if not root:
        return ""
    entries = python_path_entries(root)
    if not entries:
        return ""
    current = _env_get(env, "PATH")
    current_parts = [p for p in current.split(os.pathsep) if p] if current else []
    merged: List[str] = []
    for entry in entries + current_parts:
        if entry not in merged:
            merged.append(entry)
    _env_set(env, "PATH", os.pathsep.join(merged))
    _env_set(env, ENV_PYTHON_HOME, root)
    for name in _python_names():
        exe = os.path.join(root, name)
        if os.path.isfile(exe):
            _env_set(env, ENV_PYTHON, exe)
            break
    return root