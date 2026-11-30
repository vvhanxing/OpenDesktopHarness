"""Python 沙箱：解释器解析、独立运行目录与环境隔离。

设计目标（对应需求）：
- **不依赖用户本机 Python**：优先使用应用自带的解释器 / 沙箱虚拟环境，
  再回退到 PATH 中的 python，找不到时给出清晰提示。
- **不与用户 Python 环境冲突**：``-I`` 隔离模式（等价 -E -s，忽略 PYTHON* 环境变量
  与用户 site-packages）、``-B`` 不写字节码、清空 PYTHONPATH/PYTHONHOME，
  可选专用 venv。
- **不破坏用户文件**：每次运行创建独立工作目录作为 cwd，脚本对用户工作目录只读，
  写操作、子进程、网络、ctypes 由 ``sandbox_guard`` 按配置限制。
- **可追溯**：运行目录保留最近 N 次，包含脚本、护栏、元信息，便于排查。
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
import uuid
from typing import Any, Dict, List, Optional, Tuple

from . import runtime_env
from .command_parser import CommandSpec
from .config import AppConfig

HELPER_DIR = os.path.dirname(os.path.abspath(__file__))
GUARD_FILE = "sandbox_guard.py"
RUNNER_FILE = "sandbox_runner.py"
SCRIPT_FILE = "script.py"
META_FILE = "run.json"
VENV_DIR_NAME = ".venv"
MAX_PROBE_OUTPUT = 20000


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
    return "\n".join(lines)

DEFAULT_SMOKE_SCRIPT = """\
import os
import sys

print("python", sys.version.split()[0])
print("cwd", os.getcwd())
print("sandbox", os.environ.get("HARNESS_SANDBOX_DIR"))
print("workdir", os.environ.get("HARNESS_WORKDIR"))
with open("result.txt", "w", encoding="utf-8") as fp:
    fp.write("sandbox-ok")
print("write-ok", os.path.getsize("result.txt"))
"""


# ---------------------------------------------------------------- 路径
def sandbox_root(cfg: AppConfig) -> str:
    """沙箱根目录：设置值优先，否则放在配置目录下的 sandbox。"""
    raw = (cfg.sandbox_root or "").strip()
    if raw:
        base = os.path.expanduser(raw)
    else:
        base = os.path.join(os.path.dirname(cfg.config_path), "sandbox")
    return os.path.abspath(base)


def runs_dir(cfg: AppConfig) -> str:
    return os.path.join(sandbox_root(cfg), "runs")


def venv_dir(cfg: AppConfig) -> str:
    return os.path.join(sandbox_root(cfg), VENV_DIR_NAME)


def venv_python(cfg: AppConfig) -> str:
    path = venv_dir(cfg)
    if os.name == "nt":
        return os.path.join(path, "Scripts", "python.exe")
    return os.path.join(path, "bin", "python")


# ---------------------------------------------------------------- 解释器
def _looks_like_python(path: str) -> bool:
    name = os.path.basename(path or "").lower()
    return name.startswith("python") or name.startswith("pypy")


def _bundled_candidates() -> List[str]:
    """应用目录附近可能附带的独立解释器（便于打包后仍然可用）。"""
    bases = [
        os.path.dirname(os.path.abspath(sys.executable or "")),
        os.path.dirname(HELPER_DIR),
        os.path.dirname(os.path.dirname(HELPER_DIR)),
    ]
    names = ["python.exe", "python3.exe"] if os.name == "nt" else ["python3", "python"]
    sub_dirs = [
        "", runtime_env.BUNDLED_DIR_NAME, "python", "runtime",
        "python-embed", "embedded", "python3",
    ]
    seen: List[str] = []
    for base in bases:
        for sub in sub_dirs:
            for name in names:
                candidate = os.path.join(base, sub, name) if sub else os.path.join(base, name)
                if candidate not in seen:
                    seen.append(candidate)
    return seen


def resolve_interpreter(
    cfg: AppConfig, use_venv: bool = True
) -> Tuple[str, List[str], str, str]:
    """返回 ``(程序, 前置参数, 来源说明, 错误信息)``。"""
    configured = (cfg.sandbox_python or "").strip()
    if configured:
        path = os.path.expanduser(configured)
        if os.path.isfile(path):
            return path, [], "设置中指定的解释器", ""
        return "", [], "", f"设置中指定的 Python 解释器不存在: {path}"

    if use_venv and cfg.sandbox_use_venv:
        path = venv_python(cfg)
        if os.path.isfile(path):
            return path, [], "沙箱专用虚拟环境", ""
        return "", [], "", (
            "已启用沙箱虚拟环境，但尚未创建。请打开「设置 → Python 沙箱」，"
            "点击「创建 / 修复虚拟环境」。"
        )

    # 随包分发的独立环境优先：打包后默认使用 ./python3.12.16，不依赖用户本机 Python
    bundled = runtime_env.bundled_python_exe()
    if bundled:
        return bundled, [], f"随包分发的 Python 环境（{os.path.dirname(bundled)}）", ""

    executable = sys.executable or ""
    if executable and os.path.isfile(executable) and _looks_like_python(executable):
        return executable, [], "应用内置解释器", ""

    for candidate in _bundled_candidates():
        if candidate and os.path.isfile(candidate) and _looks_like_python(candidate):
            return candidate, [], "应用目录附带解释器", ""

    for name in ("python", "python3", "python.exe", "python3.exe"):
        found = shutil.which(name)
        if found:
            return found, [], "PATH 中的 Python", ""

    if os.name == "nt":
        launcher = shutil.which("py")
        if launcher:
            return launcher, ["-3"], "Windows py 启动器", ""

    return "", [], "", (
        "未找到可用的 Python 解释器。请在「设置 → Python 沙箱」中指定 python 可执行文件，"
        "或运行「创建 / 修复虚拟环境」。"
    )


def describe(cfg: AppConfig) -> str:
    program, prefix, source, error = resolve_interpreter(cfg)
    lines = [
        f"解释器: {program or '(未找到)'}" + (f"（{source}）" if source else ""),
    ]
    if prefix:
        lines[0] += " " + " ".join(prefix)
    if error:
        lines.append(f"错误: {error}")
    lines.extend([
        f"沙箱根目录: {sandbox_root(cfg)}",
        f"写限制: {'只允许沙箱目录' if cfg.sandbox_guard_writes else '关闭'}",
        f"网络: {'允许' if cfg.sandbox_allow_network else '禁止'}",
        f"子进程: {'允许' if cfg.sandbox_allow_subprocess else '禁止'}",
        f"ctypes: {'允许' if cfg.sandbox_allow_ctypes else '禁止'}",
    ])
    return "\n".join(lines)


# ---------------------------------------------------------------- 环境
def _clean_env() -> Dict[str, str]:
    """剥离会污染隔离环境的 Python / 虚拟环境相关变量。"""
    drop = {
        "PYTHONPATH", "PYTHONHOME", "PYTHONSTARTUP", "PYTHONEXECUTABLE",
        "PYTHONUSERBASE", "PYTHONNOUSERSITE", "PYTHONIOENCODING", "PYTHONUTF8",
        "PYTHONDONTWRITEBYTECODE", "PYTHONUNBUFFERED", "VIRTUAL_ENV", "CONDA_PREFIX",
        "CONDA_DEFAULT_ENV", "PIP_REQUIRE_VIRTUALENV",
    }
    return {k: v for k, v in os.environ.items() if k.upper() not in drop}


def build_env(cfg: AppConfig, run_dir: str) -> Dict[str, str]:
    """构造沙箱子进程环境：临时目录、护栏开关、路径提示都指向本次运行目录。"""
    tmp_dir = os.path.join(run_dir, "tmp")
    os.makedirs(tmp_dir, exist_ok=True)
    env = _clean_env()
    env.update({
        "PYTHONUTF8": "1",
        "PYTHONIOENCODING": "utf-8",
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONNOUSERSITE": "1",
        "TMP": tmp_dir,
        "TEMP": tmp_dir,
        "TMPDIR": tmp_dir,
        "HARNESS_SANDBOX_DIR": run_dir,
        "HARNESS_WORKDIR": cfg.effective_workdir,
        "HARNESS_SANDBOX_GUARD_WRITES": "1" if cfg.sandbox_guard_writes else "0",
        "HARNESS_SANDBOX_NETWORK": "1" if cfg.sandbox_allow_network else "0",
        "HARNESS_SANDBOX_SUBPROCESS": "1" if cfg.sandbox_allow_subprocess else "0",
        "HARNESS_SANDBOX_CTYPES": "1" if cfg.sandbox_allow_ctypes else "0",
    })
    # 让脚本内部再启动的 python / pip 也默认命中随包分发的环境
    runtime_env.prepend_python_paths(env)
    return env


def _copy_helpers(run_dir: str) -> None:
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


def _cleanup_old_runs(cfg: AppConfig, keep: int, current: str = "") -> None:
    try:
        entries = [e for e in os.scandir(runs_dir(cfg)) if e.is_dir(follow_symlinks=False)]
    except OSError:
        return
    entries.sort(key=lambda e: e.stat().st_mtime, reverse=True)
    for index, entry in enumerate(entries):
        if entry.name == current:
            continue
        if index >= max(1, keep):
            shutil.rmtree(entry.path, ignore_errors=True)


# ---------------------------------------------------------------- 准备运行
def prepare_run(cfg: AppConfig, spec: CommandSpec) -> Tuple[Optional[Dict[str, Any]], str]:
    """创建本次运行的沙箱目录与脚本，返回执行参数或错误信息。"""
    if not cfg.sandbox_enabled:
        return None, "Python 沙箱已在设置中关闭（设置 → Python 沙箱）"

    program, prefix, source, error = resolve_interpreter(cfg)
    if error:
        return None, error

    root = sandbox_root(cfg)
    run_dir = ""
    try:
        os.makedirs(runs_dir(cfg), exist_ok=True)
        run_id = time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6]
        run_dir = os.path.join(runs_dir(cfg), run_id)
        os.makedirs(run_dir, exist_ok=False)
        _copy_helpers(run_dir)
        script_path = os.path.join(run_dir, SCRIPT_FILE)
        with open(script_path, "w", encoding="utf-8", newline="\n") as fp:
            fp.write(spec.command)
        meta = {
            "run_id": run_id,
            "created_at": int(time.time()),
            "reason": spec.reason,
            "source": spec.source,
            "interpreter": program,
            "interpreter_source": source,
            "workdir": cfg.effective_workdir,
            "timeout": int(spec.timeout or cfg.command_timeout),
            "sandbox_root": root,
        }
        with open(os.path.join(run_dir, META_FILE), "w", encoding="utf-8") as fp:
            json.dump(meta, fp, ensure_ascii=False, indent=2)
    except SandboxHelperMissing as exc:
        if run_dir:
            shutil.rmtree(run_dir, ignore_errors=True)
        return None, _missing_helper_message(exc)
    except OSError as exc:
        if run_dir:
            shutil.rmtree(run_dir, ignore_errors=True)
        return None, f"创建沙箱运行目录失败: {exc}"

    args = list(prefix) + [
        "-I", "-B", "-u", "-X", "utf8",
        os.path.join(run_dir, RUNNER_FILE),
        script_path,
    ]
    env = build_env(cfg, run_dir)
    _cleanup_old_runs(cfg, int(cfg.sandbox_keep_runs or 30), current=run_id)
    return {
        "run_id": run_id,
        "program": program,
        "args": args,
        "cwd": run_dir,
        "env": env,
        "source": source,
        "script_path": script_path,
        "sandbox_root": root,
    }, ""


# ---------------------------------------------------------------- 同步执行
def _to_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    return str(value)


def _subprocess_flags() -> int:
    return getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0


def run_prepared(prep: Dict[str, Any], timeout: float = 60.0) -> Dict[str, Any]:
    """同步执行一次已准备好的沙箱脚本（供自检 / 测试使用）。"""
    started = time.time()
    base = {
        "language": "python",
        "kind": "python",
        "command": "",
        "program": prep.get("program", ""),
        "cwd": prep.get("cwd", ""),
        "sandbox_dir": prep.get("cwd", ""),
        "interpreter_source": prep.get("source", ""),
        "exit_code": None,
        "stdout": "",
        "stderr": "",
        "elapsed": 0.0,
    }
    try:
        completed = subprocess.run(
            [prep["program"], *prep["args"]],
            cwd=prep["cwd"],
            env=prep["env"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=max(1.0, float(timeout)),
            creationflags=_subprocess_flags(),
        )
        base.update({
            "status": "succeeded" if completed.returncode == 0 else "failed",
            "exit_code": completed.returncode,
            "stdout": _to_text(completed.stdout)[:MAX_PROBE_OUTPUT],
            "stderr": _to_text(completed.stderr)[:MAX_PROBE_OUTPUT],
        })
    except subprocess.TimeoutExpired as exc:
        base.update({
            "status": "timeout",
            "stdout": _to_text(exc.stdout)[:MAX_PROBE_OUTPUT],
            "stderr": _to_text(exc.stderr)[:MAX_PROBE_OUTPUT] + "\n[sandbox] 执行超时",
        })
    except OSError as exc:
        base.update({"status": "failed", "stderr": f"启动沙箱进程失败: {exc}"})
    base["elapsed"] = round(time.time() - started, 3)
    return base


def smoke_test(cfg: AppConfig, script: Optional[str] = None,
               timeout: int = 30) -> Dict[str, Any]:
    """在真实沙箱中运行一段自检脚本，返回与 CommandExecutor 类似的结果字典。"""
    source = script or DEFAULT_SMOKE_SCRIPT
    spec = CommandSpec(command=source, cwd=".", timeout=int(timeout),
                       reason="Python 沙箱自检", kind="python",
                       source="sandbox-test", raw=source)
    prep, error = prepare_run(cfg, spec)
    if error:
        return {
            "language": "python", "kind": "python", "status": "failed",
            "exit_code": None, "stdout": "", "stderr": error, "elapsed": 0.0,
            "program": "", "cwd": "", "sandbox_dir": "", "interpreter_source": "",
        }
    result = run_prepared(prep, timeout=timeout + 15)
    result["command"] = source
    return result


# ---------------------------------------------------------------- 虚拟环境
def ensure_venv(cfg: AppConfig, timeout: int = 600) -> Dict[str, Any]:
    """创建（或修复）沙箱专用 venv，避免污染用户 Python 环境。"""
    program, prefix, source, error = resolve_interpreter(cfg, use_venv=False)
    if error:
        return {"status": "failed", "path": venv_python(cfg),
                "stdout": "", "stderr": error, "elapsed": 0.0}
    target = venv_dir(cfg)
    os.makedirs(os.path.dirname(target), exist_ok=True)

    started = time.time()
    command = [program, *prefix, "-m", "venv", "--clear", target]
    try:
        completed = subprocess.run(
            command, capture_output=True, timeout=timeout,
            creationflags=_subprocess_flags(),
        )
        stdout = _to_text(completed.stdout)[:MAX_PROBE_OUTPUT]
        stderr = _to_text(completed.stderr)[:MAX_PROBE_OUTPUT]
        ok = completed.returncode == 0 and os.path.isfile(venv_python(cfg))
        if not ok and completed.returncode == 0:
            stderr += "\n[sandbox] venv 已执行但未找到解释器: " + venv_python(cfg)
        return {
            "status": "succeeded" if ok else "failed",
            "path": venv_python(cfg),
            "program": program,
            "interpreter_source": source,
            "exit_code": completed.returncode,
            "stdout": stdout,
            "stderr": stderr,
            "elapsed": round(time.time() - started, 3),
        }
    except subprocess.TimeoutExpired:
        return {"status": "timeout", "path": venv_python(cfg), "program": program,
                "exit_code": None, "stdout": "",
                "stderr": "创建虚拟环境超时", "elapsed": round(time.time() - started, 3)}
    except OSError as exc:
        return {"status": "failed", "path": venv_python(cfg), "program": program,
                "exit_code": None, "stdout": "",
                "stderr": f"创建虚拟环境失败: {exc}",
                "elapsed": round(time.time() - started, 3)}