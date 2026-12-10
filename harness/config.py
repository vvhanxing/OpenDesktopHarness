"""配置与本地历史持久化。

- 配置保存在 QStandardPaths.AppConfigLocation/config.json
- API Key 做了 base64 混淆存储（注意：这不是加密，生产环境建议接入系统 keyring）
- 会话历史缓存在 history.json，离线也可查看
"""
from __future__ import annotations

import base64
import json
import os
import time
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List

from PySide6.QtCore import QDir, QStandardPaths

APP_NAME = "Open Desktop Harness"
ORG_NAME = "OpenDesktopHarness"
DEFAULT_BASE_URL = "https://ookoo.is.panasonic.cn/v1"

# ---- OpenAI 兼容模式服务商预设（供设置界面快速填充）----
OPENAI_PROVIDER_PRESETS = [
    {"name": "自定义 OpenAI 兼容", "base_url": "", "model": ""},
    {"name": "通义千问 Qwen (DashScope)", "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
     "model": "qwen-plus"},
    {"name": "DeepSeek", "base_url": "https://api.deepseek.com/v1", "model": "deepseek-chat"},
    {"name": "Kimi (Moonshot)", "base_url": "https://api.moonshot.cn/v1", "model": "moonshot-v1-autos"},
    {"name": "智谱 GLM", "base_url": "https://open.bigmodel.cn/api/paas/v4", "model": "glm-4-flash"},
]

DEFAULT_SYSTEM_PROMPT = """你运行在「Open Desktop Harness」桌面客户端中，该客户端可以在用户本机执行你下发的命令并把真实执行结果回传给你。

当你需要在本机执行命令（例如运行脚本、检查环境、编译、列目录、git 操作等）时，必须严格遵守以下协议：

1. 只输出一个独立的 fenced code block，语言标记使用 harness，内容为单行 JSON 对象：
```harness
{"command": "./_internal/python3.12.10/python.exe -V", "cwd": ".", "timeout": 60, "reason": "检查 Python 版本"}
```
字段说明：
- command  (必填, string) 要在本机执行的命令；Windows 默认使用 PowerShell 语法，跨平台命令请使用 python/git 等通用可执行程序。
- cwd      (选填, string) 相对工作目录的子路径，默认为 "."。
- timeout  (选填, int)    超时秒数，默认 120。
- reason   (选填, string) 一句话说明为什么要执行该命令。

2. 一次回答最多下发 3 条命令，且彼此不能有依赖关系（有依赖请等待执行结果后再下发下一条）。
3. 禁止下发删除根目录、格式化磁盘、批量删除用户数据等破坏性命令；需要高危操作时先向用户说明并等待确认。
4. 命令块之外可以正常输出 Markdown 说明文字。收到 <harness_execution_result> 包裹的执行结果后，请基于真实输出继续分析或给出下一步命令，不要臆造执行结果。
5. 命令前加上 `[Console]::OutputEncoding = [System.Text.Encoding]::UTF8`避免PowerShell回传时使用了非 UTF-8 编码导致中文乱码。
6  执行命令安装python包时需加上代理:./_internal/python3.12.10/python.exe -m pip install xxx -i http://mirrors.aliyun.com/pypi/simple/ --trusted-host mirrors.aliyun.com --proxy=10.196.22.18:8080 --no-cache-dir  --default-timeout=120
7. 需要运行 Python 脚本时，优先使用内置 Python 沙箱（隔离环境，不影响用户本机 Python,位置在./_internal/python3.12.10/python.exe），而不是执行 `python xxx.py`：
8. 任务完成后，请用 Markdown 总结结论；若无需执行命令，正常回答即可。
9. 需要检查屏幕 / 应用界面 / 任务的实时执行状态时，可以下发「截屏」动作（不执行任何命令）：
```harness
{"action": "screenshot", "region": "full", "reason": "检查当前界面/任务状态"}
```
截图完成后客户端会以图片形式回传给你，请基于截图内容继续分析或执行后续命令；必要时可以多次截屏对比执行前后状态。
"""

DENY_PRESETS = [
    r"(?i)\brm\s+-rf?\s+[/\\](?![^\s/\\])",   # rm -rf /
    r"(?i)\bformat(\.com)?\s+[a-z]:",          # format C:
    r"(?i)\bmkfs\b",
    r"(?i)\bshutdown\b|\breboot\b",
    r"(?i)Remove-Item\s+.*C:\\",
    r"(?i)\bgit\s+push\s+.*--force",
]


def _config_dir() -> str:
    path = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.AppConfigLocation)
    if not path:
        path = os.path.join(os.path.expanduser("~"), ".dify_harness")
    path = os.path.join(path, ORG_NAME, APP_NAME)
    QDir().mkpath(path)
    return path



@dataclass
class AppConfig:
    # ---- Dify 接口 ----
    base_url: str = DEFAULT_BASE_URL
    api_key: str = ""
    user: str = "desktop-harness-user"
    response_mode: str = "streaming"          # streaming | blocking
    verify_ssl: bool = True
    connect_timeout: int = 15
    read_timeout: int = 600
    auto_generate_name: bool = True
    workflow_id: str = ""                     # 可选，指定工作流版本
    enable_trace_id: bool = False

    # ---- 接口模式（dify / openai 兼容）----
    provider: str = "dify"            # dify | openai
    model: str = ""                   # OpenAI 兼容模式的模型名（Qwen/DeepSeek/Kimi/GLM 等）
    openai_base_url: str = ""         # OpenAI 兼容 Base URL；留空则使用 base_url
    openai_allow_images: bool = True  # OpenAI 兼容模式允许把本地图片以 base64 多模态内容发送（需模型支持 vision）
    ai_screenshot_enabled: bool = True  # 允许模型通过 harness 协议请求截屏并回传截图

    # ---- 应用变量 / 提示词 ----
    inputs: Dict[str, Any] = field(default_factory=dict)
    system_prompt: str = DEFAULT_SYSTEM_PROMPT
    prepend_system_prompt: bool = True        # 把协议提示词拼接到 query 前

    # ---- Harness 本地执行 ----
    workdir: str = ""
    shell: str = "auto"                       # auto | powershell | cmd | bash | sh
    command_timeout: int = 36000
    auto_execute: bool = False                # 免确认自动执行
    auto_feedback: bool = True                # 执行结果自动回传给 Dify
    max_agent_steps: int = 100                  # 单次提问允许的命令闭环轮数
    max_commands_per_message: int = 3
    extract_fenced_code: bool = True          # 允许从 ```bash/```powershell 代码块提取
    max_output_chars: int = 30000             # 回传给模型的输出截断长度
    allow_patterns: List[str] = field(default_factory=list)
    deny_patterns: List[str] = field(default_factory=lambda: list(DENY_PRESETS))

    # ---- Python 沙箱 ----
    sandbox_enabled: bool = True              # 允许模型通过 python 沙箱执行脚本
    sandbox_python: str = ""                  # 指定解释器；留空自动探测
    sandbox_root: str = ""                    # 沙箱根目录；留空使用配置目录/sandbox
    sandbox_use_venv: bool = False            # 使用 <沙箱根目录>/.venv 专用虚拟环境
    sandbox_guard_writes: bool = True         # 只允许写入沙箱运行目录
    sandbox_allow_network: bool = True        # 默认允许脚本联网
    sandbox_allow_subprocess: bool = False    # 默认禁止脚本启动子进程
    sandbox_allow_ctypes: bool = False        # 默认禁止 ctypes 调用本机动态库
    sandbox_keep_runs: int = 30               # 保留最近 N 次运行目录
    sandbox_extract_python_fenced: bool = True  # 把 ```python 代码块交给沙箱执行

    # ---- UI 状态 ----
    last_conversation_id: str = ""
    window_geometry: str = ""
    ui_theme: str = "dark"                     # dark | light
    ui_accent: str = "violet"                  # violet | blue | green | orange
    ui_inspector: bool = True                  # 右侧检查器是否展开

    # ---------------- 序列化 ----------------
    def to_dict(self) -> Dict[str, Any]:
        data = asdict(self)
        data["api_key"] = _b64_encode(self.api_key)
        return data

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "AppConfig":
        data = dict(data or {})
        if "api_key" in data:
            data["api_key"] = _b64_decode(str(data.get("api_key") or ""))
        known = set(cls.__dataclass_fields__)  # type: ignore[attr-defined]
        return cls(**{k: v for k, v in data.items() if k in known})

    @property
    def config_path(self) -> str:
        return os.path.join(_config_dir(), "config.json")

    @property
    def history_path(self) -> str:
        return os.path.join(_config_dir(), "history.json")

    def save(self) -> None:
        tmp = self.config_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fp:
            json.dump(self.to_dict(), fp, ensure_ascii=False, indent=2)
        os.replace(tmp, self.config_path)

    @classmethod
    def load(cls) -> "AppConfig":
        path = os.path.join(_config_dir(), "config.json")
        if os.path.exists(path):
            try:
                with open(path, "r", encoding="utf-8") as fp:
                    return cls.from_dict(json.load(fp))
            except Exception as exc:  # 配置损坏时回退默认值
                print(f"[config] 读取配置失败，使用默认配置: {exc}")
        return cls()

    @property
    def api_base(self) -> str:
        return (self.base_url or DEFAULT_BASE_URL).rstrip("/")

    @property
    def openai_base(self) -> str:
        """OpenAI 兼容模式接口地址（openai_base_url 为空时回退到 base_url）。"""
        url = (self.openai_base_url or "").strip().rstrip("/")
        return url or self.api_base

    @property
    def effective_workdir(self) -> str:
        return os.path.abspath(os.path.expanduser(self.workdir or os.getcwd()))

    @property
    def skills_dir(self) -> str:
        """Skill 存放目录：<config>/skills/<名称>/SKILL.md（与 Claude Code 一致）。"""
        return os.path.join(_config_dir(), "skills")


def _b64_encode(text: str) -> str:
    if not text:
        return ""
    return "b64:" + base64.b64encode(text.encode("utf-8")).decode("ascii")


def _b64_decode(text: str) -> str:
    if not text:
        return ""
    if text.startswith("b64:"):
        try:
            return base64.b64decode(text[4:].encode("ascii")).decode("utf-8")
        except Exception:
            return ""
    return text  # 兼容手工写入的明文 key


class HistoryStore:
    """本地会话历史缓存（离线可读）。结构: {conversation_id: {title, updated, messages:[...]}}"""

    def __init__(self, path: str):
        self.path = path
        self._data: Dict[str, Dict[str, Any]] = {}
        self.load()

    def load(self) -> None:
        if os.path.exists(self.path):
            try:
                with open(self.path, "r", encoding="utf-8") as fp:
                    self._data = json.load(fp) or {}
            except Exception:
                self._data = {}

    def flush(self) -> None:
        tmp = self.path + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as fp:
                json.dump(self._data, fp, ensure_ascii=False, indent=2)
            os.replace(tmp, self.path)
        except Exception as exc:
            print(f"[history] 保存失败: {exc}")

    def conversations(self) -> List[Dict[str, Any]]:
        items = [
            {"id": cid, "title": v.get("title") or "新会话", "updated": v.get("updated", 0)}
            for cid, v in self._data.items()
        ]
        return sorted(items, key=lambda x: x["updated"], reverse=True)

    def messages(self, conversation_id: str) -> List[Dict[str, Any]]:
        return list(self._data.get(conversation_id, {}).get("messages", []))

    def set_title(self, conversation_id: str, title: str) -> None:
        if not conversation_id:
            return
        entry = self._data.setdefault(conversation_id, {"messages": []})
        entry["title"] = title
        entry["updated"] = int(time.time())
        self.flush()

    def append(self, conversation_id: str, role: str, content: str, **extra: Any) -> None:
        if not conversation_id:
            return
        entry = self._data.setdefault(conversation_id, {"messages": []})
        msg: Dict[str, Any] = {"role": role, "content": content, "ts": int(time.time())}
        msg.update(extra)
        entry.setdefault("messages", []).append(msg)
        entry["updated"] = int(time.time())
        if not entry.get("title") and role == "user":
            first = content.strip().splitlines()[0] if content.strip() else "新会话"
            entry["title"] = first[:40]
        self.flush()

    def remove(self, conversation_id: str) -> None:
        self._data.pop(conversation_id, None)
        self.flush()

    def clear(self) -> None:
        self._data = {}
        self.flush()
