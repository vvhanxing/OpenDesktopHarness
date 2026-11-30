"""端到端校验：模型回答中的 python 脚本 → 解析 → 执行器 → 沙箱。"""
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QStandardPaths
from PySide6.QtWidgets import QApplication
from PySide6.QtTest import QTest

QStandardPaths.setTestModeEnabled(True)

app = QApplication(sys.argv)

from harness.ui.main_window import MainWindow            # noqa: E402

ANSWER = """我需要在沙箱里算一下：
```harness
{"language": "python", "script": "import os\\nprint('sum', 1 + 1)\\nprint('cwd', os.getcwd())\\nprint('sandbox', os.environ['HARNESS_SANDBOX_DIR'])", "reason": "端到端校验", "timeout": 60}
```
"""

win = MainWindow()
win.cfg.sandbox_enabled = True
win.cfg.sandbox_extract_python_fenced = True
win.cfg.auto_execute = True
win.cfg.auto_feedback = False
win.conversation_id = ""

results = []
win.executor.sig_finished.connect(lambda r: results.append(r))
win._after_answer(ANSWER)

for _ in range(200):
    QTest.qWait(50)
    if results:
        break

assert results, "执行器没有返回结果"
result = results[0]
print("status:", result.get("status"), "exit:", result.get("exit_code"))
print("kind:", result.get("kind"), "language:", result.get("language"))
print("sandbox_dir:", result.get("sandbox_dir"))
print("program:", result.get("program"), result.get("interpreter_source"))
print("stdout:\n" + str(result.get("stdout")))
print("stderr:\n" + str(result.get("stderr")))
assert result.get("status") == "succeeded"
assert "sum 2" in result.get("stdout", "")
assert str(result.get("sandbox_dir") or "") in str(result.get("stdout") or "")
assert win.executor.busy is False
print("PASS")