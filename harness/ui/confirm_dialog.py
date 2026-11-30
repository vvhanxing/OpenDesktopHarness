"""确认执行本地命令 / Python 沙箱脚本的对话框。

QMessageBox 的尺寸会随正文长度自适应，超长脚本会把窗口撑得比屏幕还高，
底部的「是/否」按钮因此跑到屏幕外，用户无法确认。这里改成：

* 头部说明 + 可滚动、等宽字体的代码区 + 元信息；
* 对话框高度上限 = 屏幕可用高度的 80%，代码区高度按行数计算并封顶；
* 按钮放进 QDialogButtonBox，始终固定在对话框底部可见区域；
* 附带「复制脚本」按钮，方便用户把长脚本取出来自行审阅。
"""
from __future__ import annotations

from typing import Optional, Tuple

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QFont, QGuiApplication
from PySide6.QtWidgets import (QDialog, QDialogButtonBox, QHBoxLayout,
                               QLabel, QPlainTextEdit, QPushButton,
                               QVBoxLayout, QWidget)

from . import theme as T

MIN_CODE_HEIGHT = 120          # 代码区最小高度（约 5 行）
MAX_CODE_HEIGHT = 420          # 代码区最大高度
MIN_DIALOG_WIDTH = 560
MAX_DIALOG_WIDTH = 900


def _available_size(parent: Optional[QWidget]) -> Tuple[int, int]:
    """返回父窗口所在屏幕的可用宽高（像素），拿不到时退化为 900x720。"""
    screen = None
    if parent is not None:
        handle = parent.windowHandle()
        if handle is not None:
            screen = handle.screen()
        if screen is None:
            screen = parent.screen()
    if screen is None:
        screen = QGuiApplication.primaryScreen()
    if screen is None:
        return 900, 720
    geo = screen.availableGeometry()
    return max(geo.width(), 480), max(geo.height(), 360)


class ConfirmCommandDialog(QDialog):
    """展示待执行脚本/命令并请求确认。exec() == Accepted 表示允许执行。"""

    def __init__(self, parent: Optional[QWidget] = None, *, title: str,
                 header: str, code: str, meta: str = "",
                 caption: str = "脚本内容",
                 question: str = "是否允许执行？"):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setModal(True)
        self.setSizeGripEnabled(True)

        avail_w, avail_h = _available_size(parent)
        max_w = max(MIN_DIALOG_WIDTH, min(MAX_DIALOG_WIDTH, avail_w - 120))
        max_h = max(360, int(avail_h * 0.80))
        self.setMaximumSize(max_w, max_h)

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 14)
        root.setSpacing(10)

        head = QLabel(header)
        head.setWordWrap(True)
        head_font = head.font()
        head_font.setBold(True)
        if head_font.pointSizeF() > 0:
            head_font.setPointSizeF(head_font.pointSizeF() + 1)
        head.setFont(head_font)
        root.addWidget(head)

        caption_row = QHBoxLayout()
        caption_row.setSpacing(8)
        caption_label = QLabel(caption)
        caption_label.setObjectName("hintLabel")
        caption_row.addWidget(caption_label)
        caption_row.addStretch(1)
        self.copy_btn = QPushButton("复制脚本")
        self.copy_btn.setObjectName("ghostButton")
        self.copy_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.copy_btn.clicked.connect(self._copy_code)
        caption_row.addWidget(self.copy_btn)
        root.addLayout(caption_row)

        self.code_view = QPlainTextEdit()
        self.code_view.setObjectName("confirmCode")
        self.code_view.setReadOnly(True)
        self.code_view.setPlainText(code)
        self.code_view.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth)
        mono = QFont()
        mono.setFamilies(T.MONO_FAMILIES)
        mono.setPointSize(10)
        self.code_view.setFont(mono)
        self.code_view.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.code_view.setFixedHeight(self._code_height(code, max_h))
        root.addWidget(self.code_view)

        if meta:
            meta_label = QLabel(meta)
            meta_label.setObjectName("hintLabel")
            meta_label.setWordWrap(True)
            meta_label.setTextInteractionFlags(
                Qt.TextInteractionFlag.TextSelectableByMouse)
            root.addWidget(meta_label)

        ask = QLabel(question)
        ask.setWordWrap(True)
        root.addWidget(ask)

        self.buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Yes
            | QDialogButtonBox.StandardButton.No, self)
        self.yes_btn = self.buttons.button(QDialogButtonBox.StandardButton.Yes)
        self.no_btn = self.buttons.button(QDialogButtonBox.StandardButton.No)
        self.yes_btn.setText("允许执行")
        self.yes_btn.setObjectName("primary")
        self.yes_btn.setAutoDefault(False)
        self.yes_btn.setDefault(False)
        self.no_btn.setText("取消")
        self.no_btn.setAutoDefault(True)
        self.no_btn.setDefault(True)          # 默认停在“取消”，误触更安全
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        root.addWidget(self.buttons)

        # 先按内容算一次理想尺寸，再把宽高夹到屏幕可用范围内，
        # 保证底部按钮永远落在可见区域。
        self.adjustSize()
        hint = self.sizeHint()
        self.resize(max(MIN_DIALOG_WIDTH, min(hint.width(), max_w)),
                    min(hint.height(), max_h))

    # ---- 内部工具 ----
    def _code_height(self, code: str, max_dialog_height: int) -> int:
        line_spacing = max(1, self.code_view.fontMetrics().lineSpacing())
        lines = max(1, str(code).count("\n") + 1)
        wanted = lines * line_spacing + 22
        # 代码区最多占对话框高度的六成，给头部/元信息/按钮留出空间
        cap = max(MIN_CODE_HEIGHT,
                  min(MAX_CODE_HEIGHT, int(max_dialog_height * 0.60)))
        return int(max(MIN_CODE_HEIGHT, min(cap, wanted)))

    def _copy_code(self) -> None:
        clipboard = QGuiApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(self.code_view.toPlainText())
        self.copy_btn.setText("已复制")
        self.copy_btn.setEnabled(False)
        QTimer.singleShot(1200, self._reset_copy_button)

    def _reset_copy_button(self) -> None:
        if self.isVisible():
            self.copy_btn.setEnabled(True)
        self.copy_btn.setText("复制脚本")


def confirm_command(parent: Optional[QWidget], *, title: str, header: str,
                    code: str, meta: str = "", caption: str = "脚本内容",
                    question: str = "是否允许执行？") -> bool:
    """弹出确认对话框，返回用户是否允许执行。"""
    dialog = ConfirmCommandDialog(
        parent, title=title, header=header, code=code, meta=meta,
        caption=caption, question=question)
    return dialog.exec() == QDialog.DialogCode.Accepted