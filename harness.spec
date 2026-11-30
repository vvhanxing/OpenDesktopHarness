# -*- mode: python ; coding: utf-8 -*-
"""Open Desktop Harness 的 PyInstaller 打包配置（目录模式、无控制台窗口）。

用法：

    python -m PyInstaller --noconfirm --clean harness.spec

产物结构（dist/Harness/）：

    Harness/Harness.exe
    Harness/python3.12.16/          <- 随包分发的独立 Python 环境
    Harness/harness/sandbox_guard.py
    Harness/harness/sandbox_runner.py
    ...（PySide6 等运行库）

为什么是「目录模式」而不是单文件：
    需求要求把项目目录下的 ``./python3.12.16``（约 150MB，含 Lib/DLLs/Library/bin）
    一起分发。若打成单文件（-F），每次启动都要把整个解释器解压到 ``sys._MEIPASS``
    临时目录：启动慢、占磁盘，临时目录被清理后沙箱子进程也会失效。
    目录模式下 ``python3.12.16`` 与 ``Harness.exe`` 同级，沙箱与 shell 命令可以长期
    直接使用它；``contents_directory="."`` 让依赖平铺（不使用 _internal），使
    ``harness/`` 与 ``python3.12.16/`` 都在 exe 同级目录，符合
    ``harness/runtime_env.py`` 与 ``harness/sandbox.py`` 的搜索路径。

为什么需要这个 spec：
    ``harness/sandbox.py`` 是在**运行时**把 ``harness/sandbox_guard.py``（运行时护栏）
    和 ``harness/sandbox_runner.py``（沙箱启动器）复制到每次运行的沙箱目录，再交给
    独立的 python 进程执行。这两个文件从不会被应用 ``import``，PyInstaller 的静态
    分析看不到它们，因此作为 data 文件显式打包。

如果必须使用纯命令行打包，请改成：

    python -m PyInstaller --noconfirm --clean -D -w ^
        --contents-directory . ^
        --add-data "harness/sandbox_guard.py;harness" ^
        --add-data "harness/sandbox_runner.py;harness" ^
        --add-data "python3.12.16;python3.12.16" ^
        main.py
"""

from pathlib import Path

PROJECT_ROOT = Path(SPECPATH)          # noqa: F821 - PyInstaller 注入的全局变量

# 沙箱子进程会在运行时读取这两个文件，必须随包分发
SANDBOX_RUNTIME_FILES = ("sandbox_guard.py", "sandbox_runner.py")

# 随包分发的独立 Python 运行环境（与项目根目录下的文件夹同名）
BUNDLED_PYTHON_DIR_NAME = "python3.12.16"
BUNDLED_PYTHON_DIR = PROJECT_ROOT / BUNDLED_PYTHON_DIR_NAME
# ==================== 新增：图标路径 ====================
APP_ICON = PROJECT_ROOT / "app.ico"
if APP_ICON.is_file():
    print(f"[harness.spec] 使用图标: {APP_ICON}")
else:
    print(f"[harness.spec] 警告: 未找到 {APP_ICON}，将使用默认图标")
    APP_ICON = None

datas = [
    (str(PROJECT_ROOT / "harness" / name), "harness")
    for name in SANDBOX_RUNTIME_FILES
]

# 整个解释器目录原样复制到 exe 同级：Harness/python3.12.16/python.exe
if BUNDLED_PYTHON_DIR.is_dir():
    datas.append((str(BUNDLED_PYTHON_DIR), BUNDLED_PYTHON_DIR_NAME))
    print(f"[harness.spec] 打包内置 Python 环境: {BUNDLED_PYTHON_DIR}")
else:
    print(f"[harness.spec] 警告: 未找到 {BUNDLED_PYTHON_DIR}，产物将回退到系统 Python")

a = Analysis(                            # noqa: F821
    ["main.py"],
    pathex=[str(PROJECT_ROOT)],
    binaries=[],
    datas=datas,
    hiddenimports=[
        "harness.sandbox",
        "harness.executor",
        "harness.runtime_env",
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "tkinter",
        "numpy",
        "pandas",
        "matplotlib",
        "scipy",
    ],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)                        # noqa: F821

exe = EXE(                               # noqa: F821
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,               # 目录模式：依赖由 COLLECT 收集
    name="Harness",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,                       # 等价于 -w：GUI 程序不弹控制台
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

coll = COLLECT(                          # noqa: F821
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="Harness",
    contents_directory=".",              # 依赖平铺，python3.12.16 与 exe 同级
)