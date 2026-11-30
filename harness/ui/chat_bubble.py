"""现代 Agent 桌面风格消息视图。

- user      右对齐软色气泡（ChatGPT 风格）
- assistant 左侧 Agent 头像 + 无边框 Markdown 正文 + 流式追加
- tool      深色终端卡片（标题栏 + 状态药丸 + 等宽输出）
- system    居中的浅色提示条

全部配色来自 ``theme`` 设计令牌，支持主题热切换。
"""
from __future__ import annotations

import os
import time
from typing import Optional

from PySide6.QtCore import QSize, Qt, QTimer
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (QApplication, QFrame, QHBoxLayout, QLabel,
                               QSizePolicy, QTextBrowser, QVBoxLayout, QWidget)

from . import theme as T

ROLE_TITLES = {
    "user": "你",
    "assistant": "Harness Agent",
    "tool": "Harness 执行",
    "system": "系统",
    "citation": "引用",
}

_STATUS_ORDER = ("running", "succeeded", "failed", "error", "denied",
                 "stopped", "cancelled", "ok")


class MessageBubble(QWidget):
    """单条消息卡片（对外接口保持与旧版一致）。"""

    def __init__(self, role: str = "assistant", title: str = "",
                 markdown: bool = True, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.role = role
        self.markdown = markdown
        self._text_parts: list = []
        self._meta_text = ""
        self._content_lay: Optional[QVBoxLayout] = None

        self.setObjectName("messageBubble")
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)

        self._outer = QHBoxLayout(self)
        self._outer.setContentsMargins(0, 0, 0, 0)
        self._outer.setSpacing(10)

        self.title_label: Optional[QLabel] = None
        self.time_label: Optional[QLabel] = None
        self.status_pill: Optional[QLabel] = None

        if role == "user":
            self._build_user(title)
        elif role == "tool":
            self._build_tool(title)
        elif role == "system":
            self._build_system(title)
        else:
            self._build_assistant(title)

        self._render()

    # ============================================================ 构建各角色
    def _build_user(self, title: str) -> None:
        self._outer.addStretch(1)
        self.card = QFrame()
        self.card.setObjectName("userBubble")
        self.card.setMaximumWidth(680)
        self.card.setSizePolicy(QSizePolicy.Policy.Preferred,
                                QSizePolicy.Policy.Minimum)
        lay = QVBoxLayout(self.card)
        lay.setContentsMargins(14, 9, 14, 10)
        lay.setSpacing(4)

        header = QHBoxLayout()
        header.setSpacing(6)
        self.title_label = QLabel(title or ROLE_TITLES["user"])
        self.title_label.setObjectName("roleName")
        self.time_label = QLabel(time.strftime("%H:%M"))
        self.time_label.setObjectName("timeLabel")
        self.copy_btn = self._make_copy_button()
        header.addWidget(self.title_label)
        header.addStretch(1)
        header.addWidget(self.time_label)
        header.addWidget(self.copy_btn)
        lay.addLayout(header)

        self.view = self._make_body()
        lay.addWidget(self.view)

        self.meta_label = self._make_meta_label()
        lay.addWidget(self.meta_label)

        self._content_lay = lay
        self._outer.addWidget(self.card, 0, Qt.AlignmentFlag.AlignRight
                              | Qt.AlignmentFlag.AlignTop)

    def _build_assistant(self, title: str) -> None:
        self.avatar = QLabel()
        self.avatar.setObjectName("avatar")
        self.avatar.setFixedSize(30, 30)
        self.avatar.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.avatar.setPixmap(T.render_icon_pixmap(
            "logo", T.color("accent"), 18))
        self._outer.addWidget(self.avatar, 0, Qt.AlignmentFlag.AlignTop)

        self.card = QFrame()
        self.card.setObjectName("assistantBody")
        lay = QVBoxLayout(self.card)
        lay.setContentsMargins(0, 2, 0, 2)
        lay.setSpacing(4)

        header = QHBoxLayout()
        header.setSpacing(6)
        self.title_label = QLabel(title or ROLE_TITLES["assistant"])
        self.title_label.setObjectName("roleName")
        self.time_label = QLabel(time.strftime("%H:%M"))
        self.time_label.setObjectName("timeLabel")
        self.copy_btn = self._make_copy_button()
        header.addWidget(self.title_label)
        header.addStretch(1)
        header.addWidget(self.time_label)
        header.addWidget(self.copy_btn)
        lay.addLayout(header)

        self.view = self._make_body()
        lay.addWidget(self.view)

        self.meta_label = self._make_meta_label()
        lay.addWidget(self.meta_label)

        self._content_lay = lay
        self._outer.addWidget(self.card, 1)

    def _build_tool(self, title: str) -> None:
        self.card = QFrame()
        self.card.setObjectName("termCard")
        lay = QVBoxLayout(self.card)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)

        header = QFrame()
        header.setObjectName("termHeader")
        head = QHBoxLayout(header)
        head.setContentsMargins(12, 7, 10, 7)
        head.setSpacing(8)

        self.title_label = QLabel(title or ROLE_TITLES["tool"])
        self.title_label.setObjectName("termTitle")
        self.time_label = QLabel(time.strftime("%H:%M:%S"))
        self.time_label.setObjectName("termMeta")
        self.status_pill = T.make_pill("", "", object_name="termPill")
        self.copy_btn = self._make_copy_button()
        head.addWidget(self.title_label)
        head.addWidget(self.status_pill)
        head.addStretch(1)
        head.addWidget(self.time_label)
        head.addWidget(self.copy_btn)
        lay.addWidget(header)

        self.view = self._make_body()
        self.view.setObjectName("termBody")
        lay.addWidget(self.view)

        self.meta_label = self._make_meta_label()
        self.meta_label.setObjectName("termMeta")
        self.meta_label.setContentsMargins(12, 0, 12, 8)
        lay.addWidget(self.meta_label)

        self._content_lay = lay
        self._outer.addWidget(self.card, 1)

    def _build_system(self, title: str) -> None:
        self._outer.addStretch(1)
        self.card = QFrame()
        self.card.setObjectName("systemBar")
        self.card.setMaximumWidth(760)
        lay = QHBoxLayout(self.card)
        lay.setContentsMargins(12, 6, 12, 6)
        lay.setSpacing(8)

        icon = QLabel()
        icon.setObjectName("avatar")
        icon.setFixedSize(16, 16)
        icon.setPixmap(T.render_icon_pixmap("info", T.color("text_muted"), 14))

        self.title_label = QLabel(title or ROLE_TITLES["system"])
        self.title_label.setObjectName("roleName")
        self.view = self._make_body()
        self.view.setObjectName("systemBody")

        lay.addWidget(icon, 0, Qt.AlignmentFlag.AlignTop)
        lay.addWidget(self.title_label, 0, Qt.AlignmentFlag.AlignTop)
        lay.addWidget(self.view, 1)

        self.time_label = None
        self.copy_btn = self._make_copy_button()
        lay.addWidget(self.copy_btn, 0, Qt.AlignmentFlag.AlignTop)
        self.meta_label = self._make_meta_label()
        self.meta_label.hide()

        self._content_lay = lay
        self._outer.addWidget(self.card, 0)
        self._outer.addStretch(1)

    # ============================================================ 通用部件
    def _make_body(self) -> QTextBrowser:
        view = QTextBrowser(self)
        view.setObjectName("bubbleBody")
        view.setReadOnly(True)
        view.setOpenExternalLinks(True)
        view.setFrameShape(QFrame.Shape.NoFrame)
        view.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        view.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        view.setLineWrapMode(QTextBrowser.LineWrapMode.WidgetWidth)
        view.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        view.document().documentLayout().documentSizeChanged.connect(
            self._adjust_height)

        font = view.font()
        if not self.markdown:
            font.setFamilies(T.MONO_FAMILIES)
            font.setStyleHint(QFont.StyleHint.Monospace)
            point = font.pointSize()
            if point > 0:
                font.setPointSize(max(9, point - 1))
        view.setFont(font)
        return view

    def _make_meta_label(self) -> QLabel:
        label = QLabel("")
        label.setObjectName("metaLabel")
        label.setWordWrap(True)
        label.hide()
        return label

    def _make_copy_button(self):
        btn = T.make_icon_button("copy", "复制内容", size=13)
        btn.setFixedSize(24, 24)
        btn.clicked.connect(self.copy_text)
        return btn
# ============================================================ 内容渲染
    def _render(self) -> None:
        text = "".join(self._text_parts)
        self.view.document().setDefaultStyleSheet(T.markdown_css())
        if self.markdown:
            self.view.setMarkdown(text)
        else:
            self.view.setPlainText(text)
        self._adjust_height(self.view.document().size())

    def _adjust_height(self, size: QSize) -> None:
        height = int(size.height()) + 2 * int(self.view.document().documentMargin())
        self.view.setFixedHeight(max(20, min(height, 4000)))

    def append_text(self, chunk: str) -> None:
        if not chunk:
            return
        self._text_parts.append(chunk)
        self._render()

    def set_text(self, text: str) -> None:
        self._text_parts = [text or ""]
        self._render()

    def text(self) -> str:
        return "".join(self._text_parts)

    def set_title(self, title: str) -> None:
        if self.title_label is not None:
            self.title_label.setText(title)

    def set_meta(self, meta: str) -> None:
        self._meta_text = meta
        state = ""
        head = str(meta).split(" · ")[0].strip().lower()
        if head in _STATUS_ORDER:
            state = head
        if self.status_pill is not None:
            T.set_pill(self.status_pill, head if state else "",
                       state if state else "")
        if self.meta_label is not None:
            self.meta_label.setText(meta)
            self.meta_label.setVisible(bool(meta))

    def append_image(self, path: str) -> None:
        """把图片插入内容区（正文上方），用于展示截屏 / 附件图片缩略图。

        图片超宽时等比缩小；点击图片会用系统默认查看器打开原图。
        """
        path = str(path or "")
        if not path or not os.path.isfile(path):
            return
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices, QPixmap

        pix = QPixmap(path)
        if pix.isNull():
            return
        max_w = 400
        if pix.width() > max_w:
            pix = pix.scaledToWidth(
                max_w, Qt.TransformationMode.SmoothTransformation)
        label = QLabel()
        label.setPixmap(pix)
        label.setAlignment(Qt.AlignmentFlag.AlignLeft)
        label.setCursor(Qt.CursorShape.PointingHandCursor)
        label.setStyleSheet("border-radius: 6px; padding: 4px 0;")
        label.setToolTip(f"点击打开原图\n{path}")
        label.mousePressEvent = lambda _ev: QDesktopServices.openUrl(  # noqa: E731
            QUrl.fromLocalFile(path))
        lay = self._content_lay
        if lay is None:
            return
        idx = lay.indexOf(self.view)
        if idx < 0:
            lay.addWidget(label)
        else:
            lay.insertWidget(idx, label)

    def set_status(self, status: str, text: str = "") -> None:
        """更新工具卡片状态药丸（running / succeeded / failed …）。"""
        if self.status_pill is not None:
            T.set_pill(self.status_pill, text or status, status.strip().lower())

    def copy_text(self) -> None:
        text = self.view.toPlainText() or self.text()
        if not text:
            return
        QApplication.clipboard().setText(text)
        btn = getattr(self, "copy_btn", None)
        if btn is None:
            return
        btn.setIcon(T.icon("check", 13, T.color("ok")))
        btn.setToolTip("已复制")
        QTimer.singleShot(1200, self._restore_copy_button)

    def _restore_copy_button(self) -> None:
        btn = getattr(self, "copy_btn", None)
        if btn is None:
            return
        btn.setIcon(T.icon("copy", 13, T.color("text_muted")))
        btn.setToolTip("复制内容")

    def refresh_theme(self) -> None:
        """主题切换后刷新头像、Markdown 样式与图标。"""
        avatar = getattr(self, "avatar", None)
        if avatar is not None:
            avatar.setPixmap(T.render_icon_pixmap(
                "logo", T.color("accent"), 18))
        self._render()
        self._restore_copy_button()