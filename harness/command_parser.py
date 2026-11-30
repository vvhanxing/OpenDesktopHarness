"""从大模型回答中解析「本地执行命令」。

支持两种协议：
1. Harness 协议块（推荐）——```harness 内为 JSON：
   ```harness
   {"command": "python -V", "cwd": ".", "timeout": 60, "reason": "检查版本"}
   ```
2. 普通 shell 代码块（开关 extract_fenced_code）——```bash / ```powershell / ```cmd 等，
   整个代码块作为一条脚本执行。
另外提供无代码块时的 JSON 兜底提取。
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

FENCE_RE = re.compile(r"```([A-Za-z0-9_+\-.]*)[ \t]*\r?\n(.*?)```", re.DOTALL)
JSON_FALLBACK_RE = re.compile(r'\{[^{}]*"command"\s*:\s*"[^"]+"[^{}]*\}')

HARNESS_LANGS = {"harness", "harness-command", "harness-json", "harness_cmd"}
SHELL_LANG_HINTS = {
    "powershell": "powershell", "pwsh": "powershell", "ps1": "powershell",
    "cmd": "cmd", "bat": "cmd", "dos": "cmd", "console": "cmd",
    "bash": "bash", "sh": "bash", "shell": "bash", "zsh": "bash",
}
SHELL_LANGS = set(SHELL_LANG_HINTS)
PYTHON_LANGS = {"python", "python3", "py", "ipython", "py3"}
PYTHON_LANGUAGE_HINTS = {"python", "python3", "python-sandbox", "py", "ipython", "py3"}
KIND_SHELL = "shell"
KIND_PYTHON = "python"
KIND_SCREENSHOT = "screenshot"           # 截屏动作：客户端直接截取屏幕，不回传 shell

# harness JSON 中标识「截屏动作」的字段取值（action / tool / operation 或 language/kind）
SCREENSHOT_ACTION_NAMES = {"screenshot", "capture", "capture_screen",
                           "capture-screen", "screen", "snapshot", "截屏", "截图"}
SCREENSHOT_LANGUAGE_NAMES = {"screenshot", "screen", "capture", "snapshot"}


@dataclass
class CommandSpec:
    command: str
    cwd: str = "."
    timeout: int = 120
    reason: str = ""
    shell_hint: str = ""                 # powershell / cmd / bash
    kind: str = KIND_SHELL               # shell | python | screenshot
    source: str = "harness"              # harness | fenced | json | manual
    raw: str = ""
    params: Dict[str, Any] = field(default_factory=dict)   # 动作附加参数（如 region/filename）
    status: str = "pending"              # pending | approved | denied | executed | failed
    result: Dict[str, Any] = field(default_factory=dict)

    @property
    def language(self) -> str:
        if self.is_screenshot:
            return KIND_SCREENSHOT
        return KIND_PYTHON if self.kind == KIND_PYTHON else KIND_SHELL

    @property
    def is_python(self) -> bool:
        return self.kind == KIND_PYTHON

    @property
    def is_screenshot(self) -> bool:
        return self.kind == KIND_SCREENSHOT

    @property
    def fingerprint(self) -> str:
        key = f"{self.kind}\n{self.command}\n{self.cwd}\n{self.raw}".encode("utf-8")
        return hashlib.sha1(key).hexdigest()[:16]

    @property
    def one_liner(self) -> str:
        if self.is_screenshot:
            region = str(self.params.get("region") or "full")
            text = f"screenshot ({region})"
        else:
            text = " ".join(self.command.split())
            if self.is_python:
                text = f"python: {text}"
        return text if len(text) <= 120 else text[:117] + "..."


def _clean_comment_only(script: str) -> str:
    """去掉空行与注释行；若剩余为空则视为无命令。"""
    keep = []
    for line in script.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith(("#", "//", ";")) or stripped.lower().startswith("rem "):
            continue
        keep.append(line)
    return "\n".join(keep).strip()


def _spec_from_json(obj: Dict[str, Any], raw: str, source: str) -> Optional[CommandSpec]:
    language = str(
        obj.get("language") or obj.get("lang") or obj.get("kind") or ""
    ).strip().lower()
    action = str(
        obj.get("action") or obj.get("tool") or obj.get("operation") or ""
    ).strip().lower()
    if action in SCREENSHOT_ACTION_NAMES or language in SCREENSHOT_LANGUAGE_NAMES:
        return _screenshot_spec_from_json(obj, raw, source)
    is_python = language in PYTHON_LANGUAGE_HINTS or bool(obj.get("python"))
    raw_command = obj.get("command") or obj.get("cmd")
    script = obj.get("script") or obj.get("code") or obj.get("source")
    command = (script or raw_command) if is_python else (raw_command or script)
    if not isinstance(command, str) or not command.strip():
        return None
    try:
        timeout = int(obj.get("timeout") or 120)
    except (TypeError, ValueError):
        timeout = 120
    cwd = obj.get("cwd") or obj.get("working_dir") or "."
    shell_hint = str(obj.get("shell") or "").strip().lower()
    if shell_hint == "pwsh":
        shell_hint = "powershell"
    if shell_hint == "sh":
        shell_hint = "bash"
    if shell_hint not in {"", "powershell", "cmd", "bash"}:
        shell_hint = ""
    return CommandSpec(command=command.strip(),
                       cwd=str(cwd).strip() or ".",
                       timeout=max(1, min(timeout, 3600)),
                       reason=str(obj.get("reason") or obj.get("desc") or "").strip(),
                       shell_hint="" if is_python else shell_hint,
                       kind=KIND_PYTHON if is_python else KIND_SHELL,
                       source=source, raw=raw.strip())


def _screenshot_spec_from_json(obj: Dict[str, Any], raw: str, source: str) -> CommandSpec:
    """从 harness JSON 构建截屏动作（不执行 shell，客户端直接截取屏幕）。"""
    try:
        timeout = int(obj.get("timeout") or 120)
    except (TypeError, ValueError):
        timeout = 120
    try:
        delay = int(obj.get("delay") or 0)
    except (TypeError, ValueError):
        delay = 0
    params = {
        "region": str(obj.get("region") or obj.get("area") or obj.get("screen") or "full"),
        "filename": str(obj.get("filename") or obj.get("name") or obj.get("save_to") or "").strip(),
        "delay": max(0, min(delay, 600)),
        "crop": obj.get("crop") or obj.get("rect") or None,
    }
    params = {k: v for k, v in params.items() if v not in (None, "", 0)}
    if not params.get("region"):
        params["region"] = "full"
    return CommandSpec(command="screenshot",
                       cwd=str(obj.get("cwd") or ".").strip() or ".",
                       timeout=max(1, min(timeout, 3600)),
                       reason=str(obj.get("reason") or obj.get("desc") or "").strip()
                       or "AI 请求截取屏幕检查执行状态",
                       shell_hint="", kind=KIND_SCREENSHOT,
                       source=source, raw=raw.strip(), params=params)



def _parse_harness_body(body: str, raw: str) -> Optional[CommandSpec]:
    """解析 harness 块内容：支持 JSON 对象、对象数组，或直接写裸命令。"""
    body = body.strip()
    if not body:
        return None
    try:
        data = json.loads(body)
    except json.JSONDecodeError:
        if not body.startswith(("{", "[")):
            script = _clean_comment_only(body)
            if script:
                return CommandSpec(command=script, cwd=".", timeout=120,
                                   reason="来自 harness 代码块", source="harness",
                                   raw=raw.strip())
        return None
    if isinstance(data, list):
        for item in data:
            if isinstance(item, dict):
                return _spec_from_json(item, raw, "harness")
        return None
    if isinstance(data, dict):
        return _spec_from_json(data, raw, "harness")
    return None


def parse_commands(text: str, *, extract_fenced_code: bool = True,
                   extract_python: bool = True,
                   max_commands: int = 3) -> List[CommandSpec]:
    """解析模型回答，返回待执行命令列表（已去重、限量）。"""
    specs: List[CommandSpec] = []
    seen: set = set()

    def add(spec: Optional[CommandSpec]) -> None:
        if spec is None or spec.fingerprint in seen:
            return
        seen.add(spec.fingerprint)
        specs.append(spec)

    if not text:
        return specs

    for match in FENCE_RE.finditer(text):
        lang = (match.group(1) or "").strip().lower()
        body = match.group(2) or ""
        raw_block = match.group(0)
        if lang in HARNESS_LANGS or (not lang and '"command"' in body):
            add(_parse_harness_body(body, raw_block))
            continue
        if lang in PYTHON_LANGS:
            if not extract_python or not _clean_comment_only(body):
                continue
            add(CommandSpec(command=body.strip("\r\n"), cwd=".", timeout=120,
                            reason=f"来自 ```{lang}``` 代码块",
                            kind=KIND_PYTHON, source="fenced",
                            raw=raw_block.strip()))
            continue
        if not extract_fenced_code:
            continue
        if lang == "json":
            add(_parse_harness_body(body, raw_block))
            continue
        if lang in SHELL_LANGS:
            script = _clean_comment_only(body)
            if not script:
                continue
            add(CommandSpec(command=script, cwd=".", timeout=120,
                            reason=f"来自 ```{lang}``` 代码块",
                            shell_hint=SHELL_LANG_HINTS.get(lang, ""),
                            source="fenced", raw=raw_block.strip()))

    # 兜底：没有代码块但存在 {"command": "..."} 形式的 JSON
    if not specs:
        for match in JSON_FALLBACK_RE.finditer(text):
            add(_parse_harness_body(match.group(0), match.group(0)))

    return specs[:max(1, int(max_commands))]



def build_report(spec: CommandSpec, result: Dict[str, Any],
                 max_chars: int = 20000) -> str:
    """构造回传给 Dify 的执行结果文本（作为下一轮 query）。"""
    def cut(text: str) -> str:
        text = text or ""
        if len(text) > max_chars:
            return text[:max_chars] + f"\n...[输出已截断，共 {len(text)} 字符]"
        return text

    lines = [
        "<harness_execution_result>",
        f"language: {spec.language}",
        f"command: {spec.command}",
        f"cwd: {result.get('cwd', spec.cwd)}",
    ]
    if spec.is_screenshot:
        lines.append(f"screenshot_path: {result.get('screenshot_path') or ''}")
    if spec.is_python:
        lines.append(f"sandbox_dir: {result.get('sandbox_dir') or result.get('cwd', '')}")
        if result.get("interpreter_source"):
            lines.append(f"interpreter: {result.get('program', '')} "
                         f"({result.get('interpreter_source')})")
    lines.extend([
        f"status: {result.get('status', 'unknown')}",
        f"exit_code: {result.get('exit_code')}",
        f"elapsed_seconds: {round(float(result.get('elapsed') or 0.0), 3)}",
        "--- stdout ---",
        cut(str(result.get("stdout", ""))).rstrip() or "(empty)",
        "--- stderr ---",
        cut(str(result.get("stderr", ""))).rstrip() or "(empty)",
        "</harness_execution_result>",
        "请基于以上真实执行结果继续完成任务；若仍需执行命令，请继续按 harness 协议下发。",
    ])
    return "\n".join(lines)
