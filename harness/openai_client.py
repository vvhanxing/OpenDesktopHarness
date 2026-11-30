"""OpenAI 兼容 API 客户端（支持通义千问 Qwen / DeepSeek / Kimi Moonshot / 智谱 GLM 等）。

协议：
- GET  {base}/models            测试连接 / 获取模型列表
- POST {base}/chat/completions  对话生成（SSE streaming）

事件归一化：``chat_stream`` 会把 OpenAI 的增量输出转成与 ``DifyClient`` 对齐的
dict（``{"event": "message", "answer": ...}`` / ``{"event": "message_end", ...}``），
方便 UI / Worker 直接复用现有的流式渲染与 Harness 命令闭环。
"""
from __future__ import annotations

import base64
import json
import os
from typing import Any, Dict, Iterator, List, Optional

import requests

from .config import AppConfig


# ---------------- 多模态图片（OpenAI Images API 风格 content 数组） ----------------
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"}
IMAGE_MIME = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
              ".gif": "image/gif", ".webp": "image/webp", ".bmp": "image/bmp"}
MAX_IMAGE_BYTES = 10 * 1024 * 1024       # 超过该大小的本地图片不编码，仅回显路径


def is_image_path(path: str) -> bool:
    """按扩展名判断是否可作为多模态图片附件。"""
    return os.path.splitext(str(path))[1].lower() in IMAGE_EXTS


def encode_image_data_url(path: str, max_bytes: int = MAX_IMAGE_BYTES) -> Optional[str]:
    """把本地图片编码为 ``data:<mime>;base64,...`` 的 data URL。

    读取失败 / 超过大小上限 / 非图片文件时返回 None。
    """
    path = str(path)
    if not is_image_path(path):
        return None
    try:
        size = os.path.getsize(path)
    except OSError:
        return None
    if size <= 0 or size > max_bytes:
        return None
    ext = os.path.splitext(path)[1].lower()
    mime = IMAGE_MIME.get(ext, "application/octet-stream")
    try:
        with open(path, "rb") as fp:
            return f"data:{mime};base64," + base64.b64encode(fp.read()).decode("ascii")
    except OSError:
        return None


class OpenAIAPIError(Exception):
    """OpenAI 兼容接口错误。"""

    def __init__(self, message: str, status: Optional[int] = None,
                 code: Optional[str] = None, payload: Optional[Dict[str, Any]] = None):
        super().__init__(message)
        self.message = message
        self.status = status
        self.code = code
        self.payload = payload or {}

    def __str__(self) -> str:
        parts = []
        if self.status:
            parts.append(f"HTTP {self.status}")
        if self.code:
            parts.append(str(self.code))
        parts.append(self.message)
        return " | ".join(parts)


class OpenAIClient:
    """轻量同步客户端；所有网络调用都应放到 QThread 中执行。"""

    def __init__(self, cfg: AppConfig):
        self.cfg = cfg

    # ---------------- 内部工具 ----------------
    @property
    def base(self) -> str:
        return self.cfg.openai_base

    def _headers(self, json_body: bool = True,
                 extra: Optional[Dict[str, str]] = None) -> Dict[str, str]:
        if not self.cfg.api_key:
            raise OpenAIAPIError("未配置 API Key，请在「设置 → 接口」中填写。",
                                 code="no_api_key")
        headers = {"Authorization": f"Bearer {self.cfg.api_key}"}
        if json_body:
            headers["Content-Type"] = "application/json"
        if extra:
            headers.update(extra)
        return headers

    def _timeout(self) -> tuple:
        return (max(1, int(self.cfg.connect_timeout)), max(5, int(self.cfg.read_timeout)))

    def _url(self, path: str) -> str:
        return f"{self.base}/{path.lstrip('/')}"

    @staticmethod
    def _raise_for_response(resp: requests.Response) -> None:
        if resp.status_code < 400:
            return
        code, message = None, ""
        try:
            data = resp.json()
            error = data.get("error") if isinstance(data, dict) else None
            if isinstance(error, dict):
                code = error.get("code") or error.get("type")
                message = error.get("message") or ""
            message = message or data.get("message") or ""
        except Exception:
            message = (resp.text or "")[:500]
        if not message:
            message = f"请求失败: HTTP {resp.status_code}"
        raise OpenAIAPIError(message, status=resp.status_code, code=code)

    # ---------------- 模型 ----------------
    def models(self) -> Dict[str, Any]:
        """GET {base}/models：测试连接并列出可用模型。"""
        resp = requests.get(self._url("models"),
                            headers=self._headers(json_body=False),
                            timeout=self._timeout(), verify=self.cfg.verify_ssl)
        self._raise_for_response(resp)
        return resp.json()

    # ---------------- 对话 ----------------
    def chat_stream(self, messages: List[Dict[str, str]], model: str,
                    cancel_flag: Optional[List[bool]] = None,
                    state: Optional[Dict[str, Any]] = None) -> Iterator[Dict[str, Any]]:
        """POST {base}/chat/completions（stream=True）。

        归一化后的事件：
        - {"event": "message", "answer": str, ...}      增量文本
        - {"event": "message_end", "metadata": {usage}} 结束
        """
        if state is None:
            state = {}
        state["provider"] = "openai"
        state["model"] = model
        body: Dict[str, Any] = {
            "model": model,
            "messages": list(messages or []),
            "stream": True,
        }
        headers = self._headers(extra={"Accept": "text/event-stream"})
        resp = requests.post(self._url("chat/completions"), headers=headers,
                             json=body, stream=True,
                             timeout=self._timeout(), verify=self.cfg.verify_ssl)
        finish_seen = False
        try:
            self._raise_for_response(resp)
            resp.encoding = "utf-8"
            for raw in resp.iter_lines(decode_unicode=True):
                if cancel_flag is not None and cancel_flag[0]:
                    return
                if raw is None:
                    continue
                line = raw.strip("\r")
                if not line or line.startswith(":") or not line.startswith("data:"):
                    continue
                data = line[5:].lstrip()
                if not data or data == "[DONE]":
                    continue
                try:
                    obj = json.loads(data)
                except json.JSONDecodeError:
                    continue
                if not isinstance(obj, dict):
                    continue
                if obj.get("usage"):
                    state["usage"] = obj.get("usage")
                if not state.get("message_id"):
                    state["message_id"] = str(obj.get("id") or "")
                for choice in obj.get("choices") or []:
                    if not isinstance(choice, dict):
                        continue
                    delta = choice.get("delta") or {}
                    finish = choice.get("finish_reason")
                    # 推理字段（DeepSeek-R1 / 部分 GLM 的思考内容）不写入正文
                    reasoning = delta.get("reasoning_content")
                    if reasoning:
                        state["reasoning"] = str(state.get("reasoning") or "") + str(reasoning)
                    content = delta.get("content")
                    if content:
                        yield {
                            "event": "message",
                            "answer": content,
                            "conversation_id": state.get("conversation_id") or "",
                            "task_id": state.get("task_id") or "",
                            "message_id": state.get("message_id") or "",
                        }
                    if finish and not finish_seen:
                        finish_seen = True
                        yield self._end_event(state, state.get("usage"))
            if not finish_seen and not (cancel_flag is not None and cancel_flag[0]):
                yield self._end_event(state, state.get("usage"))
        finally:
            resp.close()

    def _end_event(self, state: Dict[str, Any],
                   usage: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        return {
            "event": "message_end",
            "conversation_id": state.get("conversation_id") or "",
            "task_id": state.get("task_id") or "",
            "message_id": state.get("message_id") or "",
            "metadata": {"usage": usage or {}},
        }

    @staticmethod
    def make_messages(history: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """从本地历史记录（HistoryStore.messages）构建 chat/completions 的 messages。

        - 跳过 role 为 ``tool`` 的条目（harness 执行结果随后会以 user 消息回传）
        - 只保留 system / user / assistant 消息
        - content 既可能是普通字符串，也可能是多模态 content 列表
          （text + image_url），后者原样透传
        """
        messages: List[Dict[str, Any]] = []
        for msg in history or []:
            role = str(msg.get("role") or "")
            content = msg.get("content")
            if role == "tool" or content is None or content == "":
                continue
            if not isinstance(content, (str, list)):
                content = str(content)
            if role in ("system", "user", "assistant"):
                messages.append({"role": role, "content": content})
        return messages