"""QThread 工作线程：聊天流式请求 / 文件上传 / 通用 API 调用。"""
from __future__ import annotations

import traceback
from typing import Any, Callable, Dict, List, Optional

from PySide6.QtCore import QObject, Signal

from .config import AppConfig
from .dify_client import DifyAPIError, DifyClient
from .openai_client import OpenAIAPIError, OpenAIClient


class ChatWorker(QObject):
    """执行对话请求（Dify /chat-messages 或 OpenAI /chat/completions），
    把每个流式事件通过 sig_event 抛给 UI 线程。"""

    sig_event = Signal(dict)
    sig_error = Signal(str, str)      # message, code
    sig_done = Signal(dict)           # state: provider/task_id/conversation_id/answer

    def __init__(self, cfg: AppConfig, payload: Dict[str, Any], parent: Optional[QObject] = None):
        super().__init__(parent)
        self.cfg = cfg
        self.payload = payload
        self.provider = str(payload.get("provider") or cfg.provider or "dify").lower()
        self.client = (OpenAIClient(cfg) if self.provider == "openai"
                       else DifyClient(cfg))
        self._cancel: List[bool] = [False]
        self.state: Dict[str, Any] = {}
        self.answer_parts: List[str] = []

    def request_cancel(self) -> None:
        """请求中断：Dify 走 /chat-messages/{task_id}/stop；OpenAI 直接断开流。"""
        self._cancel[0] = True
        if self.provider == "openai":
            return
        try:
            self.client.stop(str(self.state.get("task_id") or ""), self.cfg.user)
        except Exception as exc:
            print(f"[worker] stop 失败: {exc}")

    def run(self) -> None:  # noqa: C901 - 事件分派
        mode = (self.payload.get("response_mode") or "streaming").lower()
        cid = str(self.payload.get("conversation_id")
                  or self.cfg.last_conversation_id or "")
        if cid:
            self.state["conversation_id"] = cid
        try:
            if self.provider == "openai":
                self._run_openai()
            elif mode == "blocking":
                result = self.client.chat_blocking(self.payload, state=self.state)
                answer = str(result.get("answer") or "")
                self.answer_parts.append(answer)
                self.sig_event.emit({
                    "event": "message",
                    "task_id": result.get("task_id"),
                    "message_id": result.get("message_id") or result.get("id"),
                    "conversation_id": result.get("conversation_id"),
                    "answer": answer,
                    "created_at": result.get("created_at"),
                })
                end_event = {
                    "event": "message_end",
                    "task_id": result.get("task_id"),
                    "message_id": result.get("message_id") or result.get("id"),
                    "conversation_id": result.get("conversation_id"),
                    "metadata": result.get("metadata") or {},
                }
                self.sig_event.emit(end_event)
            else:
                for event in self.client.chat_stream(self.payload, self._cancel, self.state):
                    etype = event.get("event")
                    if etype == "message":
                        chunk = event.get("answer")
                        if isinstance(chunk, str):
                            self.answer_parts.append(chunk)
                    elif etype == "message_replace":
                        # 内容审查替换：直接替换此前所有回复文本
                        self.answer_parts = [str(event.get("answer") or "")]
                    self.sig_event.emit(event)
            if self._cancel[0]:
                self.sig_event.emit({"event": "harness_cancelled"})
        except (DifyAPIError, OpenAIAPIError) as exc:
            self.sig_error.emit(str(exc.message), str(exc.code or exc.status or "api_error"))
        except Exception as exc:  # 网络异常等
            traceback.print_exc()
            self.sig_error.emit(f"{type(exc).__name__}: {exc}", type(exc).__name__)
        finally:
            self.sig_done.emit({
                "provider": self.provider,
                "task_id": self.state.get("task_id", ""),
                "conversation_id": self.state.get("conversation_id")
                or self.payload.get("conversation_id", ""),
                "answer": "".join(self.answer_parts),
                "cancelled": bool(self._cancel[0]),
            })

    def _run_openai(self) -> None:
        """OpenAI 兼容模式：组装 /chat/completions 并消费归一化事件。"""
        messages = list(self.payload.get("messages") or [])
        model = str(self.payload.get("model") or self.cfg.model or "").strip()
        if not model:
            raise OpenAIAPIError("未配置模型名称，请在「设置 → 接口 → OpenAI 兼容模式」中填写 Model。",
                                 code="no_model")
        for event in self.client.chat_stream(messages, model, self._cancel, self.state):
            etype = event.get("event")
            if etype == "message":
                chunk = event.get("answer")
                if isinstance(chunk, str):
                    self.answer_parts.append(chunk)
            elif etype == "message_replace":
                self.answer_parts = [str(event.get("answer") or "")]
            self.sig_event.emit(event)


class UploadWorker(QObject):
    """POST /files/upload。"""

    sig_done = Signal(dict)
    sig_error = Signal(str)

    def __init__(self, cfg: AppConfig, paths: List[str], parent: Optional[QObject] = None):
        super().__init__(parent)
        self.cfg = cfg
        self.paths = list(paths)
        self.client = DifyClient(cfg)

    def run(self) -> None:
        results: List[Dict[str, Any]] = []
        for path in self.paths:
            try:
                data = self.client.upload_file(path)
                data["_local_path"] = path
                results.append(data)
            except Exception as exc:
                self.sig_error.emit(f"{path}: {exc}")
        self.sig_done.emit({"files": results})


class ApiWorker(QObject):
    """通用一次性 API 调用（会话列表 / 历史消息 / parameters 等）。"""

    sig_done = Signal(object)
    sig_error = Signal(str)

    def __init__(self, func: Callable[..., Any], *args: Any, **kwargs: Any):
        super().__init__()
        self.func = func
        self.args = args
        self.kwargs = kwargs

    def run(self) -> None:
        try:
            self.sig_done.emit(self.func(*self.args, **self.kwargs))
        except (DifyAPIError, OpenAIAPIError) as exc:
            self.sig_error.emit(str(exc))
        except Exception as exc:
            self.sig_error.emit(f"{type(exc).__name__}: {exc}")
