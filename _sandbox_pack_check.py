"""校验 PyInstaller 产物：沙箱运行时文件 + 随包分发的 Python 环境。

用法：
    python _sandbox_pack_check.py                      # 自动检查 dist/Harness
    python _sandbox_pack_check.py path\\to\\Harness       # 检查目录模式产物
    python _sandbox_pack_check.py path\\to\\Harness.exe   # 检查单文件产物

检查项：
1. harness/sandbox_guard.py 与 harness/sandbox_runner.py 是否随包分发；
2. python3.12.16/python.exe 是否存在（内置 Python 环境，程序默认使用它）；
3. 若当前进程就是打包后的程序（存在 sys._MEIPASS 或 sys.frozen），
   额外确认运行时能读到上述资源。
"""
from __future__ import annotations

import os
import sys

REQUIRED = ("harness/sandbox_guard.py", "harness/sandbox_runner.py")
BUNDLED_DIR_NAME = "python3.12.16"
PYTHON_NAMES = ("python.exe", "python3.exe") if os.name == "nt" else ("python3", "python")


def _normalized(names) -> set:
    return {str(name).replace("\\", "/") for name in names}


def _find(app_dir: str, *relative: str) -> str:
    """在产物根目录与其 _internal 子目录中查找文件。"""
    for base in (app_dir, os.path.join(app_dir, "_internal")):
        candidate = os.path.join(base, *relative)
        if os.path.isfile(candidate):
            return candidate
    return ""


def _find_bundled_python(app_dir: str) -> str:
    for base in (app_dir, os.path.join(app_dir, "_internal")):
        for name in PYTHON_NAMES:
            candidate = os.path.join(base, BUNDLED_DIR_NAME, name)
            if os.path.isfile(candidate):
                return candidate
    return ""


def check_dir(app_dir: str) -> int:
    """目录模式：直接检查 exe 同级（或 _internal 下）的文件。"""
    code = 0
    print(f"--- 目录模式产物: {app_dir} ---")
    for name in REQUIRED:
        path = _find(app_dir, *name.split("/"))
        print(f"[{'OK  ' if path else 'MISS'}] {name}" + (f" -> {path}" if path else ""))
        if not path:
            code = 1
    python_exe = _find_bundled_python(app_dir)
    label = f"{BUNDLED_DIR_NAME}/python"
    print(f"[{'OK  ' if python_exe else 'MISS'}] {label}" + (f" -> {python_exe}" if python_exe else ""))
    if not python_exe:
        code = 1
    if code == 0:
        print(f"\nRESULT: PASS - {app_dir} 包含沙箱运行时文件与内置 Python 环境")
    else:
        print("\nRESULT: FAIL - 产物缺少沙箱运行时文件或内置 Python 环境")
        print("请使用 harness.spec 重新打包：python -m PyInstaller --noconfirm --clean harness.spec")
    return code


def check_archive(exe: str) -> int:
    """单文件模式：检查 exe 归档内是否包含沙箱运行时文件。"""
    from PyInstaller.archive.readers import CArchiveReader

    reader = CArchiveReader(exe)
    names = _normalized(reader.toc)
    missing = [name for name in REQUIRED if name not in names]
    print(f"--- 单文件产物: {exe} ---")
    for name in REQUIRED:
        mark = "MISS" if name in missing else "OK  "
        print(f"[{mark}] {name}")
    if missing:
        print(f"\n产物 {exe} 缺少沙箱运行时文件：{', '.join(missing)}")
        print("请使用 harness.spec 重新打包：python -m PyInstaller --noconfirm --clean harness.spec")
        return 1
    print(f"\nRESULT: PASS - {exe} 已包含 {len(REQUIRED)} 个沙箱运行时文件")
    return 0


def check_runtime() -> int:
    """打包后的程序自检：确认运行时可读到沙箱文件与内置解释器。"""
    if not (getattr(sys, "frozen", False) or getattr(sys, "_MEIPASS", "")):
        return 0
    app_dir = os.path.dirname(os.path.abspath(sys.executable or ""))
    meipass = getattr(sys, "_MEIPASS", "")
    code = 0
    print(f"sys.executable = {sys.executable}")
    if meipass:
        print(f"sys._MEIPASS = {meipass}")
    search_dirs = [d for d in (app_dir, meipass) if d]
    for name in REQUIRED:
        found = ""
        for base in search_dirs:
            candidate = os.path.join(base, *name.split("/"))
            if os.path.isfile(candidate):
                found = candidate
                break
        print(f"[{'OK  ' if found else 'MISS'}] {name}" + (f" -> {found}" if found else ""))
        if not found:
            code = 1
    python_exe = _find_bundled_python(app_dir) or (
        os.path.join(meipass, BUNDLED_DIR_NAME, "python.exe") if meipass else "")
    if python_exe and not os.path.isfile(python_exe):
        python_exe = ""
    print(f"[{'OK  ' if python_exe else 'MISS'}] {BUNDLED_DIR_NAME}"
          + (f" -> {python_exe}" if python_exe else ""))
    if not python_exe:
        code = 1
    if code:
        print("\nRESULT: FAIL - 运行时缺少沙箱文件或内置 Python 环境")
    else:
        print("\nRESULT: PASS - 运行时资源齐全")
    return code


def _resolve_targets(argv) -> list:
    if len(argv) > 1:
        return argv[1:]
    onedir = os.path.join("dist", "Harness", "Harness.exe")
    single = os.path.join("dist", "Harness.exe")
    if os.path.isfile(onedir):
        return [onedir]
    if os.path.isfile(single):
        return [single]
    if os.path.isdir(os.path.join("dist", "Harness")):
        return [os.path.join("dist", "Harness")]
    return []


def main(argv) -> int:
    code = check_runtime()
    targets = _resolve_targets(argv)
    if not targets:
        print("未找到 dist/Harness/Harness.exe，请先执行 build.bat 或传入产物路径。")
        return code or 1
    for target in targets:
        if os.path.isdir(target):
            code = max(code, check_dir(target))
        else:
            app_dir = os.path.dirname(os.path.abspath(target))
            if os.path.isfile(os.path.join(app_dir, "harness", "sandbox_guard.py")) or \
                    os.path.isfile(os.path.join(app_dir, "_internal", "harness", "sandbox_guard.py")):
                code = max(code, check_dir(app_dir))
            else:
                code = max(code, check_archive(target))
    return code


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))