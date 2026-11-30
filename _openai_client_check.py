"""OpenAI 兼容模式自检脚本：本地 mock SSE 服务器 + MainWindow 端到端集成。

用法：
    python -X utf8 _openai_client_check.py

覆盖内容：
1. OpenAIClient.make_messages  历史转换（跳过 tool 角色、空内容）
2. OpenAIClient.models()       GET /models 连接测试
3. chat_stream                 SSE 事件归一化（reasoning 不进入正文、
                               增量 message、结束 message_end 带 usage）
4. cancel_flag                 取消短路
5. MainWindow 集成             openai 模式 send_message 全链路
                               （气泡渲染 / 历史落库 / 会话标题生成）
"""
import io
import os
import sys
import threading
import time
import traceback

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import json
import http.server
from typing import Any, Dict, List

MODEL = "mock-model"
BASE_HOST = "127.0.0.1"


class MockHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"

    def log_message(self, *args: Any) -> None:
        pass

    def _json(self, data: Any, status: int = 200) -> None:
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        if self.path.startswith("/models"):
            self._json({"object": "list", "data": [{"id": MODEL}, {"id": "other-model"}]})
        else:
            self._json({"error": {"message": "not found"}}, status=404)

    def do_POST(self) -> None:
        if not self.path.startswith("/chat/completions"):
            self._json({"error": {"message": "not found"}}, status=404)
            return
        length = int(self.headers.get("Content-Length") or 0)
        self.rfile.read(length)
        hold = "hold" in self.path
        chunks = [
            {"id": "chatcmpl-1", "object": "chat.completion.chunk", "model": MODEL,
             "choices": [{"index": 0, "delta": {"role": "assistant"}, "finish_reason": None}]},
            {"id": "chatcmpl-1", "object": "chat.completion.chunk", "model": MODEL,
             "choices": [{"index": 0, "delta": {"reasoning_content": "偷偷思考 "},
                          "finish_reason": None}]},
            {"id": "chatcmpl-1", "object": "chat.completion.chunk", "model": MODEL,
             "choices": [{"index": 0, "delta": {"content": "你好，"}, "finish_reason": None}]},
            {"id": "chatcmpl-1", "object": "chat.completion.chunk", "model": MODEL,
             "choices": [{"index": 0, "delta": {"content": "本地测试回复"},
                          "finish_reason": None}]},
            {"id": "chatcmpl-1", "object": "chat.completion.chunk", "model": MODEL,
             "choices": [{"index": 0, "delta": {},
                          "finish_reason": "stop"}],
             "usage": {"prompt_tokens": 10, "completion_tokens": 6, "total_tokens": 16}},
        ]
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        if hold:
            time.sleep(0.6)
        for i, chunk in enumerate(chunks):
            self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode("utf-8"))
            self.wfile.flush()
            time.sleep(0.04)
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()


def start_server() -> "http.server.HTTPServer":
    srv = http.server.HTTPServer((BASE_HOST, 0), MockHandler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


CHECKS: List[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    bullet = "PASS" if cond else "FAIL"
    CHECKS.append(f"{bullet}  {name}" + (f"  -- {detail}" if detail else ""))
    print(f"{bullet}  {name}" + (f"  -- {detail}" if detail else ""))


def make_cfg(port: int, **over: Any) -> Any:
    from harness.config import AppConfig
    cfg = AppConfig()
    cfg.provider = "openai"
    cfg.api_key = "sk-mock-test-key-abcdef123456"
    cfg.openai_base_url = f"http://{BASE_HOST}:{port}"
    cfg.model = MODEL
    for key, value in over.items():
        setattr(cfg, key, value)
    return cfg


def unit_tests(port: int) -> None:
    from harness.openai_client import OpenAIClient

    # 1) make_messages 过滤
    history = [
        {"role": "user", "content": "第一问"},
        {"role": "assistant", "content": "第一答"},
        {"role": "tool", "content": "命令执行结果(应被跳过)"},
        {"role": "user", "content": ""},
        {"role": "system", "content": "系统说明"},
    ]
    msgs = OpenAIClient.make_messages(history)
    check("make_messages 跳过 tool/空内容",
          msgs == [{"role": "user", "content": "第一问"},
                   {"role": "assistant", "content": "第一答"},
                   {"role": "system", "content": "系统说明"}],
          repr(msgs))

    # 2) models()
    client = OpenAIClient(make_cfg(port))
    try:
        data = client.models()
        ids = [m.get("id") for m in data.get("data", [])]
        check("models() 返回 mock 模型列表", MODEL in ids,
              f"data={ids!r}" if MODEL not in ids else "")
    except Exception as exc:
        check("models() 无异常", False, f"{type(exc).__name__}: {exc}")

    # 3) chat_stream 归一化
    state: Dict[str, Any] = {}
    events: List[Dict[str, Any]] = list(
        client.chat_stream([{"role": "user", "content": "hi"}], MODEL, state=state))
    answers = [str(e.get("answer") or "") for e in events if e.get("event") == "message"]
    answer = "".join(answers)
    ends = [e for e in events if e.get("event") == "message_end"]
    check("chat_stream 产出增量 message 事件", answer == "你好，本地测试回复", repr(answer))
    check("reasoning_content 不进入正文",
          "思考" not in answer and state.get("reasoning", "") == "偷偷思考 ",
          f"reasoning={state.get('reasoning')!r}")
    check("chat_stream 末尾 message_end + usage",
          len(ends) == 1 and ends[0].get("metadata", {}).get("usage", {}).get("total_tokens") == 16,
          repr(ends))

    # 4) cancel 短路（stream 中途取消，不产出 message_end）
    cancel: List[bool] = [False]
    got: List[Dict[str, Any]] = []
    client2 = OpenAIClient(make_cfg(port))

    def consumer() -> None:
        got.extend(client2.chat_stream(
            [{"role": "user", "content": "hi"}], MODEL, cancel_flag=cancel,
            state={"conversation_id": "openai_cancel_test"}))

    t = threading.Thread(target=consumer, daemon=True)
    t.start()
    time.sleep(0.15)
    cancel[0] = True
    t.join(timeout=6)
    check("cancel 后 chat_stream 退出且无 message_end",
          not t.is_alive() and all(e.get("event") != "message_end" for e in got),
          f"cancel_exited={not t.is_alive()} got={[e.get('event') for e in got]}")


def integration_test(port: int) -> None:
    """MainWindow + mock server 端到端（openai 模式）。"""
    from harness.config import APP_NAME, ORG_NAME
    from PySide6.QtWidgets import QApplication

    QApplication.setOrganizationName(ORG_NAME)
    QApplication.setApplicationName(APP_NAME)
    app = QApplication.instance() or QApplication(sys.argv)

    from harness.ui.main_window import MainWindow
    w = MainWindow()
    # _startup 通过 QTimer.singleShot(60, ...) 延迟触发；先冲刷事件循环，
    # 让它在 conversation_id 仍为空、api_key 尚未设置时完成（仅弹欢迎语）。
    # 否则流处理中途触发 _startup 会 clear_view 清掉正在渲染的助手气泡。
    deadline = time.time() + 2
    while time.time() < deadline:
        app.processEvents()
        time.sleep(0.015)

    w.cfg.provider = "openai"
    w.cfg.api_key = "sk-mock-test-key-abcdef123456"
    w.cfg.openai_base_url = f"http://{BASE_HOST}:{port}"
    w.cfg.model = MODEL
    w.cfg.prepend_system_prompt = False     # 协议前缀走 system；关闭以精简断言
    w.cfg.auto_feedback = True
    w.send_message("测试一下")

    deadline = time.time() + 20
    while w.chat_worker is not None and time.time() < deadline:
        app.processEvents()
        time.sleep(0.02)
    app.processEvents()
    time.sleep(0.1)

    cid = w.conversation_id
    for i in range(w.chat_layout.count()):
        widget = w.chat_layout.itemAt(i).widget()
        if widget is None or widget is w.empty_state:
            continue
        role = getattr(widget, "role", None)
        print(f"[bubble] {role} | {str(getattr(widget, 'text', lambda: '')())[:40]!r}")
    bubble_text = (w.assistant_bubble.text() if w.assistant_bubble is not None else "")
    print(f"[debug] answer_text={w.answer_text!r} cid={cid!r}")
    check("集成: 生成局部会话 ID", str(cid).startswith("openai_"), repr(cid))
    check("集成: 助手气泡渲染完成", bubble_text == "你好，本地测试回复", repr(bubble_text))
    history = w.history.messages(cid) if cid else []
    roles = [m.get("role") for m in history]
    check("集成: 历史落库 user+assistant",
          roles == ["user", "assistant"], repr(roles))
    title = next((e.get("title") for e in w.history.conversations()
                  if e.get("id") == cid), "")
    check("集成: 标题由首条用户消息生成",
          title and title != "新会话", repr(title)[:60])

    # 第二轮：payload 应携带完整历史且不含 tool 角色
    payload = w._build_openai_payload("再问一轮")
    payload_msgs = payload.get("messages", [])
    roles2 = [m.get("role") for m in payload_msgs]
    check("集成: 第二轮 payload 不含 tool", "tool" not in roles2, repr(roles2))
    check("集成: 第二轮携带上一轮助手回复",
          len(roles2) >= 2 and roles2[-2] == "assistant", repr(roles2))

    w.close()
    app.processEvents()


def backup_and_restore() -> Dict[str, str]:
    """暂存真实 config/history，结束后恢复，避免测试污染用户数据。"""
    import shutil
    from harness.config import AppConfig
    probe = AppConfig()
    paths = {"config": probe.config_path, "history": probe.history_path}
    stash: Dict[str, str] = {}
    for key, path in paths.items():
        if os.path.exists(path):
            tmp = path + ".check_bak"
            shutil.copy2(path, tmp)
            os.remove(path)
            stash[key] = tmp
    return stash


def restore_backups(stash: Dict[str, str]) -> None:
    import shutil
    from harness.config import AppConfig
    probe = AppConfig()
    paths = {"config": probe.config_path, "history": probe.history_path}
    for key, tmp in stash.items():
        if tmp and os.path.exists(tmp):
            shutil.move(tmp, paths[key])


def main() -> int:
    # 与真实应用（main.py）保持一致：QApplication 的组织/应用名会追加到
    # AppConfigLocation（Qt 行为），config._config_dir 又拼接一次，因此真实
    # 配置文件位于 {LOCALAPPDATA}/OpenDesktopHarness/Open Desktop Harness/OpenDesktopHarness/
    # Open Desktop Harness/ 下。必须先设置名字再计算路径，否则 backup/restore
    # 会操作外层目录，导致备份/恢复失效、测试数据残留。
    from harness.config import APP_NAME, ORG_NAME
    from PySide6.QtWidgets import QApplication

    QApplication.setOrganizationName(ORG_NAME)
    QApplication.setApplicationName(APP_NAME)
    app = QApplication.instance() or QApplication(sys.argv)
    app.setApplicationDisplayName(APP_NAME)

    stash = backup_and_restore()
    srv = start_server()
    port = srv.server_address[1]
    print(f"[mock] 服务器 http://{BASE_HOST}:{port}")
    try:
        unit_tests(port)
        integration_test(port)
    finally:
        srv.shutdown()
        restore_backups(stash)
        # 运行前不存在真实配置时（stash 为空），删除本次测试写入的文件，防止残留；
        # 存在则 restore 已把原始文件移回。
        from harness.config import AppConfig as _AppConfig
        probe = _AppConfig()
        for key, path in (("config", probe.config_path), ("history", probe.history_path)):
            if key not in stash and os.path.exists(path):
                try:
                    os.remove(path)
                except OSError:
                    pass
    failures = [c for c in CHECKS if c.startswith("FAIL")]
    print(f"\n共 {len(CHECKS)} 项，通过 {len(CHECKS) - len(failures)} 项。")
    if failures:
        print("FAIL 项：")
        for f in failures:
            print("  " + f)
        return 1
    print("OPENAI CLIENT CHECK DONE")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception:
        traceback.print_exc()
        raise SystemExit(1)