"""现代化输入区 Composer：多行输入卡片 + 发送/停止 + Token 估算 + Skill 联想。

对外信号：submit_requested(str) / stop_requested()
对外方法：text() / set_text() / set_busy() / set_token_estimate() / focus_input()
         / set_skills()
快捷键：Enter 发送，Shift+Enter / Ctrl+Enter 换行；输入 @ 弹出 Skill 联想
（方向键切换、Enter/Tab 选中插入，可连续输入多个 @技能名）。
"""
from __future__ import annotations

import math
import re
from typing import Dict, List, Optional

from PySide6.QtCore import QEvent, Qt, Signal
from PySide6.QtGui import QGuiApplication, QKeyEvent, QTextOption
from PySide6.QtWidgets import (QFrame, QHBoxLayout, QLabel, QListWidget,
                               QListWidgetItem, QPlainTextEdit, QVBoxLayout,
                               QWidget)

from . import theme as T

# 输入框中“@xxx”的识别（识别当前光标附近的 @ 及后续 slug 字符）
_MENTION_TOKEN_RE = re.compile(r"@([A-Za-z0-9_.-]*)$")
class _SkillPopup(QFrame):
    """输入框上方的 Skill 联想浮层（仿 Claude Code 输入 @ 选择）。

    - 随输入过滤；方向键 / Enter / Tab / Esc 交互；
    - 点击条目同样可选中（浮层不抢焦点，点击由 itemClicked 转发）。
    """

    selected = Signal(str)

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setObjectName("skillPopup")
        self.setWindowFlags(Qt.WindowType.ToolTip
                            | Qt.WindowType.FramelessWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.hide()
        self._skills: List[Dict[str, str]] = []
        lay = QVBoxLayout(self)
        lay.setContentsMargins(4, 4, 4, 4)
        lay.setSpacing(0)
        self.list = QListWidget()
        self.list.setObjectName("skillPopupList")
        self.list.setFrameShape(QFrame.Shape.NoFrame)
        self.list.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list.setVerticalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list.itemClicked.connect(self._on_item_clicked)
        lay.addWidget(self.list, 1)
        self.setFixedWidth(330)
        self.setMaximumHeight(260)

    def set_skills(self, skills: List[Dict[str, str]]) -> None:
        self._skills = list(skills)

    def _on_item_clicked(self, item: QListWidgetItem) -> None:
        if item.flags() & Qt.ItemFlag.ItemIsEnabled:
            self.selected.emit(str(item.data(Qt.ItemDataRole.UserRole) or ""))

    def show_matches(self, edit: QWidget, prefix: str) -> None:
        """prefix 为 @ 后已输入的部分（可为空）。在光标下方展示匹配项。"""
        self.list.clear()
        q = prefix.strip().lower()
        matched = 0
        for skill in self._skills:
            name = str(skill.get("name") or "")
            desc = str(skill.get("description") or "")
            if q and q not in name.lower() and q not in desc.lower():
                continue
            text = f"✨  @{name}\n{desc[:56]}" if desc else f"✨  @{name}"
            item = QListWidgetItem(text)
            item.setData(Qt.ItemDataRole.UserRole, name)
            self.list.addItem(item)
            matched += 1
        if matched == 0:
            item = QListWidgetItem("没有匹配的 Skill")
            item.setFlags(Qt.ItemFlag.NoItemFlags)
            self.list.addItem(item)
        if self.list.count() > 0:
            self.list.setCurrentRow(0)
        row_h = max(self.list.sizeHintForRow(0), 18)
        self.list.setFixedHeight(min(self.list.count(), 6) * row_h + 2)
        self.adjustSize()
        self._move_near_cursor(edit)
        self.show()
        self.raise_()

    def _move_near_cursor(self, edit: QWidget) -> None:
        cursor_rect = edit.cursorRect()
        pos = edit.mapToGlobal(cursor_rect.bottomLeft())
        pos.setY(pos.y() + 5)
        screen = QGuiApplication.screenAt(pos) or QGuiApplication.primaryScreen()
        if screen is not None:
            geo = screen.availableGeometry()
            if pos.x() + self.width() > geo.right():
                pos.setX(max(geo.left(), geo.right() - self.width()))
            if pos.y() + self.height() > geo.bottom():
                above = edit.mapToGlobal(cursor_rect.topLeft()).y() \
                    - self.height() - 5
                pos.setY(max(geo.top(), above))
        self.move(pos)


class _ComposerEdit(QPlainTextEdit):
    """自动增高的输入框；Enter 发送，Shift/Ctrl+Enter 换行。

    - 至少保持 3 行可见高度，最多自动增高到约 9 行；
    - 内容超过最大高度时显示垂直滚动条（横向滚动条始终关闭）；
    - 文本末尾的换行符在提交/回填时默认被移除。
    """

    submit = Signal()

    _MIN_LINES = 3
    _MAX_LINES = 9
    _CONTENT_PADDING = 10  # 样式表 padding(4px) + 文档 margin 预留

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setObjectName("composerInput")
        self.setPlaceholderText("给 Agent 下达任务…（Enter 发送，Shift+Enter 换行，@ 调用 Skill）")
        self.setTabChangesFocus(True)
        self.setWordWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._skills: List[Dict[str, str]] = []
        self._skill_popup = _SkillPopup(self)
        self._skill_popup.selected.connect(self._insert_skill)
        self.textChanged.connect(self._on_text_changed)
        self.document().contentsChanged.connect(self._auto_resize)
        self.document().documentLayout().documentSizeChanged.connect(
            lambda *_: self._auto_resize())
        self._auto_resize()

    # ---------------- 行高 / 自动增高 ----------------
    def _line_height(self) -> int:
        """优先取实际文本行高（含样式表影响），否则回退到字体行距。"""
        block = self.document().firstBlock()
        layout = block.layout()
        if layout is not None and layout.lineCount() > 0:
            return max(int(math.ceil(layout.lineAt(0).height())), 1)
        return max(self.fontMetrics().lineSpacing(), 1)

    def _document_height(self) -> int:
        """精确计算文档渲染高度（QPlainTextDocumentLayout 不支持 document().size()）。"""
        doc = self.document()
        layout = doc.documentLayout()
        height = 0.0
        block = doc.begin()
        while block.isValid():
            height += layout.blockBoundingRect(block).height()
            block = block.next()
        return int(math.ceil(height + doc.documentMargin() * 2))

    def _height_bounds(self) -> tuple[int, int]:
        line_h = self._line_height()
        min_h = line_h * self._MIN_LINES + self._CONTENT_PADDING
        max_h = line_h * self._MAX_LINES + self._CONTENT_PADDING
        return min_h, max(min_h, max_h)

    def _auto_resize(self) -> None:
        min_h, max_h = self._height_bounds()
        doc_h = self._document_height() + self._CONTENT_PADDING
        target = max(min_h, min(max_h, doc_h))
        if self.height() != target:
            self.setFixedHeight(target)
        # 内容溢出时确保滚动条可见（策略已为 AsNeeded）。
        self.verticalScrollBar().setVisible(doc_h > target)

    def resizeEvent(self, event) -> None:                      # noqa: N802
        super().resizeEvent(event)
        self._auto_resize()

    def changeEvent(self, event: QEvent) -> None:  # noqa: N802
        if event.type() == QEvent.Type.FontChange:
            self._auto_resize()
        super().changeEvent(event)

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        popup = getattr(self, "_skill_popup", None)
        if popup is not None and popup.isVisible():
            key = event.key()
            if key in (Qt.Key.Key_Up, Qt.Key.Key_Down):
                if popup.list.count() > 1:
                    row = popup.list.currentRow()
                    total = popup.list.count()
                    step = -1 if key == Qt.Key.Key_Up else 1
                    new = row
                    for _ in range(total):
                        new = (new + step) % total
                        it = popup.list.item(new)
                        if it is not None and it.flags() & Qt.ItemFlag.ItemIsEnabled:
                            break
                    popup.list.setCurrentRow(new)
                return
            if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter,
                       Qt.Key.Key_Tab):
                item = popup.list.currentItem()
                name = item.data(Qt.ItemDataRole.UserRole) if item else None
                popup.hide()
                if name:
                    self._insert_skill(str(name))
                return
            if key == Qt.Key.Key_Escape:
                popup.hide()
                return
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            if event.modifiers() & (Qt.KeyboardModifier.ShiftModifier
                                    | Qt.KeyboardModifier.ControlModifier):
                super().keyPressEvent(event)
            else:
                self.submit.emit()
            return
        super().keyPressEvent(event)

    # ---------------- Skill 联想 ---------------- #
    def set_skills(self, skills: List[Dict[str, str]]) -> None:
        """推送 Skill 描述列表（name/description），供 @ 联想使用。"""
        self._skills = list(skills)

    def _mention_prefix(self) -> Optional[str]:
        """返回光标前紧邻的 “@xxx” 中 xxx 部分；没有则返回 None。"""
        text = self.toPlainText()
        left = text[: self.textCursor().position()]
        m = _MENTION_TOKEN_RE.search(left)
        return m.group(1) if m else None

    def _on_text_changed(self) -> None:
        popup = self._skill_popup
        if not self._skills:
            popup.hide()
            return
        prefix = self._mention_prefix()
        if prefix is None:
            popup.hide()
            return
        popup.set_skills(self._skills)
        popup.show_matches(self, prefix)

    def _insert_skill(self, name: str) -> None:
        """用选中的 Skill 名替换输入框中的 “@xxx”，保留为 @技能名。"""
        cursor = self.textCursor()
        pos = cursor.position()
        left = self.toPlainText()[:pos]
        m = _MENTION_TOKEN_RE.search(left)
        start = m.start(1) - 1 if m else pos
        cursor.setPosition(start)
        # 从 @ 开头选中到光标处，整体替换为 @技能名 + 空格
        cursor.setPosition(pos, cursor.MoveMode.KeepAnchor)
        cursor.insertText(f"@{name} ")
        self.setFocus(Qt.FocusReason.OtherFocusReason)


class Composer(QWidget):
    """聊天输入卡片。"""

    submit_requested = Signal(str)
    stop_requested = Signal()

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        card = QFrame()
        card.setObjectName("composer")
        lay = QVBoxLayout(card)
        lay.setContentsMargins(12, 10, 10, 8)
        lay.setSpacing(6)

        self.edit = _ComposerEdit(card)
        self.edit.submit.connect(self._on_submit)
        self.edit.installEventFilter(self)
        lay.addWidget(self.edit)

        bar = QHBoxLayout()
        bar.setSpacing(8)
        lay.addLayout(bar)

        self.attach_btn = T.make_icon_button(
            "paperclip", "上传文件附件", size=15)
        self.attach_btn.setFixedSize(28, 28)
        bar.addWidget(self.attach_btn)

        self.token_label = T.make_pill("")
        self.token_label.hide()
        bar.addWidget(self.token_label)
        bar.addStretch(1)

        hint = QLabel("Enter 发送 · Shift+Enter 换行 · @ 调用 Skill")
        hint.setObjectName("composerHint")
        bar.addWidget(hint)
        self._hint = hint
        self._card = card

        self.stop_btn = T.make_icon_button(
            "stop", "停止当前任务 (Esc)", size=14,
            object_name="stopButton", color_key="text")
        self.stop_btn.hide()
        self.stop_btn.clicked.connect(self.stop_requested)
        bar.addWidget(self.stop_btn)

        self.send_btn = T.make_icon_button(
            "send", "发送 (Enter)", size=15,
            object_name="circleButton", color_key="accent_text")
        self.send_btn.clicked.connect(self._on_submit)
        bar.addWidget(self.send_btn)

        outer.addWidget(card)
        self._busy = False

    def eventFilter(self, obj, event) -> bool:                   # noqa: N802
        if obj is self.edit:
            etype = event.type()
            if etype == event.Type.FocusIn:
                self._card.setProperty("focused", "true")
                T.restyle(self._card)
            elif etype == event.Type.FocusOut:
                self._card.setProperty("focused", "false")
                T.restyle(self._card)
        return super().eventFilter(obj, event)

    # ---------------- 公共接口 ----------------
    @staticmethod
    def _normalize(text: str) -> str:
        """统一换行并删除末尾换行符；纯空白内容视为空。"""
        if not text:
            return ""
        text = text.replace("\r\n", "\n").replace("\r", "\n").rstrip("\n")
        return text if text.strip() else ""

    def text(self) -> str:
        return self._normalize(self.edit.toPlainText())

    def set_text(self, text: str) -> None:
        self.edit.setPlainText(self._normalize(text))
        self.edit.moveCursor(self.edit.textCursor().MoveOperation.End)
        self.edit.ensureCursorVisible()

    def focus_input(self) -> None:
        self.edit.setFocus(Qt.FocusReason.OtherFocusReason)

    def set_busy(self, busy: bool) -> None:
        self._busy = busy
        self.send_btn.setEnabled(not busy)
        self.stop_btn.setVisible(busy)
        self._hint.setVisible(not busy)
        self.edit.setPlaceholderText(
            "Agent 正在工作…可点击停止" if busy
            else "给 Agent 下达任务…（Enter 发送，Shift+Enter 换行，@ 调用 Skill）")

    def set_skills(self, skills: List[Dict[str, str]]) -> None:
        """把 Skill 名称+描述推给输入框，供 @ 联想浮层使用。"""
        self.edit.set_skills(skills)

    def set_token_estimate(self, tokens: int) -> None:
        if tokens:
            self.token_label.show()
        T.set_pill(self.token_label, f"Tokens: {tokens}")

    # ---------------- 内部 ----------------
    def _on_submit(self) -> None:
        text = self.text()
        if self._busy or not text:
            return
        self.edit.clear()
        self.submit_requested.emit(text)
