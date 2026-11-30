"""Headless smoke test for the rewritten conversation sidebar."""
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QStandardPaths
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMessageBox

QStandardPaths.setTestModeEnabled(True)

app = QApplication(sys.argv)

from harness.config import AppConfig, HistoryStore      # noqa: E402
from harness.ui import theme as T                       # noqa: E402
from harness.ui.chat_bubble import MessageBubble        # noqa: E402
from harness.ui.main_window import MainWindow           # noqa: E402

cfg = AppConfig()
cfg.api_key = ""
cfg.save()
history = HistoryStore(cfg.history_path)
for cid in ("smoke-a", "smoke-b"):
    history.remove(cid)
history.append("smoke-a", "user", "检查本机 Python 版本")
history.append("smoke-a", "assistant", "Python 3.12.16")
history.append("smoke-b", "user", "整理当前 Git 状态")
history.append("smoke-b", "assistant", "工作区干净")

win = MainWindow()
win.load_conversations()
QTest.qWait(150)          # 等待延迟启动（欢迎气泡 / 首次加载）完成
app.processEvents()

assert {"smoke-a", "smoke-b"} <= set(win._conv_rows), win._conv_rows.keys()

win.search_edit.setText("smoke-a")
app.processEvents()
assert set(win._conv_rows) == {"smoke-a"}, win._conv_rows.keys()
win.search_edit.setText("")
app.processEvents()

welcome = [b.text() for b in win.findChildren(MessageBubble)]
assert len(welcome) == 1 and "欢迎使用" in welcome[0], welcome

win._conv_rows["smoke-a"].clicked.emit("smoke-a")
app.processEvents()
assert win.conversation_id == "smoke-a"
assert win.loaded_conversation_id == "smoke-a"
assert not win.empty_state.isVisible()
all_texts = [b.text() for b in win.findChildren(MessageBubble)]
texts = [b.text() for b in win.findChildren(MessageBubble) if b.isVisible()]
assert any("检查本机 Python 版本" in t for t in all_texts), all_texts
assert len(all_texts) == 2, all_texts
assert win.chat_title.text() == "检查本机 Python 版本"

print("ALL", all_texts)
print("VISIBLE", texts)

win.new_conversation()
app.processEvents()
assert win.conversation_id == ""
assert win.conv_list.currentItem() is None

old_theme = win.cfg.ui_theme
win._toggle_theme()
app.processEvents()
assert win.cfg.ui_theme != old_theme
assert T.theme_manager().theme == win.cfg.ui_theme
win._toggle_theme()
app.processEvents()

orig_question = QMessageBox.question
QMessageBox.question = staticmethod(
    lambda *a, **k: QMessageBox.StandardButton.Yes)
try:
    win.delete_conversation("smoke-b")
    app.processEvents()
finally:
    QMessageBox.question = orig_question
assert "smoke-b" not in win._conv_rows, win._conv_rows.keys()
assert HistoryStore(cfg.history_path).messages("smoke-b") == []

win.close()
print("SMOKE_OK rows=", len(win._conv_rows), "bubbles=", len(all_texts))

# 重启恢复：无 Key 时也应从本地缓存打开上次会话
cfg.last_conversation_id = "smoke-a"
cfg.save()
win2 = MainWindow()
QTest.qWait(150)
app.processEvents()
assert win2.conversation_id == "smoke-a", win2.conversation_id
assert win2.loaded_conversation_id == "smoke-a"
restored = [b.text() for b in win2.findChildren(MessageBubble)]
assert len(restored) == 2, restored
assert win2.chat_title.text() == "检查本机 Python 版本"
win2.close()
print("RESTORE_OK")