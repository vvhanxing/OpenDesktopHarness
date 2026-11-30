"""Dify Service API 客户端封装（对话型 / 工作流编排应用）。

覆盖接口：
- POST /chat-messages                    发送对话消息（streaming SSE / blocking）
- POST /chat-messages/{task_id}/stop     停止响应
- POST /files/upload                     上传文件（multipart/form-data）
- GET  /conversations                    会话列表
- DELETE /conversations/{id}             删除会话
- POST /conversations/{id}/name          会话重命名
- GET  /messages                         历史消息
- GET  /messages/{id}/suggested          下一步建议
- GET  /parameters /info /meta           应用信息（读取 App 定义的 inputs 变量）
"""
from __future__ import annotations

import json
import mimetypes
import os
import uuid
from typing import Any, Dict, Iterator, List, Optional

import requests

from .config import AppConfig

DOCUMENT_EXTS = {"txt", "md", "markdown", "mdx", "pdf", "html", "xlsx", "xls", "vtt",
                 "properties", "doc", "docx", "csv", "eml", "msg", "pptx", "ppt", "xml", "epub"}
IMAGE_EXTS = {"jpg", "jpeg", "png", "gif", "webp", "svg"}
AUDIO_EXTS = {"mp3", "m4a", "wav", "webm", "mpga"}
VIDEO_EXTS = {"mp4", "mov", "mpeg"}


class DifyAPIError(Exception):
    """Dify 接口错误。"""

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


class DifyClient:
    """轻量同步客户端；所有网络调用都应放到 QThread 中执行。"""

    def __init__(self, cfg: AppConfig):
        self.cfg = cfg

    # ---------------- 内部工具 ----------------
    @property
    def base(self) -> str:
        return self.cfg.api_base

    def _headers(self, json_body: bool = True,
                 extra: Optional[Dict[str, str]] = None) -> Dict[str, str]:
        if not self.cfg.api_key:
            raise DifyAPIError("未配置 API Key，请在「设置 → Dify 接口」中填写。",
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
            code = data.get("code")
            message = data.get("message") or data.get("msg") or ""
        except Exception:
            message = (resp.text or "")[:500]
        if not message:
            message = f"请求失败: HTTP {resp.status_code}"
        raise DifyAPIError(message, status=resp.status_code, code=code)

    def _get(self, path: str, params: Optional[Dict[str, Any]] = None) -> Any:
        resp = requests.get(self._url(path), headers=self._headers(json_body=False),
                            params=params or {}, timeout=self._timeout(),
                            verify=self.cfg.verify_ssl)
        self._raise_for_response(resp)
        return resp.json()

    def _post(self, path: str, body: Dict[str, Any]) -> Any:
        resp = requests.post(self._url(path), headers=self._headers(), json=body,
                             timeout=self._timeout(), verify=self.cfg.verify_ssl)
        self._raise_for_response(resp)
        return resp.json()

    def _delete(self, path: str, body: Optional[Dict[str, Any]] = None) -> Any:
        resp = requests.delete(self._url(path), headers=self._headers(), json=body or {},
                               timeout=self._timeout(), verify=self.cfg.verify_ssl)
        self._raise_for_response(resp)
        try:
            return resp.json()
        except Exception:
            return {"result": "success"}

    # ---------------- 对话消息 ----------------
    def build_payload(self, query: str, conversation_id: str = "",
                      inputs: Optional[Dict[str, Any]] = None,
                      files: Optional[List[Dict[str, Any]]] = None,
                      response_mode: Optional[str] = None) -> Dict[str, Any]:
        """按 Dify 文档组装 /chat-messages 请求体。"""
        merged: Dict[str, Any] = dict(self.cfg.inputs or {})
        merged.update(inputs or {})
        payload: Dict[str, Any] = {
            "query": query,
            "inputs": merged,
            "response_mode": response_mode or self.cfg.response_mode,
            "user": self.cfg.user,
            "conversation_id": conversation_id or "",
            "auto_generate_name": bool(self.cfg.auto_generate_name),
        }
        if files:
            payload["files"] = files
        if str(self.cfg.workflow_id or "").strip():
            payload["workflow_id"] = str(self.cfg.workflow_id).strip()
        if self.cfg.enable_trace_id:
            payload["trace_id"] = uuid.uuid4().hex
        return payload

    def chat_stream(self, payload: Dict[str, Any],
                    cancel_flag: Optional[List[bool]] = None,
                    state: Optional[Dict[str, Any]] = None) -> Iterator[Dict[str, Any]]:
        """流式对话，逐条 yield 解析后的 SSE 事件字典。

        cancel_flag: 单元素 list，置 True 时中断读取并调用 stop 接口。
        state:       可选 dict，写入 {"task_id": ...} 便于外部随时停止响应。
        """
        payload = dict(payload)
        payload["response_mode"] = "streaming"
        headers = self._headers(extra={"Accept": "text/event-stream"})
        resp = requests.post(self._url("chat-messages"), headers=headers, json=payload,
                             stream=True, timeout=self._timeout(), verify=self.cfg.verify_ssl)
        user = payload.get("user") or self.cfg.user
        try:
            self._raise_for_response(resp)
            resp.encoding = "utf-8"
            buffer: List[str] = []
            for raw in resp.iter_lines(decode_unicode=True):
                if cancel_flag is not None and cancel_flag[0]:
                    self._try_stop((state or {}).get("task_id"), user)
                    return
                if raw is None:
                    continue
                line = raw.strip("\r")
                if not line:
                    if buffer:
                        event = self._parse_data("".join(buffer))
                        buffer = []
                        if event is None:
                            continue
                        self._track_task_id(event, state)
                        yield event
                    continue
                if line.startswith(":"):        # SSE 注释/心跳
                    continue
                if line.startswith("data:"):
                    buffer.append(line[5:].lstrip())
                # event:/id:/retry: 行无额外价值，忽略
            if buffer:
                event = self._parse_data("".join(buffer))
                if event:
                    self._track_task_id(event, state)
                    yield event
        finally:
            try:
                resp.close()
            except Exception:
                pass

    @staticmethod
    def _track_task_id(event: Dict[str, Any], state: Optional[Dict[str, Any]]) -> None:
        if state is None:
            return
        if event.get("task_id"):
            state["task_id"] = event["task_id"]
        if event.get("conversation_id"):
            state["conversation_id"] = event["conversation_id"]

    @staticmethod
    def _parse_data(data: str) -> Optional[Dict[str, Any]]:
        data = data.strip()
        if not data or data == "[DONE]":
            return None
        try:
            obj = json.loads(data)
        except json.JSONDecodeError:
            return {"event": "raw", "raw": data}
        return obj if isinstance(obj, dict) else {"event": "raw", "raw": data}

    def chat_blocking(self, payload: Dict[str, Any],
                      state: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        payload = dict(payload)
        payload["response_mode"] = "blocking"
        result = self._post("chat-messages", payload)
        if state is not None:
            state["task_id"] = result.get("task_id")
            state["conversation_id"] = result.get("conversation_id")
        return result

    def stop(self, task_id: str, user: Optional[str] = None) -> Any:
        if not task_id:
            return {"result": "skipped"}
        return self._post(f"chat-messages/{task_id}/stop", {"user": user or self.cfg.user})

    def _try_stop(self, task_id: Optional[str], user: str) -> None:
        if not task_id:
            return
        try:
            self.stop(task_id, user)
        except Exception as exc:
            print(f"[dify] stop 调用失败: {exc}")

    # ---------------- 文件 ----------------
    def upload_file(self, path: str, user: Optional[str] = None) -> Dict[str, Any]:
        """POST /files/upload（multipart/form-data），返回 id/name/size/extension/... """
        if not os.path.exists(path):
            raise DifyAPIError(f"文件不存在: {path}", code="file_not_found")
        mime = mimetypes.guess_type(path)[0] or "application/octet-stream"
        with open(path, "rb") as fp:
            resp = requests.post(
                self._url("files/upload"),
                headers=self._headers(json_body=False),
                files={"file": (os.path.basename(path), fp, mime)},
                data={"user": user or self.cfg.user},
                timeout=self._timeout(), verify=self.cfg.verify_ssl)
        self._raise_for_response(resp)
        return resp.json()

    @staticmethod
    def guess_file_type(path: str) -> str:
        ext = os.path.splitext(path)[1].lower().lstrip(".")
        if ext in IMAGE_EXTS:
            return "image"
        if ext in AUDIO_EXTS:
            return "audio"
        if ext in VIDEO_EXTS:
            return "video"
        if ext in DOCUMENT_EXTS:
            return "document"
        return "custom"

    @staticmethod
    def make_local_file_ref(path: str, upload_file_id: str) -> Dict[str, Any]:
        """构造 /chat-messages 中 files 数组的本地文件元素。"""
        return {"type": DifyClient.guess_file_type(path),
                "transfer_method": "local_file",
                "upload_file_id": upload_file_id}

    # ---------------- 会话 ----------------
    def conversations(self, last_id: str = "", limit: int = 50,
                      sort_by: str = "-updated_at") -> Dict[str, Any]:
        params = {"user": self.cfg.user, "last_id": last_id,
                  "limit": min(max(int(limit), 1), 100), "sort_by": sort_by}
        return self._get("conversations", params)

    def delete_conversation(self, conversation_id: str, user: Optional[str] = None) -> Any:
        return self._delete(f"conversations/{conversation_id}",
                            {"user": user or self.cfg.user})

    def rename_conversation(self, conversation_id: str, name: str,
                            auto_generate: bool = False,
                            user: Optional[str] = None) -> Any:
        return self._post(f"conversations/{conversation_id}/name", {
            "name": name, "auto_generate": auto_generate,
            "user": user or self.cfg.user})

    def messages(self, conversation_id: str, first_id: str = "",
                 limit: int = 50) -> Dict[str, Any]:
        params = {"user": self.cfg.user, "conversation_id": conversation_id,
                  "first_id": first_id, "limit": min(max(int(limit), 1), 100)}
        return self._get("messages", params)

    def suggested(self, message_id: str) -> Dict[str, Any]:
        return self._get(f"messages/{message_id}/suggested", {"user": self.cfg.user})

    def message_files(self, message_id: str) -> List[Dict[str, Any]]:
        return self._get("files", {"user": self.cfg.user, "message_id": message_id})

    # ---------------- 应用信息 ----------------
    def parameters(self) -> Dict[str, Any]:
        """开场白、建议问题、变量表单(user_input_form)与文件上传配置。"""
        return self._get("parameters")

    def info(self) -> Dict[str, Any]:
        return self._get("info")

    def meta(self, tool_icons: Optional[List[str]] = None) -> Dict[str, Any]:
        return self._get("meta", {"tool_icons": ",".join(tool_icons or [])})

