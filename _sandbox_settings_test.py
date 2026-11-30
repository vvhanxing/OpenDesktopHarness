"""校验设置对话框的「Python 沙箱」页可构建并保存。"""
import os
import sys
import tempfile

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QStandardPaths
from PySide6.QtWidgets import QApplication

QStandardPaths.setTestModeEnabled(True)

app = QApplication(sys.argv)

from harness.config import AppConfig                     # noqa: E402
from harness.ui.settings_dialog import SettingsDialog    # noqa: E402

cfg = AppConfig()
cfg.sandbox_root = ""
dialog = SettingsDialog(cfg)
titles = [dialog.tabs.tabText(i) for i in range(dialog.tabs.count())]
print("tabs:", titles)
assert "Python 沙箱" in titles
print("info:\n" + dialog.sandbox_info.toPlainText())
assert dialog.sandbox_python.text() == cfg.sandbox_python
assert dialog.sandbox_keep_runs.value() == cfg.sandbox_keep_runs

# 界面改动应写回配置
dialog.sandbox_enabled.setChecked(not cfg.sandbox_enabled)
dialog.sandbox_allow_network.setChecked(True)
dialog.sandbox_keep_runs.setValue(7)
dialog.sandbox_root.setText(os.path.join(tempfile.gettempdir(), "harness-sb-ui"))
snap = dialog._sandbox_cfg()
assert snap.sandbox_enabled is (not cfg.sandbox_enabled)
assert snap.sandbox_allow_network is True
assert snap.sandbox_keep_runs == 7
print("snapshot root:", snap.sandbox_root)
dialog.sandbox_info.setPlainText("")   # 防止后续断言受诊断信息影响
dialog._refresh_sandbox_info()
assert "沙箱根目录" in dialog.sandbox_info.toPlainText()
print("PASS")