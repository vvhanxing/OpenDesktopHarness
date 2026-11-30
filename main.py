"""Open Desktop Harness 应用入口。

运行：
    python main.py
"""
from __future__ import annotations

import sys

from PySide6.QtWidgets import QApplication

from harness.config import APP_NAME, ORG_NAME
from harness.ui.main_window import MainWindow


def main() -> int:
    QApplication.setOrganizationName(ORG_NAME)
    QApplication.setApplicationName(APP_NAME)
    app = QApplication(sys.argv)
    app.setApplicationDisplayName(APP_NAME)

    window = MainWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
