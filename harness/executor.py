"""本地命令执行器：桌面端 harness 的"手"。

- 使用 QProcess 在指定工作目录中执行模型下发的命令
- 支持 shell 自动探测（Windows: powershell/cmd，*nix: bash/sh）
- 超时强杀、实时输出流（sig_output）、结构化执行结果（sig_finished）
- allow / deny 正则策略校验（check_policy）
"""
from __future__ import annotations

import codecs
import os
import re
import shutil
import time
from typing import Any, Dict, List, Optional, Tuple

from PySide6.QtCore import QObject, QProcess, QProcessEnvironment, QTimer, Signal

from . import runtime_env
from . import screenshot as screenshot_util
from .command_parser import CommandSpec
from .config import AppConfig
from .sandbox import prepare_run, sandbox_root

IS_WINDOWS = os.name == "nt"
MAX_BUFFER = 400_000  # 单通道内存缓冲上限，防止超长输出撑爆内存

SHELL_CANDIDATES: Dict[str, List[str]] = {
    "powershell": ["pwsh", "powershell"],
    "cmd": ["cmd.exe", "cmd"],
    "bash": ["bash", "sh"],
}


def build_shell_command(shell: str, program: str, command: str) -> Tuple[str, List[str]]:
    """根据 shell 类型生成 (可执行程序, 参数列表)。"""
    if shell == "powershell":
        return program, ["-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                         "-Command", command]
    if shell == "cmd":
        return program, ["/c", command]
    return program, ["-lc", command]      # bash / sh


class CommandExecutor(QObject):
    sig_started = Signal(dict)               # spec 信息
    sig_output = Signal(str, str)            # 文本, "stdout" | "stderr"
    sig_finished = Signal(dict)              # 执行结果

    def __init__(self, cfg: AppConfig, parent: Optional[QObject] = None):
        super().__init__(parent)
        self.cfg = cfg
        self._proc: Optional[QProcess] = None
        self._timer: Optional[QTimer] = None
        self._spec: Optional[CommandSpec] = None
        self._cwd = ""
        self._shell = ""
        self._sandbox_dir = ""
        self._program = ""
        self._interpreter_source = ""
        self._decoders: Dict[str, Any] = {}
        self._buffers: Dict[str, str] = {"stdout": "", "stderr": ""}
        self._start_ts = 0.0
        self._timed_out = False
        self._cancelled = False
        self._finished_emitted = True

    # ---------------- 状态 ----------------
    @property
    def busy(self) -> bool:
        return self._proc is not None and not self._finished_emitted

    def cancel(self) -> None:
        """终止当前命令。"""
        if self._proc is not None and self._proc.state() != QProcess.ProcessState.NotRunning:
            self._cancelled = True
            self._proc.kill()

    # ---------------- 策略 ----------------
    @staticmethod
    def _match_any(patterns: List[str], text: str) -> Optional[str]:
        for pattern in patterns or []:
            pattern = (pattern or "").strip()
            if not pattern:
                continue
            try:
                if re.search(pattern, text, re.MULTILINE):
                    return pattern
            except re.error as exc:
                print(f"[executor] 无效正则 {pattern!r}: {exc}")
        return None

    def check_policy(self, spec: CommandSpec) -> Dict[str, Any]:
        """返回 {"allowed": bool, "needs_confirm": bool, "reason": str}"""
        if spec.is_screenshot:
            if not self.cfg.ai_screenshot_enabled:
                return {"allowed": False, "needs_confirm": False,
                        "reason": "模型截屏功能已在设置中关闭"}
            if self.cfg.auto_execute:
                return {"allowed": True, "needs_confirm": False,
                        "reason": "已开启自动执行（截屏）"}
            return {"allowed": True, "needs_confirm": True,
                    "reason": "AI 请求截取当前屏幕以检查执行状态"}
        if spec.is_python:
            # 脚本内容不是 shell 命令：交给沙箱护栏 + 用户确认来把控
            if not self.cfg.sandbox_enabled:
                return {"allowed": False, "needs_confirm": False,
                        "reason": "Python 沙箱已在设置中关闭"}
            if self.cfg.auto_execute:
                return {"allowed": True, "needs_confirm": False,
                        "reason": "已开启自动执行（Python 沙箱）"}
            return {"allowed": True, "needs_confirm": True,
                    "reason": "Python 沙箱执行需要用户确认"}
        deny = self._match_any(self.cfg.deny_patterns, spec.command)
        if deny:
            return {"allowed": False, "needs_confirm": False,
                    "reason": f"命中禁止规则: {deny}"}
        allow = self._match_any(self.cfg.allow_patterns, spec.command)
        if allow:
            return {"allowed": True, "needs_confirm": False,
                    "reason": f"命中允许规则: {allow}"}
        if self.cfg.auto_execute:
            return {"allowed": True, "needs_confirm": False, "reason": "已开启自动执行"}
        return {"allowed": True, "needs_confirm": True, "reason": "需要用户确认"}

    # ---------------- shell 解析 ----------------
    def resolve_shell(self, hint: str = "") -> Tuple[str, str, Optional[str]]:
        """返回 (shell 类型, 可执行程序路径, 错误信息)。"""
        order: List[str] = []
        hint = (hint or "").strip().lower()
        if hint in SHELL_CANDIDATES:
            order.append(hint)
        configured = (self.cfg.shell or "auto").strip().lower()
        if configured in SHELL_CANDIDATES and configured not in order:
            order.append(configured)
        default = "powershell" if IS_WINDOWS else "bash"
        if default not in order:
            order.append(default)
        fallback = "cmd" if IS_WINDOWS else "bash"
        if fallback not in order:
            order.append(fallback)

        for shell in order:
            for candidate in SHELL_CANDIDATES.get(shell, []):
                program = shutil.which(candidate)
                if program:
                    return shell, program, None
        return "", "", "未找到可用的 shell（powershell/cmd/bash）"

    def resolve_cwd(self, spec: CommandSpec) -> Tuple[str, Optional[str]]:
        """把命令里的相对 cwd 解析到配置的根工作目录下。"""
        base = self.cfg.effective_workdir
        raw = (spec.cwd or ".").strip()
        target = raw if os.path.isabs(raw) else os.path.normpath(os.path.join(base, raw))
        if not os.path.isdir(target):
            return base, f"工作目录不存在({target})，已回退到 {base}"
        return target, None

    # ---------------- 执行 ----------------
    def preview_cwd(self, spec: CommandSpec) -> str:
        """展示用工作目录：Python 脚本运行在每次独立的沙箱目录。"""
        if spec.is_screenshot:
            return self.cfg.effective_workdir
        if spec.kind == "python":
            return os.path.join(sandbox_root(self.cfg), "runs", "<每次运行独立目录>")
        cwd, _warn = self.resolve_cwd(spec)
        return cwd

    def run(self, spec: CommandSpec) -> None:
        """异步执行一条命令或 Python 沙箱脚本；结果通过 sig_finished 抛出。"""
        if self.busy:
            self._emit_failure(spec, "busy", "上一条命令仍在执行，请稍候", exit_code=None)
            return

        self._sandbox_dir = ""
        self._program = ""
        self._interpreter_source = ""
        self._cwd = ""

        if spec.is_screenshot:
            self._run_screenshot(spec)
            return

        if spec.kind == "python":
            self._run_python(spec)
            return

        shell, program, err = self.resolve_shell(spec.shell_hint)
        if err:
            self._emit_failure(spec, "failed", err, exit_code=None)
            return
        cwd, warn = self.resolve_cwd(spec)
        prog, args = build_shell_command(shell, program, spec.command)
        timeout_s = max(1, int(spec.timeout or self.cfg.command_timeout))
        self._start_process(spec, shell, cwd, prog, args,
                            timeout_s=timeout_s, warning=warn or "",
                            started_extra={"language": spec.language})

    def _run_python(self, spec: CommandSpec) -> None:
        """在隔离的 Python 沙箱中执行脚本（独立解释器 + 独立工作目录）。"""
        if not self.cfg.sandbox_enabled:
            self._emit_failure(spec, "denied",
                               "Python 沙箱已关闭（设置 → Python 沙箱）", exit_code=None)
            return
        prep, err = prepare_run(self.cfg, spec)
        if err:
            self._emit_failure(spec, "failed", f"Python 沙箱准备失败: {err}",
                               exit_code=None)
            return
        timeout_s = max(1, int(spec.timeout or self.cfg.command_timeout))
        self._start_process(
            spec, "python-sandbox", prep["cwd"], prep["program"], prep["args"],
            timeout_s=timeout_s, warning=prep.get("warning", ""),
            env=prep["env"], close_stdin=True,
            started_extra={
                "language": "python",
                "interpreter": prep["program"],
                "interpreter_source": prep.get("source", ""),
                "sandbox_dir": prep["cwd"],
            })

    def _run_screenshot(self, spec: CommandSpec) -> None:
        """截屏动作：Qt 同步截取屏幕，结果通过 sig_finished 抛出。

        不走 QProcess；截图保存成功后 result 里带有 ``screenshot_path``，
        主窗口会把它以图片形式回传给模型。
        """
        self._spec = spec
        self._cwd = self.cfg.effective_workdir
        self._shell = "screenshot"
        self._program = "QGuiApplication"
        self._interpreter_source = ""
        self._sandbox_dir = ""
        self._timed_out = False
        self._cancelled = False
        self._finished_emitted = False
        self._buffers = {"stdout": "", "stderr": ""}
        self._start_ts = time.time()

        self.sig_started.emit({
            "command": spec.command, "cwd": self._cwd, "shell": "screenshot",
            "program": "QGuiApplication", "timeout": max(1, int(spec.timeout)),
            "reason": spec.reason, "warning": "", "kind": spec.kind,
            "region": spec.params.get("region", "full"),
        })
        start = time.time()
        path = ""
        try:
            path = screenshot_util.capture_screenshot(
                self.cfg,
                region=str(spec.params.get("region") or "full"),
                filename=str(spec.params.get("filename") or ""),
                delay=int(spec.params.get("delay") or 0))
            status, exit_code, stdout, stderr = "succeeded", 0, \
                f"已保存截图: {path}", ""
        except Exception as exc:                            # noqa: BLE001
            status, exit_code, stdout, stderr = "failed", None, "", \
                f"截屏失败: {exc}"
        result = {
            "command": spec.command, "kind": spec.kind, "language": spec.language,
            "cwd": self._cwd, "sandbox_dir": "", "program": self._program,
            "interpreter_source": "", "shell": "screenshot", "status": status,
            "exit_code": exit_code, "elapsed": round(time.time() - start, 3),
            "stdout": stdout, "stderr": stderr,
            "started_at": int(self._start_ts), "finished_at": int(time.time()),
            "screenshot_path": path,
        }
        self._finished_emitted = True
        self._cleanup()
        self.sig_finished.emit(result)

    def _start_process(self, spec: CommandSpec, shell: str, cwd: str,
                       program: str, args: List[str], *, timeout_s: int,
                       warning: str = "", env: Optional[Dict[str, str]] = None,
                       close_stdin: bool = False,
                       started_extra: Optional[Dict[str, Any]] = None) -> None:
        self._spec = spec
        self._cwd = cwd
        self._shell = shell
        self._program = program
        self._interpreter_source = str((started_extra or {}).get("interpreter_source", ""))
        self._sandbox_dir = cwd if spec.kind == "python" else ""
        self._timed_out = False
        self._cancelled = False
        self._finished_emitted = False
        self._buffers = {"stdout": "", "stderr": ""}
        self._decoders = {
            "stdout": codecs.getincrementaldecoder("utf-8")("replace"),
            "stderr": codecs.getincrementaldecoder("utf-8")("replace"),
        }
        self._start_ts = time.time()

        proc = QProcess(self)
        proc.setWorkingDirectory(cwd)
        proc.setProcessChannelMode(QProcess.ProcessChannelMode.SeparateChannels)
        if env is None:
            proc.setProcessEnvironment(self._env())
        else:
            qenv = QProcessEnvironment()
            for key, value in env.items():
                qenv.insert(str(key), str(value))
            proc.setProcessEnvironment(qenv)
        proc.readyReadStandardOutput.connect(lambda: self._on_ready(proc, "stdout"))
        proc.readyReadStandardError.connect(lambda: self._on_ready(proc, "stderr"))
        proc.finished.connect(self._on_finished)
        proc.errorOccurred.connect(self._on_error)
        self._proc = proc

        timeout_ms = max(1, int(timeout_s)) * 1000
        timer = QTimer(self)
        timer.setSingleShot(True)
        timer.timeout.connect(self._on_timeout)
        self._timer = timer

        info = {
            "command": spec.command, "cwd": cwd, "shell": shell, "program": program,
            "timeout": timeout_ms // 1000, "reason": spec.reason,
            "warning": warning or "", "kind": spec.kind,
        }
        info.update(started_extra or {})
        self.sig_started.emit(info)
        if warning:
            self.sig_output.emit(f"[warn] {warning}\n", "stderr")
        timer.start(timeout_ms)
        proc.start(program, args)
        if close_stdin:
            proc.closeWriteChannel()

    def _env(self) -> QProcessEnvironment:
        env = QProcessEnvironment.systemEnvironment()
        env.insert("PYTHONIOENCODING", "utf-8")
        env.insert("PYTHONUTF8", "1")
        # 把随包分发的 python3.12.16 前置到 PATH：
        # 模型执行 `python -V` / `pip install ...` 时默认使用内置环境
        runtime_env.prepend_python_paths(env)
        return env

    # ---------------- 输出/结束 ----------------
    def _on_ready(self, proc: QProcess, channel: str) -> None:
        if channel == "stdout":
            data = bytes(proc.readAllStandardOutput())
        else:
            data = bytes(proc.readAllStandardError())
        if not data:
            return
        text = self._decoders[channel].decode(data)
        if not text:
            return
        if len(self._buffers[channel]) < MAX_BUFFER:
            self._buffers[channel] += text
        self.sig_output.emit(text, channel)

    def _on_timeout(self) -> None:
        self._timed_out = True
        if self._proc is not None and self._proc.state() != QProcess.ProcessState.NotRunning:
            self.sig_output.emit("\n[harness] 命令超时，正在终止进程...\n", "stderr")
            self._proc.kill()

    def _on_error(self, error: QProcess.ProcessError) -> None:
        if error == QProcess.ProcessError.FailedToStart:
            self._emit_failure(self._spec, "failed",
                               f"进程启动失败: {self._proc.program() if self._proc else ''}",
                               exit_code=None)

    def _on_finished(self, exit_code: int, exit_status: QProcess.ExitStatus) -> None:
        if self._finished_emitted:
            return
        self._finished_emitted = True
        if self._timer is not None:
            self._timer.stop()
        # flush 解码器残余字节
        for channel in ("stdout", "stderr"):
            tail = self._decoders[channel].decode(b"", final=True)
            if tail:
                self._buffers[channel] += tail
        spec = self._spec
        elapsed = round(time.time() - self._start_ts, 3)
        if self._timed_out:
            status = "timeout"
        elif self._cancelled:
            status = "stopped"
        elif exit_status == QProcess.ExitStatus.CrashExit:
            status = "failed"
        else:
            status = "succeeded" if exit_code == 0 else "failed"
        result = {
            "command": spec.command if spec else "",
            "kind": spec.kind if spec else "shell",
            "language": spec.language if spec else "shell",
            "cwd": self._cwd,
            "sandbox_dir": self._sandbox_dir,
            "program": self._program,
            "interpreter_source": self._interpreter_source,
            "shell": self._shell,
            "status": status,
            "exit_code": exit_code,
            "elapsed": elapsed,
            "stdout": self._buffers["stdout"][:MAX_BUFFER],
            "stderr": self._buffers["stderr"][:MAX_BUFFER],
            "started_at": int(self._start_ts),
            "finished_at": int(time.time()),
        }
        self._cleanup()
        self.sig_finished.emit(result)

    def _emit_failure(self, spec: Optional[CommandSpec], status: str, message: str,
                      exit_code: Optional[int]) -> None:
        self._cleanup()
        self._finished_emitted = True
        self.sig_finished.emit({
            "command": spec.command if spec else "",
            "kind": spec.kind if spec else "shell",
            "language": spec.language if spec else "shell",
            "cwd": self._cwd or self.cfg.effective_workdir,
            "sandbox_dir": self._sandbox_dir,
            "program": self._program,
            "interpreter_source": self._interpreter_source,
            "shell": self._shell,
            "status": status,
            "exit_code": exit_code,
            "elapsed": 0.0,
            "stdout": "",
            "stderr": message,
            "started_at": int(time.time()),
            "finished_at": int(time.time()),
        })

    def _cleanup(self) -> None:
        if self._timer is not None:
            self._timer.stop()
            self._timer.deleteLater()
            self._timer = None
        if self._proc is not None:
            try:
                self._proc.deleteLater()
            except RuntimeError:
                pass
            self._proc = None
        self._spec = None
