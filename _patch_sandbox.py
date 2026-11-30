"""临时补丁脚本：为 harness/sandbox.py 增加打包环境下的运行时文件定位（用完即删）。"""
from __future__ import annotations

from pathlib import Path

TARGET = Path(r"C:\Users\70Q9430\Desktop\项目\harness\harness\sandbox.py")
NL = "\r\n"
text = TARGET.read_text(encoding="utf-8", newline="")


def sub(old: str, new: str) -> None:
    global text
    old = old.replace("\n", NL)
    new = new.replace("\n", NL)
    count = text.count(old)
    if count != 1:
        raise SystemExit(f"匹配次数异常 {count}: {old.splitlines()[0]!r}")
    text = text.replace(old, new)


sub(
    '''HELPER_DIR = os.path.dirname(os.path.abspath(__file__))
GUARD_FILE = "sandbox_guard.py"
RUNNER_FILE = "sandbox_runner.py"
''',
    '''HELPER_DIR = os.path.dirname(os.path.abspath(__file__))
GUARD_FILE = "sandbox_guard.py"
RUNNER_FILE = "sandbox_runner.py"
''',
)

sub(
    '''MAX_PROBE_OUTPUT = 20000
''',
    '''MAX_PROBE_OUTPUT = 20000


class SandboxHelperMissing(RuntimeError):
    """打包产物中缺少沙箱运行时文件（sandbox_guard.py / sandbox_runner.py）。"""

    def __init__(self, names: List[str], searched: List[str]) -> None:
        super().__init__(", ".join(names))
        self.names = names
        self.searched = searched


def is_frozen() -> bool:
    """是否运行在 PyInstaller 等打包环境（单文件模式资源解压在 sys._MEIPASS）。"""
    return bool(getattr(sys, "frozen", False)) or bool(getattr(sys, "_MEIPASS", ""))


def helper_dirs() -> List[str]:
    """返回查找沙箱运行时文件的候选目录（按优先级排序）。

    源码运行时两个 helper 与 ``sandbox.py`` 同目录；PyInstaller 单文件模式（-F）
    会把 data 文件先解压到 ``sys._MEIPASS``，目录模式（-D）则放在 ``_internal``
    下，helper 的目标子目录是 ``harness``，因此这些位置都要搜索。
    """
    bases: List[str] = []
    meipass = getattr(sys, "_MEIPASS", "")
    if meipass:
        bases.append(meipass)
    exe_dir = os.path.dirname(os.path.abspath(sys.executable or ""))
    if exe_dir:
        bases.append(exe_dir)
        bases.append(os.path.join(exe_dir, "_internal"))

    candidates: List[str] = [HELPER_DIR]
    for base in bases:
        candidates.append(os.path.join(base, "harness"))
        candidates.append(base)
    seen: List[str] = []
    for path in candidates:
        if path and path not in seen:
            seen.append(path)
    return seen


def find_helper(name: str) -> str:
    """定位沙箱运行时文件，返回绝对路径；找不到时返回空字符串。"""
    for base in helper_dirs():
        candidate = os.path.join(base, name)
        if os.path.isfile(candidate):
            return os.path.abspath(candidate)
    return ""


def _missing_helper_message(exc: "SandboxHelperMissing") -> str:
    lines = [f"沙箱运行时文件缺失: {', '.join(exc.names)}"]
    if is_frozen():
        lines.append("当前程序是打包版本，说明 PyInstaller 没有把这些文件打进 bundle。")
    lines.append("已搜索目录: " + os.pathsep.join(exc.searched))
    lines.append(
        "请在项目根目录执行 python -m PyInstaller --noconfirm --clean harness.spec 重新打包；"
        "若直接用命令行打包，需显式加入："
        '--add-data "harness/sandbox_guard.py;harness" '
        '--add-data "harness/sandbox_runner.py;harness"'
    )
    return "\\n".join(lines)
''',
)

sub(
    '''def _copy_helpers(run_dir: str) -> None:
    for name in (GUARD_FILE, RUNNER_FILE):
        source = os.path.join(HELPER_DIR, name)
        if not os.path.isfile(source):
            raise FileNotFoundError(f"缺少沙箱运行时文件: {source}")
        shutil.copyfile(source, os.path.join(run_dir, name))
''',
    '''def _copy_helpers(run_dir: str) -> None:
    """把运行时护栏 / 启动器复制进本次沙箱目录（源码与打包环境都适用）。"""
    missing: List[str] = []
    for name in (GUARD_FILE, RUNNER_FILE):
        source = find_helper(name)
        if not source:
            missing.append(name)
            continue
        shutil.copyfile(source, os.path.join(run_dir, name))
    if missing:
        raise SandboxHelperMissing(missing, helper_dirs())
''',
)

sub(
    '''    root = sandbox_root(cfg)
    try:
        os.makedirs(runs_dir(cfg), exist_ok=True)
''',
    '''    root = sandbox_root(cfg)
    run_dir = ""
    try:
        os.makedirs(runs_dir(cfg), exist_ok=True)
''',
)

sub(
    '''            json.dump(meta, fp, ensure_ascii=False, indent=2)
    except OSError as exc:
        return None, f"创建沙箱运行目录失败: {exc}"
''',
    '''            json.dump(meta, fp, ensure_ascii=False, indent=2)
    except SandboxHelperMissing as exc:
        if run_dir:
            shutil.rmtree(run_dir, ignore_errors=True)
        return None, _missing_helper_message(exc)
    except OSError as exc:
        if run_dir:
            shutil.rmtree(run_dir, ignore_errors=True)
        return None, f"创建沙箱运行目录失败: {exc}"
''',
)

TARGET.write_text(text, encoding="utf-8", newline="")
print("patched", TARGET)