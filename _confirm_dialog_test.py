"""回归校验：超长 Python 脚本的确认弹窗不再撑出屏幕。

覆盖点：
1. 4000 行脚本时对话框高度不超过屏幕可用高度的 80%；
2. “允许执行 / 取消”按钮真实可见且位于对话框内；
3. 代码区出现纵向滚动条，脚本内容完整保留；
4. 默认按钮是“取消”，回车 / Esc 都不会误执行；
5. 点击“允许执行”返回 Accepted，复制按钮能取到完整脚本；
6. MainWindow._ask_confirm 把脚本交给新对话框且尊重用户选择。
"""
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QStandardPaths, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog

QStandardPaths.setTestModeEnabled(True)

app = QApplication(sys.argv)

from harness.command_parser import CommandSpec                     # noqa: E402
from harness.ui import main_window as mw                           # noqa: E402
from harness.ui.confirm_dialog import (ConfirmCommandDialog,        # noqa: E402
                                       _available_size)

LONG_SCRIPT = "\n".join(f"print('step {i}', {i})" for i in range(4000))


def _make(code: str = LONG_SCRIPT) -> ConfirmCommandDialog:
    dlg = ConfirmCommandDialog(
        None, title="确认执行 Python 沙箱脚本",
        header="模型请求在隔离的 Python 沙箱中执行脚本（测试）：",
        code=code, meta="沙箱目录: C:\\tmp\\run\n超时: 60s", caption="脚本内容")
    dlg.show()
    QTest.qWait(60)
    app.processEvents()
    return dlg


# ---- 1/2/3：尺寸与可见性 ----
dlg = _make()
avail_w, avail_h = _available_size(None)
assert dlg.height() <= int(avail_h * 0.8), (dlg.height(), avail_h)
assert dlg.width() <= max(560, min(900, avail_w - 120)), dlg.width()

assert dlg.yes_btn.isVisible() and dlg.no_btn.isVisible(), "确认按钮不可见"
bottom = dlg.no_btn.mapTo(dlg, dlg.no_btn.rect().bottomRight())
assert 0 <= bottom.y() <= dlg.height(), (bottom.y(), dlg.height())
assert dlg.code_view.verticalScrollBar().maximum() > 0, "长脚本应可滚动"
assert dlg.code_view.toPlainText() == LONG_SCRIPT

# ---- 4：默认按钮是取消，回车 / Esc 都等于取消 ----
assert dlg.no_btn.text() == "取消" and dlg.yes_btn.text() == "允许执行"
assert dlg.no_btn.isDefault() and not dlg.yes_btn.isDefault()

QTest.keyClick(dlg, Qt.Key_Return)
app.processEvents()
assert not dlg.isVisible() and dlg.result() == QDialog.DialogCode.Rejected

esc = _make("print('hi')")
QTest.keyClick(esc, Qt.Key_Escape)
app.processEvents()
assert not esc.isVisible() and esc.result() == QDialog.DialogCode.Rejected

# ---- 5：允许执行 + 复制 ----
ok = _make("print('hi')")
ok.yes_btn.click()
app.processEvents()
assert ok.result() == QDialog.DialogCode.Accepted

copier = _make()
copier.copy_btn.click()
app.processEvents()
assert QApplication.clipboard().text() == LONG_SCRIPT, "复制脚本失败"

# ---- 6：主窗口接线 ----
captured = {}


def fake_confirm(parent, **kwargs):
    captured["parent"] = parent
    captured.update(kwargs)
    return True


orig_confirm = mw.confirm_command
mw.confirm_command = fake_confirm
try:
    win = mw.MainWindow()
    spec = CommandSpec(command=LONG_SCRIPT, kind="python", reason="回归测试",
                       timeout=60)
    allowed = win._ask_confirm(spec, "需要确认")
finally:
    mw.confirm_command = orig_confirm

assert allowed is True
assert captured["parent"] is win
assert captured["title"] == "确认执行 Python 沙箱脚本"
assert captured["code"] == LONG_SCRIPT
assert captured["caption"] == "脚本内容"
assert "沙箱目录" in captured["meta"] and "超时: 60s" in captured["meta"]
assert "说明: 回归测试" in captured["meta"]

win.close()
print("PASS height=", dlg.height(), "avail_h=", avail_h)