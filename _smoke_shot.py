"""Render the main window offscreen for visual theme checks."""
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QStandardPaths
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

QStandardPaths.setTestModeEnabled(True)
app = QApplication(sys.argv)

from harness.config import AppConfig, HistoryStore      # noqa: E402
from harness.ui import theme as T                       # noqa: E402
from harness.ui.main_window import MainWindow           # noqa: E402

cfg = AppConfig()
cfg.api_key = ""
cfg.save()
history = HistoryStore(cfg.history_path)
for cid in ("shot-a", "shot-b", "shot-c"):
    history.remove(cid)
history.append("shot-a", "user", "检查本机 Python 版本")
history.append("shot-a", "assistant", "Python 3.12.16")
history.append("shot-b", "user", "整理当前 Git 状态并总结未提交改动")
history.append("shot-b", "assistant", "工作区干净")
history.append("shot-c", "user", "生成一份周报草稿")
history.append("shot-c", "assistant", "好的，以下是周报草稿。")

win = MainWindow()
win.resize(1240, 820)
win.show()
QTest.qWait(300)
app.processEvents()

for theme, accent in (("light", "blue"), ("dark", "orange")):
    T.theme_manager().set_theme(theme=theme, accent=accent)
    T.theme_manager().apply()
    win._on_theme_changed()
    QTest.qWait(200)
    app.processEvents()
    path = os.path.abspath(f"_smoke_{theme}_{accent}.png")
    win.grab().save(path)
    print("SHOT", path)

win.close()
print("SHOT_OK")