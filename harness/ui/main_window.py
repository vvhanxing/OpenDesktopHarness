"""主窗口：会话列表 + 流式聊天区 + 工作流跟踪 + 本地命令 Harness 闭环。

UI 采用现代 Agent 桌面端风格（ChatGPT Desktop 式）：
侧边栏会话 / 居中消息列 / 可折叠检查器 / 悬浮 Composer / 深色浅色主题。
"""
from __future__ import annotations

import json
import os
import time
import uuid
from datetime import datetime
from typing import Any, Dict, List, Optional

from PySide6.QtCore import QObject, QSize, Qt, QThread, QTimer, Signal, Slot
from PySide6.QtGui import QAction, QFont, QKeySequence
from PySide6.QtWidgets import (QFileDialog, QFrame,
                               QHBoxLayout, QLabel, QLineEdit, QListWidget,
                               QListWidgetItem, QMainWindow, QMessageBox,
                               QPlainTextEdit, QPushButton, QScrollArea,
                               QSizePolicy, QSplitter, QTabWidget,
                               QTextBrowser, QVBoxLayout, QWidget)

from ..command_parser import CommandSpec, build_report, parse_commands
from ..config import APP_NAME, AppConfig, HistoryStore
from ..dify_client import DifyClient
from ..executor import CommandExecutor
from ..openai_client import (OpenAIClient, encode_image_data_url,
                             is_image_path)
from ..sandbox import runs_dir as sandbox_runs_dir
from ..skills import SkillStore
from ..workers import ApiWorker, ChatWorker, UploadWorker
from . import theme as T
from .chat_bubble import MessageBubble
from .composer import Composer
from .confirm_dialog import confirm_command
from .settings_dialog import SettingsDialog, _extract_variable_names
from .workflow_panel import WorkflowPanel

CHAT_COLUMN_WIDTH = 880


def _parse_ts(value: Any) -> int:
    """把秒/毫秒时间戳或 ISO 字符串统一解析为秒级时间戳。"""
    if value in (None, ""):
        return 0
    if isinstance(value, (int, float)):
        stamp = float(value)
        return int(stamp / 1000) if stamp > 1e11 else int(stamp)
    text = str(value).strip()
    if text.isdigit():
        stamp = float(text)
        return int(stamp / 1000) if stamp > 1e11 else int(stamp)
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        return int(parsed.timestamp())
    except ValueError:
        pass
    for fmt in ("%Y-%m-%dT%H:%M:%S.%f", "%Y-%m-%dT%H:%M:%S",
                "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            return int(datetime.strptime(text[:26], fmt).timestamp())
        except ValueError:
            continue
    return 0


def _human_time(ts: int) -> str:
    if not ts:
        return "未知时间"
    dt = datetime.fromtimestamp(ts)
    now = datetime.now()
    delta = (now - dt).total_seconds()
    if 0 <= delta < 60:
        return "刚刚"
    if 0 <= delta < 3600:
        return f"{int(delta // 60)} 分钟前"
    if dt.date() == now.date():
        return dt.strftime("%H:%M")
    if (now.date() - dt.date()).days == 1:
        return dt.strftime("昨天 %H:%M")
    if dt.year == now.year:
        return dt.strftime("%m-%d %H:%M")
    return dt.strftime("%Y-%m-%d")


def _group_label(ts: int) -> str:
    if not ts:
        return "更早"
    day = datetime.fromtimestamp(ts).date()
    today = datetime.now().date()
    days = (today - day).days
    if days <= 0:
        return "今天"
    if days == 1:
        return "昨天"
    if days <= 7:
        return "近 7 天"
    return "更早"


class _GuiRelay(QObject):
    """把工作线程的结果排回 GUI 线程后再执行回调。

    ``ApiWorker`` / ``UploadWorker`` 的信号如果直接连到普通 lambda，
    PySide 可能在发送者线程里调用，导致在后台线程创建/修改 QWidget。
    这个对象存活于 GUI 线程，工作线程信号会以 QueuedConnection 投递到
    这里，从而保证所有 UI 回调都在主线程执行。
    """

    finished = Signal()

    def __init__(self, on_done=None, on_error=None, quit_on_error: bool = True):
        super().__init__()
        self._on_done = on_done
        self._on_error = on_error
        self._quit_on_error = quit_on_error
        self.on_finished = None

    @Slot(object)
    def done(self, result: Any) -> None:
        try:
            if self._on_done is not None:
                self._on_done(result)
        finally:
            self.finished.emit()

    @Slot(str)
    def error(self, message: str) -> None:
        try:
            if self._on_error is not None:
                self._on_error(message)
        finally:
            if self._quit_on_error:
                self.finished.emit()

    @Slot()
    def cleanup(self) -> None:
        try:
            if self.on_finished is not None:
                self.on_finished()
        finally:
            self.deleteLater()


class _ConversationRow(QWidget):
    """自绘会话行：点击整行加载，悬停显示删除按钮。"""

    clicked = Signal(str)
    delete_requested = Signal(str)

    def __init__(self, entry: Dict[str, Any], parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.conversation_id = str(entry.get("id") or "")
        self._selected = False
        self.setObjectName("convRow")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setMinimumHeight(52)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 6, 6, 6)
        lay.setSpacing(2)

        top = QHBoxLayout()
        top.setSpacing(6)
        self.title_label = QLabel(self._display_title(str(entry.get("title") or "新会话")))
        self.title_label.setObjectName("convTitle")
        self.title_label.setWordWrap(False)
        self.title_label.setMinimumWidth(0)
        self.title_label.setSizePolicy(QSizePolicy.Policy.Ignored,
                                       QSizePolicy.Policy.Preferred)
        top.addWidget(self.title_label, 1)

        self.time_label = QLabel(_human_time(int(entry.get("updated") or 0)))
        self.time_label.setObjectName("convMeta")
        top.addWidget(self.time_label, 0)

        self.delete_btn = T.make_icon_button("trash", "删除会话", 13,
                                             object_name="convDelete")
        self.delete_btn.setFixedSize(22, 22)
        self.delete_btn.hide()
        self.delete_btn.clicked.connect(
            lambda: self.delete_requested.emit(self.conversation_id))
        top.addWidget(self.delete_btn, 0)
        lay.addLayout(top)

        source = "Dify 会话" if entry.get("server") else "本地缓存"
        self.meta_label = QLabel(source)
        self.meta_label.setObjectName("convMeta")
        lay.addWidget(self.meta_label)

    @staticmethod
    def _display_title(title: str) -> str:
        title = " ".join(title.split())
        return title if len(title) <= 30 else title[:29] + "…"

    def set_selected(self, selected: bool) -> None:
        self._selected = selected
        self.title_label.setProperty("selected", "true" if selected else "false")
        self.setProperty("selected", "true" if selected else "false")
        T.restyle(self.title_label)
        T.restyle(self)

    def is_selected(self) -> bool:
        return self._selected

    def mousePressEvent(self, event) -> None:                # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(self.conversation_id)
        super().mousePressEvent(event)

    def enterEvent(self, event) -> None:                     # noqa: N802
        self.delete_btn.show()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:                     # noqa: N802
        if not self.delete_btn.underMouse():
            self.delete_btn.hide()
        super().leaveEvent(event)


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.cfg = AppConfig.load()
        self.history = HistoryStore(self.cfg.history_path)
        self.client = DifyClient(self.cfg)
        self.executor = CommandExecutor(self.cfg, self)
        self.skills = SkillStore(self.cfg.skills_dir)

        # ---- 会话/消息状态 ----
        self.conversation_id: str = self.cfg.last_conversation_id or ""
        self.answer_text: str = ""
        self.task_id: str = ""
        self.message_id: str = ""
        self.assistant_bubble: Optional[MessageBubble] = None
        self.chat_thread: Optional[QThread] = None
        self.chat_worker: Optional[ChatWorker] = None
        self.aux_threads: List[Any] = []
        self.pending_files: List[Dict[str, Any]] = []
        self.protocol_injected: bool = False
        self.loaded_conversation_id: str = ""
        self.pending_user_text: str = ""
        self.turn_user_text: str = ""
        self._conversation_cache: Dict[str, Dict[str, Any]] = {}
        self._conv_rows: Dict[str, _ConversationRow] = {}

        # ---- Harness 状态 ----
        self.command_queue: List[CommandSpec] = []
        self.round_results: List[Dict[str, Any]] = []
        self.executed_fingerprints: set = set()
        self.agent_steps: int = 0
        self.active_tool_bubble: Optional[MessageBubble] = None
        self.active_spec: Optional[CommandSpec] = None

        self.setWindowTitle(APP_NAME)
        self.resize(1400, 880)
        self.setMinimumSize(1040, 660)

        # ---- 主题：按上次偏好应用，并订阅热切换 ----
        tm = T.theme_manager()
        tm.set_theme(theme=self.cfg.ui_theme, accent=self.cfg.ui_accent)
        tm.apply()
        tm.subscribe(self._on_theme_changed)

        self._build_ui()
        self._connect_signals()

        if self.cfg.window_geometry:
            try:
                from PySide6.QtCore import QByteArray
                self.restoreGeometry(QByteArray.fromBase64(
                    self.cfg.window_geometry.encode("ascii")))
            except Exception:
                pass

        QTimer.singleShot(60, self._startup)


    # ================= UI 构建 =================
    def _build_ui(self) -> None:
        self._build_menus()

        self.splitter = QSplitter(Qt.Orientation.Horizontal)
        self.splitter.setHandleWidth(1)
        self.splitter.setChildrenCollapsible(False)
        self.sidebar = self._build_left_panel()
        self.center_panel = self._build_center_panel()
        self.inspector = self._build_right_panel()
        self.splitter.addWidget(self.sidebar)
        self.splitter.addWidget(self.center_panel)
        self.splitter.addWidget(self.inspector)
        self.splitter.setStretchFactor(0, 0)
        self.splitter.setStretchFactor(1, 1)
        self.splitter.setStretchFactor(2, 0)
        self.splitter.setSizes([252, 820, 348])
        self.setCentralWidget(self.splitter)
        if not getattr(self.cfg, "ui_inspector", True):
            self.inspector.setVisible(False)
            self.btn_panel.setChecked(False)
            self.splitter.setSizes([252, 1000, 0])
        self._refresh_icons()
        self._refresh_status()

    # ================= 主题 / 图标热切换 =================
    def _on_theme_changed(self) -> None:
        """主题变化后：刷新所有矢量图标、头像、连接状态点。"""
        self._refresh_icons()
        self._refresh_status()

    def _refresh_icons(self) -> None:
        tm = T.theme_manager()
        for btn in self.findChildren(QPushButton):
            meta = getattr(btn, "_theme_icon", None)
            if not meta:
                continue
            name, size, color_key = meta
            btn.setIcon(tm.icon(name, size, tm.color(color_key)))
            btn.setIconSize(QSize(size, size))
        if hasattr(self, "brand_logo"):
            self.brand_logo.setPixmap(
                tm.icon("logo", 22, tm.color("accent")).pixmap(22, 22))
        if hasattr(self, "empty_logo"):
            self.empty_logo.setPixmap(
                tm.icon("logo", 40, tm.color("accent")).pixmap(40, 40))
        if hasattr(self, "_search_action"):
            self._search_action.setIcon(
                tm.icon("search", 14, tm.color("text_faint")))
        if hasattr(self, "btn_theme"):
            name = "moon" if tm.theme == "dark" else "sun"
            self.btn_theme.setIcon(tm.icon(name, 17, tm.color("text_muted")))
            self.btn_theme.setToolTip(
                f"切换到{'浅色' if tm.theme == 'dark' else '深色'}主题")
        for bubble in self.findChildren(MessageBubble):
            bubble.refresh_theme()

    def _toggle_theme(self) -> None:
        tm = T.theme_manager()
        tm.toggle_theme()
        self.cfg.ui_theme = tm.theme
        self.cfg.ui_accent = tm.accent
        self.cfg.save()
        self._log_exec(f"[theme] 切换到 {T.THEME_LABELS.get(tm.theme, tm.theme)}")

    def toggle_inspector(self) -> None:
        """折叠 / 展开右侧检查器。"""
        visible = not self.inspector.isVisible()
        self.inspector.setVisible(visible)
        if visible:
            self.splitter.setSizes([252, 820, 348])
        else:
            self.splitter.setSizes([252, 1000, 0])
        if hasattr(self, "btn_panel"):
            self.btn_panel.setChecked(visible)
        self.cfg.ui_inspector = visible
        self.cfg.save()

    def _build_menus(self) -> None:
        bar = self.menuBar()

        conv_menu = bar.addMenu("会话(&C)")
        act_new = QAction("新建会话", self)
        act_new.setShortcut(QKeySequence.StandardKey.New)
        act_new.triggered.connect(self.new_conversation)
        act_refresh = QAction("刷新会话列表", self)
        act_refresh.setShortcut("F5")
        act_refresh.triggered.connect(lambda: self.load_conversations())
        act_rename = QAction("重命名当前会话…", self)
        act_rename.triggered.connect(self.rename_conversation)
        act_delete = QAction("删除当前会话", self)
        act_delete.triggered.connect(self.delete_conversation)
        act_export = QAction("导出当前会话为 Markdown…", self)
        act_export.triggered.connect(self.export_conversation)
        for action in (act_new, act_refresh, act_rename, act_delete, act_export):
            conv_menu.addAction(action)

        tool_menu = bar.addMenu("工具(&T)")
        act_upload = QAction("上传文件到 Dify…", self)
        act_upload.triggered.connect(self.upload_files)
        act_run = QAction("手动执行本地命令…", self)
        act_run.triggered.connect(self.manual_command)
        act_py = QAction("手动执行 Python 脚本（沙箱）…", self)
        act_py.triggered.connect(self.manual_python_script)
        act_sandbox = QAction("打开 Python 沙箱目录", self)
        act_sandbox.triggered.connect(self.open_sandbox_dir)
        act_stop = QAction("停止当前响应", self)
        act_stop.setShortcut("Esc")
        act_stop.triggered.connect(self.stop_response)
        for action in (act_upload, act_run, act_py, act_sandbox, act_stop):
            tool_menu.addAction(action)

        set_menu = bar.addMenu("设置(&S)")
        act_settings = QAction("设置（接口 / 变量 / Harness）…", self)
        act_settings.setShortcut(QKeySequence.StandardKey.Preferences)
        act_settings.triggered.connect(self.open_settings)
        act_open_cfg = QAction("打开配置文件目录", self)
        act_open_cfg.triggered.connect(self.open_config_dir)
        set_menu.addAction(act_settings)
        act_theme = QAction("切换深色 / 浅色主题", self)
        act_theme.setShortcut("Ctrl+Shift+L")
        act_theme.triggered.connect(self._toggle_theme)
        set_menu.addAction(act_theme)
        act_inspector = QAction("折叠 / 展开检查器", self)
        act_inspector.setShortcut("Ctrl+B")
        act_inspector.triggered.connect(self.toggle_inspector)
        set_menu.addAction(act_inspector)
        set_menu.addAction(act_open_cfg)

        help_menu = bar.addMenu("帮助(&H)")
        act_help = QAction("Harness 协议说明", self)
        act_help.triggered.connect(self.show_protocol_help)
        act_skill = QAction("Skill 使用说明", self)
        act_skill.triggered.connect(self.show_skill_help)
        act_about = QAction("关于", self)
        act_about.triggered.connect(self.show_about)
        help_menu.addAction(act_help)
        help_menu.addAction(act_skill)
        help_menu.addAction(act_about)

    def _build_left_panel(self) -> QWidget:
        panel = QFrame()
        panel.setObjectName("sidebar")
        panel.setMinimumWidth(210)
        panel.setMaximumWidth(330)
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(12, 14, 12, 12)
        layout.setSpacing(10)

        # ---- 品牌 ----
        brand = QHBoxLayout()
        brand.setSpacing(9)
        self.brand_logo = QLabel()
        self.brand_logo.setFixedSize(26, 26)
        self.brand_logo.setAlignment(Qt.AlignmentFlag.AlignCenter)
        brand.addWidget(self.brand_logo)
        brand_text = QVBoxLayout()
        brand_text.setSpacing(0)
        title = QLabel("Open Desktop Harness")
        title.setObjectName("brandTitle")
        sub = QLabel("Agent Desktop")
        sub.setObjectName("brandSub")
        brand_text.addWidget(title)
        brand_text.addWidget(sub)
        brand.addLayout(brand_text)
        brand.addStretch(1)
        layout.addLayout(brand)

        # ---- 新建会话 ----
        btn_new = QPushButton("  新建会话")
        btn_new.setObjectName("primary")
        btn_new.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_new.clicked.connect(self.new_conversation)
        btn_new._theme_icon = ("plus", 15, "accent_text")      # noqa: SLF001
        layout.addWidget(btn_new)

        # ---- 搜索 ----
        self.search_edit = QLineEdit()
        self.search_edit.setObjectName("searchEdit")
        self.search_edit.setPlaceholderText("搜索会话…")
        self.search_edit.textChanged.connect(self._filter_conversations)
        self._search_action = self.search_edit.addAction(
            T.theme_manager().icon("search", 14, T.color("text_faint")),
            QLineEdit.ActionPosition.LeadingPosition)
        layout.addWidget(self.search_edit)

        section = QLabel("会话")
        section.setObjectName("sectionLabel")
        layout.addWidget(section)

        self.conv_list = QListWidget()
        self.conv_list.setObjectName("convList")
        self.conv_list.setFrameShape(QFrame.Shape.NoFrame)
        self.conv_list.setVerticalScrollMode(QListWidget.ScrollMode.ScrollPerPixel)
        self.conv_list.setUniformItemSizes(False)
        layout.addWidget(self.conv_list, 1)

        # ---- 底部连接信息 ----
        conn_card = QFrame()
        conn_card.setObjectName("connCard")
        conn_lay = QHBoxLayout(conn_card)
        conn_lay.setContentsMargins(10, 8, 8, 8)
        conn_lay.setSpacing(9)
        self.conn_dot = QLabel()
        self.conn_dot.setFixedSize(10, 10)
        conn_lay.addWidget(self.conn_dot)
        text_lay = QVBoxLayout()
        text_lay.setSpacing(1)
        self.conn_state = QLabel("未配置接口")
        self.conn_state.setObjectName("brandTitle")
        self.conn_state.setStyleSheet("font-size: 12px;")
        self.local_hint = QLabel("")
        self.local_hint.setObjectName("connText")
        text_lay.addWidget(self.conn_state)
        text_lay.addWidget(self.local_hint)
        conn_lay.addLayout(text_lay, 1)
        layout.addWidget(conn_card)

        # ---- 底部操作 ----
        tools = QHBoxLayout()
        tools.setSpacing(2)
        btn_settings = T.make_icon_button("settings", "设置 (Ctrl+,)", 17)
        btn_settings.clicked.connect(self.open_settings)
        self.btn_theme = T.make_icon_button("sun", "切换深色 / 浅色主题", 17)
        self.btn_theme.clicked.connect(self._toggle_theme)
        btn_refresh = T.make_icon_button("refresh", "刷新会话列表 (F5)", 16)
        btn_refresh.clicked.connect(self.load_conversations)
        btn_clear = T.make_icon_button("trash", "清空当前视图", 16)
        btn_clear.clicked.connect(self.clear_view)
        for btn in (btn_settings, self.btn_theme, btn_refresh):
            tools.addWidget(btn)
        tools.addStretch(1)
        tools.addWidget(btn_clear)
        layout.addLayout(tools)
        return panel

    def _filter_conversations(self, _text: str = "") -> None:
        self._render_conversation_list()


    def _build_center_panel(self) -> QWidget:
        panel = QWidget()
        panel.setObjectName("chatContainer")
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        layout.addWidget(self._build_chat_header())

        # ---- 居中消息列 ----
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        wrapper = QWidget()
        wrapper_lay = QHBoxLayout(wrapper)
        wrapper_lay.setContentsMargins(24, 12, 24, 12)
        wrapper_lay.setSpacing(0)
        wrapper_lay.addStretch(0)

        column = QWidget()
        column.setMaximumWidth(CHAT_COLUMN_WIDTH)
        self.chat_layout = QVBoxLayout(column)
        self.chat_layout.setContentsMargins(0, 0, 0, 0)
        self.chat_layout.setSpacing(22)
        self.empty_state = self._build_empty_state()
        self.chat_layout.addWidget(self.empty_state)
        self.chat_layout.addStretch(1)

        wrapper_lay.addWidget(column, 1)
        wrapper_lay.addStretch(0)
        self.scroll.setWidget(wrapper)
        self.scroll.verticalScrollBar().rangeChanged.connect(self._autoscroll)
        layout.addWidget(self.scroll, 1)

        layout.addWidget(self._build_composer())
        return panel

    def _build_chat_header(self) -> QWidget:
        header = QFrame()
        header.setObjectName("chatHeader")
        lay = QHBoxLayout(header)
        lay.setContentsMargins(16, 9, 12, 9)
        lay.setSpacing(10)

        self.chat_title = QLabel(APP_NAME)
        self.chat_title.setObjectName("chatTitle")
        lay.addWidget(self.chat_title)

        self.header_pill = T.make_pill("新会话", "accent")
        lay.addWidget(self.header_pill)
        lay.addStretch(1)

        self.status_conn = QLabel("")
        self.status_conn.setObjectName("connText")
        self.status_conn.setMaximumWidth(280)
        lay.addWidget(self.status_conn)
        self.status_task = T.make_pill("就绪", "ok")
        lay.addWidget(self.status_task)

        self.btn_new_top = T.make_icon_button("plus", "新建会话 (Ctrl+N)", 17)
        self.btn_new_top.clicked.connect(self.new_conversation)
        self.btn_export = T.make_icon_button("download", "导出当前会话", 16)
        self.btn_export.clicked.connect(self.export_conversation)
        self.btn_panel = T.make_icon_button("panel", "折叠 / 展开检查器 (Ctrl+B)",
                                            17, checkable=True)
        self.btn_panel.setChecked(True)
        self.btn_panel.clicked.connect(self.toggle_inspector)
        self.btn_settings_top = T.make_icon_button("settings", "设置", 17)
        self.btn_settings_top.clicked.connect(self.open_settings)
        for btn in (self.btn_new_top, self.btn_export, self.btn_panel,
                    self.btn_settings_top):
            lay.addWidget(btn)
        return header

    def _build_empty_state(self) -> QWidget:
        box = QWidget()
        lay = QVBoxLayout(box)
        lay.setContentsMargins(6, 48, 6, 24)
        lay.setSpacing(10)
        lay.setAlignment(Qt.AlignmentFlag.AlignHCenter)

        self.empty_logo = QLabel()
        self.empty_logo.setFixedSize(48, 48)
        self.empty_logo.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(self.empty_logo, 0, Qt.AlignmentFlag.AlignHCenter)

        title = QLabel("今天想让 Agent 做什么？")
        title.setObjectName("emptyTitle")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(title)

        sub = QLabel("描述任务，我会调用 Dify 工作流，并在你的本机执行命令、回传真实结果。")
        sub.setObjectName("emptySub")
        sub.setAlignment(Qt.AlignmentFlag.AlignCenter)
        sub.setWordWrap(True)
        lay.addWidget(sub)
        lay.addSpacing(14)

        suggestions = [
            ("检查本机环境", "检查本机 Python / Git / Node 版本，并给出环境诊断报告。"),
            ("分析项目结构", "列出当前工作目录的目录树，并简要说明项目架构。"),
            ("运行测试", "在当前工作目录运行测试并汇总失败原因。"),
            ("整理 Git 状态", "查看 git status / 最近提交，总结当前改动。"),
        ]
        for label, prompt in suggestions:
            chip = QPushButton(label)
            chip.setObjectName("chipButton")
            chip.setCursor(Qt.CursorShape.PointingHandCursor)
            chip.setMinimumWidth(260)
            chip.clicked.connect(lambda _=False, p=prompt: self._use_suggestion(p))
            lay.addWidget(chip, 0, Qt.AlignmentFlag.AlignHCenter)
        return box

    def _use_suggestion(self, prompt: str) -> None:
        self.composer.set_text(prompt)
        self.composer.focus_input()

    # ================= Composer 输入区 =================
    def _build_composer(self) -> QWidget:
        holder = QWidget()
        lay = QHBoxLayout(holder)
        lay.setContentsMargins(24, 6, 24, 14)
        lay.setSpacing(0)

        column = QWidget()
        column.setMaximumWidth(CHAT_COLUMN_WIDTH)
        inner = QVBoxLayout(column)
        inner.setContentsMargins(0, 0, 0, 0)
        inner.setSpacing(8)

        # ---- 待发送附件 chips ----
        self.attach_chip = QFrame()
        self.attach_chip.setObjectName("attachChip")
        chip_lay = QHBoxLayout(self.attach_chip)
        chip_lay.setContentsMargins(10, 5, 6, 5)
        chip_lay.setSpacing(6)
        clip = QLabel()
        clip.setPixmap(T.theme_manager().icon(
            "paperclip", 13, T.color("text_muted")).pixmap(13, 13))
        chip_lay.addWidget(clip)
        self.attach_label = QLabel("")
        self.attach_label.setObjectName("attachChipText")
        chip_lay.addWidget(self.attach_label, 1)
        btn_drop = T.make_icon_button("x", "移除待发送附件", 12)
        btn_drop.setFixedSize(20, 20)
        btn_drop.clicked.connect(self._clear_attachments)
        chip_lay.addWidget(btn_drop)
        self.attach_chip.hide()
        inner.addWidget(self.attach_chip)

        # ---- 输入卡片 ----
        self.composer = Composer()
        self.composer.submit_requested.connect(lambda text: self.send_message(text))
        self.composer.stop_requested.connect(self.stop_response)
        self.composer.attach_btn.clicked.connect(self.upload_files)
        self.composer.set_skills(self._skill_descriptors())
        inner.addWidget(self.composer)

        hint = QLabel("Agent 请求执行命令前会弹窗确认 · 执行结果自动回传模型")
        hint.setObjectName("composerHint")
        hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        inner.addWidget(hint)

        # 兼容旧逻辑：self.input 指向 Composer 的文本框
        self.input = self.composer.edit
        self.btn_send = self.composer.send_btn
        self.btn_stop = self.composer.stop_btn

        lay.addStretch(0)
        lay.addWidget(column, 1)
        lay.addStretch(0)
        return holder

    def _clear_attachments(self) -> None:
        self.pending_files.clear()
        self._update_attach_label()
        self._log_exec("[attach] 已移除全部待发送附件")

    # ================= Skill =================
    def _skill_descriptors(self) -> List[Dict[str, str]]:
        """供输入框 @ 联想的 Skill 名称/描述列表（磁盘读取失败时返回空）。"""
        try:
            return [{"name": s.name, "description": s.description}
                    for s in self.skills.list_skills()]
        except Exception as exc:
            self._log_exec(f"[skills] 列表加载失败: {exc}")
            return []

    def _refresh_skills(self) -> None:
        """重载磁盘上的 Skill 并同步给输入框联想。"""
        try:
            self.skills = SkillStore(self.cfg.skills_dir)
            self.composer.set_skills(self._skill_descriptors())
        except Exception as exc:
            self._log_exec(f"[skills] 刷新失败: {exc}")

    def _apply_skills(self, text: str) -> tuple[str, str]:
        """从用户消息解析 @技能名：返回 (发给模型的消息, Skill 注入块)。

        - 移除已命中的 @提及，未知名 token 原样保留在消息中；
        - 命中的 Skill 内容以 <skill v3> 标签注入模型上下文。
        """
        if not text:
            return text, ""
        try:
            skills = self.skills.resolve_mentions(text)
            clean = SkillStore.strip_mentions(text, skills)
            block = SkillStore.build_context(skills)
            if skills:
                self._log_exec(
                    f"[skills] 调用 {len(skills)} 个："
                    + ", ".join(s.name for s in skills))
        except Exception as exc:
            self._log_exec(f"[skills] 解析失败: {exc}")
            return text, ""
        return clean, block

    # ================= 右侧检查器 =================
    def _build_right_panel(self) -> QWidget:
        panel = QFrame()
        panel.setObjectName("inspector")
        panel.setMinimumWidth(280)
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(12, 10, 8, 10)
        layout.setSpacing(8)

        head = QHBoxLayout()
        title = QLabel("检查器")
        title.setObjectName("inspectorTitle")
        head.addWidget(title)
        head.addStretch(1)
        btn_hide = T.make_icon_button("chevron_right", "折叠检查器 (Ctrl+B)", 14)
        btn_hide.clicked.connect(self.toggle_inspector)
        head.addWidget(btn_hide)
        layout.addLayout(head)

        self.right_tabs = QTabWidget()
        self.right_tabs.setObjectName("segmentTabs")
        self.right_tabs.setDocumentMode(True)

        self.workflow_panel = WorkflowPanel()
        self.right_tabs.addTab(self.workflow_panel, "工作流")

        self.exec_log = QPlainTextEdit()
        self.exec_log.setObjectName("logView")
        self.exec_log.setReadOnly(True)
        self.exec_log.setMaximumBlockCount(5000)
        mono = QFont(T.MONO_FAMILIES[0])
        mono.setStyleHint(QFont.StyleHint.Monospace)
        self.exec_log.setFont(mono)
        log_page = QWidget()
        log_lay = QVBoxLayout(log_page)
        log_lay.setContentsMargins(0, 4, 0, 4)
        log_lay.addWidget(self.exec_log, 1)
        self.right_tabs.addTab(log_page, "日志")

        info_page = QWidget()
        info_layout = QVBoxLayout(info_page)
        info_layout.setContentsMargins(0, 4, 0, 0)
        info_layout.setSpacing(8)
        self.app_info_view = QTextBrowser()
        self.app_info_view.setObjectName("logView")
        self.app_info_view.setOpenExternalLinks(True)
        info_layout.addWidget(self.app_info_view, 1)
        btn_info = QPushButton("  读取应用信息")
        btn_info.setObjectName("ghostButton")
        btn_info.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_info._theme_icon = ("refresh", 14, "text_muted")     # noqa: SLF001
        btn_info.clicked.connect(self.load_app_info)
        info_layout.addWidget(btn_info)
        self.right_tabs.addTab(info_page, "应用")

        layout.addWidget(self.right_tabs, 1)
        return panel

    def _autoscroll(self, _min: int, _max: int) -> None:
        """内容变长时，如果用户本来就在底部则自动跟随。"""
        if self._stick_bottom:
            QTimer.singleShot(0, lambda: self.scroll.verticalScrollBar().setValue(
                self.scroll.verticalScrollBar().maximum()))

    @property
    def _stick_bottom(self) -> bool:
        sb = self.scroll.verticalScrollBar()
        return sb.maximum() - sb.value() < 80

    # ================= 信号 / 启动 =================
    def _connect_signals(self) -> None:
        self.executor.sig_started.connect(self._on_cmd_started)
        self.executor.sig_output.connect(self._on_cmd_output)
        self.executor.sig_finished.connect(self._on_cmd_finished)

    def _startup(self) -> None:
        self.load_conversations()
        if not self.cfg.api_key:
            if self.conversation_id:
                self.load_conversation_messages(self.conversation_id)
            elif not self._has_bubbles():
                self._add_bubble(
                    "system",
                    "### 欢迎使用 Open Desktop Harness\n\n"
                    "点击左下角 **设置**（或按 `Ctrl+,`）在「接口」页选择调用方式并填写 "
                    "Base URL 与 API Key 即可开始对话。\n\n"
                    "支持 **Dify Service API** 与 **OpenAI 兼容模式**"
                    "（通义千问 Qwen / DeepSeek / Kimi / 智谱 GLM）。\n\n"
                    "无接口时仍可浏览本地历史会话。模型可通过 "
                    "```harness``` 协议下发本地命令，由客户端确认后执行并回传结果。")
            self._refresh_status()
            return
        if self.conversation_id:
            self.load_conversation_messages(self.conversation_id)
        else:
            self.load_app_info()

    def _current_conversation_title(self) -> str:
        entry = self._conversation_cache.get(self.conversation_id) or {}
        return str(entry.get("title") or "新会话")

    def _refresh_status(self) -> None:
        key = self.cfg.api_key
        masked = f"{key[:6]}…{key[-4:]}" if len(key) > 12 else ("未配置" if not key else "***")
        configured = bool(key)
        tm = T.theme_manager()
        self.conn_dot.setPixmap(
            tm.status_dot(tm.color("accent") if configured else tm.color("error"), 10))
        self.conn_state.setText("接口已配置" if configured else "未配置接口")
        self.local_hint.setText(
            f"{masked} · 历史 {len(self.history.conversations())} 条")
        if self.cfg.provider == "openai":
            model = (self.cfg.model or "").strip() or "未设模型"
            short_base = self.cfg.api_base.replace("https://", "").rstrip("/")
            self.status_conn.setText(f"OpenAI · {model} · {short_base} · {masked}")
            self.status_conn.setToolTip(
                f"调用方式: OpenAI 兼容模式\n接口: {self.cfg.api_base}\n"
                f"模型: {model}\nKey: {masked}\n工作目录: {self.cfg.effective_workdir}")
        else:
            short_base = self.cfg.api_base.replace("https://", "").rstrip("/")
            self.status_conn.setText(f"{short_base} · {masked}")
            self.status_conn.setToolTip(
                f"接口: {self.cfg.api_base}\nKey: {masked}\n"
                f"user: {self.cfg.user}\n工作目录: {self.cfg.effective_workdir}")
        self.chat_title.setText(self._current_conversation_title()
                                if self.conversation_id else APP_NAME)
        T.set_pill(self.header_pill,
                   "会话中" if self.conversation_id else "新会话", "accent")

    def _set_status(self, text: str, state: str = "") -> None:
        if not text:
            text, state = "就绪", "ok"
        T.set_pill(self.status_task, text, state)

    def _set_busy(self, busy: bool, text: str = "") -> None:
        self.composer.set_busy(busy)
        self._set_status(text, "warn" if busy else "ok")

    # ================= 气泡 / 日志 =================
    def _add_bubble(self, role: str, text: str = "", title: str = "",
                    markdown: bool = True) -> MessageBubble:
        bubble = MessageBubble(role=role, title=title, markdown=markdown)
        if text:
            bubble.set_text(text)
        self.empty_state.setVisible(False)
        self.chat_layout.insertWidget(self.chat_layout.count() - 1, bubble)
        QTimer.singleShot(0, self._scroll_to_bottom)
        return bubble

    def _has_bubbles(self) -> bool:
        for i in range(self.chat_layout.count()):
            item = self.chat_layout.itemAt(i)
            if item is not None and isinstance(item.widget(), MessageBubble):
                return True
        return False

    def _scroll_to_bottom(self) -> None:
        sb = self.scroll.verticalScrollBar()
        sb.setValue(sb.maximum())

    def _log_exec(self, text: str) -> None:
        stamp = time.strftime("%H:%M:%S")
        self.exec_log.appendPlainText(f"[{stamp}] {text}")

    def clear_view(self) -> None:
        for i in reversed(range(self.chat_layout.count())):
            item = self.chat_layout.itemAt(i)
            widget = item.widget() if item is not None else None
            if widget is None or widget is self.empty_state:
                continue
            self.chat_layout.takeAt(i)
            widget.hide()
            widget.setParent(None)
            widget.deleteLater()
        self.assistant_bubble = None
        self.active_tool_bubble = None
        self.loaded_conversation_id = ""
        self.empty_state.setVisible(not self._has_bubbles())
        self.workflow_panel.clear()

    # ================= 会话管理 =================
    def _run_api(self, func, *args, on_done=None, on_error=None, **kwargs) -> None:
        """在后台线程执行一次同步 API 调用。"""
        thread = QThread(self)
        worker = ApiWorker(func, *args, **kwargs)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)

        def default_error(message: str) -> None:
            self._set_status(f"接口错误: {message}", "danger")
            self._log_exec(f"[api-error] {message}")

        relay = _GuiRelay(on_done, on_error or default_error)
        worker.sig_done.connect(relay.done)
        worker.sig_error.connect(relay.error)
        relay.finished.connect(thread.quit)

        pair = (thread, worker, relay)
        relay.on_finished = lambda: self._drop_aux(pair)
        thread.finished.connect(relay.cleanup)
        self.aux_threads.append(pair)
        thread.start()

    def _drop_aux(self, pair) -> None:
        if pair in self.aux_threads:
            self.aux_threads.remove(pair)
        thread, worker = pair[0], pair[1]
        worker.deleteLater()
        thread.deleteLater()

    def _local_entries(self) -> Dict[str, Dict[str, Any]]:
        return {
            str(entry["id"]): {
                "id": str(entry["id"]),
                "title": str(entry.get("title") or "新会话"),
                "updated": int(entry.get("updated") or 0),
                "server": False,
            }
            for entry in self.history.conversations()
        }

    def load_conversations(self) -> None:
        """先渲染本地历史（无 Key / OpenAI 模式也可用），再合并 Dify 服务端会话。"""
        self._conversation_cache = self._local_entries()
        self._render_conversation_list()
        if not self.cfg.api_key:
            return
        if self.cfg.provider == "openai":
            return          # OpenAI 模式会话完全由本地 HistoryStore 维护
        self._run_api(self.client.conversations, "", 100,
                      on_done=self._on_conversations_loaded,
                      on_error=self._on_conversations_error)

    def _render_conversation_list(self) -> None:
        query = ""
        if hasattr(self, "search_edit"):
            query = self.search_edit.text().strip().lower()
        entries = [
            e for e in self._conversation_cache.values()
            if not query or query in e["title"].lower() or query in e["id"].lower()
        ]
        entries.sort(key=lambda e: e.get("updated") or 0, reverse=True)

        self.conv_list.clear()
        self._conv_rows.clear()

        if not entries:
            item = QListWidgetItem()
            item.setFlags(Qt.ItemFlag.NoItemFlags)
            item.setSizeHint(QSize(0, 54))
            label = QLabel("没有匹配的会话" if query else "暂无历史会话")
            label.setObjectName("convEmpty")
            label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self.conv_list.addItem(item)
            self.conv_list.setItemWidget(item, label)
            self._refresh_status()
            return

        group = ""
        for entry in entries:
            entry_group = _group_label(int(entry.get("updated") or 0))
            if entry_group != group:
                group = entry_group
                header = QListWidgetItem()
                header.setFlags(Qt.ItemFlag.NoItemFlags)
                header.setSizeHint(QSize(0, 28))
                label = QLabel(group)
                label.setObjectName("sectionLabel")
                label.setContentsMargins(11, 6, 4, 2)
                self.conv_list.addItem(header)
                self.conv_list.setItemWidget(header, label)

            row = _ConversationRow(entry)
            row.clicked.connect(self.open_conversation)
            row.delete_requested.connect(self.delete_conversation_by_id)
            item = QListWidgetItem()
            item.setData(Qt.ItemDataRole.UserRole, entry["id"])
            item.setSizeHint(row.sizeHint())
            item.setToolTip(
                f"{entry['id']}\n更新于 {_human_time(int(entry.get('updated') or 0))}")
            self.conv_list.addItem(item)
            self.conv_list.setItemWidget(item, row)
            self._conv_rows[entry["id"]] = row

        self._sync_conversation_selection()
        self._refresh_status()

    def _sync_conversation_selection(self) -> None:
        for cid, row in self._conv_rows.items():
            row.set_selected(cid == self.conversation_id)
        if not self.conversation_id:
            self.conv_list.setCurrentItem(None)
            self.conv_list.clearSelection()
            return
        for i in range(self.conv_list.count()):
            item = self.conv_list.item(i)
            if item.data(Qt.ItemDataRole.UserRole) == self.conversation_id:
                self.conv_list.blockSignals(True)
                self.conv_list.setCurrentItem(item)
                self.conv_list.blockSignals(False)
                self.conv_list.scrollToItem(item)
                return

    def _on_conversations_loaded(self, data: Any) -> None:
        items = data.get("data") if isinstance(data, dict) else []
        cache = self._local_entries()
        for conv in items or []:
            cid = str(conv.get("id") or "")
            if not cid:
                continue
            entry = cache.setdefault(cid, {"id": cid, "server": False})
            entry["title"] = str(conv.get("name") or entry.get("title") or "新会话")
            entry["updated"] = (_parse_ts(conv.get("updated_at"))
                                or int(entry.get("updated") or 0))
            entry["server"] = True
        self._conversation_cache = cache
        self._render_conversation_list()

    def _on_conversations_error(self, message: str) -> None:
        self._log_exec(f"[conversations-error] {message}")
        self._refresh_status()
        self._render_conversation_list()

    def _title_for(self, cid: str) -> str:
        entry = self._conversation_cache.get(cid) or {}
        return str(entry.get("title") or "新会话")

    def _remember_user_turn(self, cid: str) -> None:
        """新会话在首个事件拿到 conversation_id 后补记用户消息与标题。"""
        text, self.turn_user_text = self.turn_user_text, ""
        if cid and text:
            self.history.append(cid, "user", text)

    def open_conversation(self, cid: str) -> None:
        cid = str(cid or "")
        if not cid:
            return
        if cid == self.conversation_id and self.loaded_conversation_id == cid:
            return
        self.load_conversation_messages(cid)

    def load_conversation_messages(self, cid: str) -> None:
        self.clear_view()
        self.conversation_id = cid
        self.loaded_conversation_id = ""
        self.protocol_injected = True       # 历史会话中已包含协议提示
        self.answer_text = ""
        self.agent_steps = 0
        self.command_queue.clear()
        self.round_results.clear()
        self.executed_fingerprints.clear()
        self.cfg.last_conversation_id = cid
        self.cfg.save()
        self._sync_conversation_selection()
        self._refresh_status()

        # 先展示本地缓存，界面无需等待网络
        local = self.history.messages(cid)
        if local:
            self._render_message_dicts(local)
            self.loaded_conversation_id = cid
        else:
            self._add_bubble("system", "正在加载历史消息…")

        if not self.cfg.api_key:
            if not local:
                self._render_local_history(cid)
            return
        if self.cfg.provider == "openai":
            # OpenAI 模式只有本地缓存，无需向服务端拉取消息
            if not local:
                self._add_bubble("system", "（该会话暂无本地消息）")
            self.loaded_conversation_id = cid
            self._refresh_status()
            self._scroll_to_bottom()
            return
        self._run_api(self.client.messages, cid, "", 100,
                      on_done=lambda data: self._on_messages_loaded(cid, data),
                      on_error=lambda msg: self._on_messages_error(cid, msg))

    def _render_message_dicts(self, messages: List[Dict[str, Any]]) -> None:
        for msg in messages:
            role = str(msg.get("role") or "")
            content = str(msg.get("content") or "")
            if role:
                if content:
                    self._add_bubble(role, content, markdown=role != "tool")
                continue
            # Dify /messages 返回结构
            query = str(msg.get("query") or "")
            answer = str(msg.get("answer") or "")
            if query:
                self._add_bubble("user", query)
            if answer:
                bubble = self._add_bubble("assistant", answer)
                resources = msg.get("retriever_resources") or []
                if resources:
                    bubble.set_meta("引用: " + ", ".join(
                        str(r.get("document_name") or r.get("dataset_name") or "")
                        for r in resources))

    def _on_messages_loaded(self, cid: str, data: Any) -> None:
        if cid != self.conversation_id:
            return
        messages = data.get("data") if isinstance(data, dict) else None
        if not messages:
            self._render_local_history(cid)
            return
        self.clear_view()
        self._render_message_dicts(messages)
        if not self._has_bubbles():
            self._add_bubble("system", "（该会话暂无消息）")
        self.loaded_conversation_id = cid
        self._refresh_status()
        self._scroll_to_bottom()

    def _on_messages_error(self, cid: str, message: str) -> None:
        self._log_exec(f"[messages-error] {message}")
        if cid == self.conversation_id:
            self._render_local_history(cid)

    def _render_local_history(self, cid: str) -> None:
        if cid != self.conversation_id:
            return
        self.clear_view()
        msgs = self.history.messages(cid)
        if not msgs:
            self._add_bubble("system", "（该会话暂无本地缓存，且接口不可用）")
        else:
            self._render_message_dicts(msgs)
        self.loaded_conversation_id = cid
        self._refresh_status()
        self._scroll_to_bottom()

    def on_conversation_clicked(self, item: QListWidgetItem) -> None:
        cid = str(item.data(Qt.ItemDataRole.UserRole) or "")
        self.open_conversation(cid)


    def new_conversation(self) -> None:
        self.clear_view()
        self.conversation_id = ""
        self.protocol_injected = False
        self.agent_steps = 0
        self.answer_text = ""
        self.command_queue.clear()
        self.round_results.clear()
        self.executed_fingerprints.clear()
        self.pending_files.clear()
        self._update_attach_label()
        self.cfg.last_conversation_id = ""
        self.cfg.save()
        self._sync_conversation_selection()
        self._refresh_status()
        self.load_app_info()

    def delete_conversation(self, cid: str = "") -> None:
        """删除会话；cid 为空时删除当前会话。"""
        cid = str(cid or self.conversation_id)
        if not cid:
            QMessageBox.information(self, "删除会话", "当前没有选中的会话。")
            return
        ret = QMessageBox.question(
            self, "删除会话",
            f"确认删除会话 {cid} ？（同时清除本地缓存）")
        if ret != QMessageBox.StandardButton.Yes:
            return
        was_current = cid == self.conversation_id
        self.history.remove(cid)
        self._conversation_cache.pop(cid, None)
        if was_current:
            self.new_conversation()
        self._render_conversation_list()

        if not self.cfg.api_key or self.cfg.provider == "openai":
            return

        def after_done(_data: Any) -> None:
            self.load_conversations()

        def after_error(message: str) -> None:
            self._log_exec(f"[delete-error] {message}")
            self._render_conversation_list()

        self._run_api(self.client.delete_conversation, cid,
                      on_done=after_done, on_error=after_error)

    def delete_conversation_by_id(self, cid: str) -> None:
        self.delete_conversation(cid)

    def rename_conversation(self) -> None:
        if not self.conversation_id:
            QMessageBox.information(self, "重命名会话", "当前没有选中的会话。")
            return
        from PySide6.QtWidgets import QInputDialog
        name, ok = QInputDialog.getText(self, "重命名会话", "新标题：")
        if not ok or not name.strip():
            return
        cid, title = self.conversation_id, name.strip()
        self.history.set_title(cid, title)
        entry = self._conversation_cache.setdefault(
            cid, {"id": cid, "server": False})
        entry["title"] = title
        entry["updated"] = int(time.time())
        self._render_conversation_list()
        if not self.cfg.api_key or self.cfg.provider == "openai":
            return
        self._run_api(self.client.rename_conversation, cid, title,
                      on_done=lambda _d: self.load_conversations(),
                      on_error=lambda msg: self._log_exec(
                          f"[rename-error] {msg}"))

    def export_conversation(self) -> None:
        path, _selected = QFileDialog.getSaveFileName(
            self, "导出会话", "dify_conversation.md",
            "Markdown (*.md);;文本文件 (*.txt)")
        if not path:
            return
        lines = [f"# Dify 会话导出 - {time.strftime('%Y-%m-%d %H:%M:%S')}",
                 f"\nconversation_id: `{self.conversation_id or '(未创建)'}`\n"]
        for i in range(self.chat_layout.count() - 1):
            widget = self.chat_layout.itemAt(i).widget()
            if isinstance(widget, MessageBubble):
                lines.append(f"\n## {widget.title_label.text()}\n\n{widget.text()}\n")
        try:
            with open(path, "w", encoding="utf-8") as fp:
                fp.write("\n".join(lines))
        except Exception as exc:
            QMessageBox.critical(self, "导出失败", str(exc))
            return
        QMessageBox.information(self, "导出完成", f"已保存到:\n{path}")


    # ================= 应用信息 / 设置 =================
    def load_app_info(self) -> None:
        if not self.cfg.api_key or self.cfg.provider == "openai":
            return

        def fetch() -> Dict[str, Any]:
            client = DifyClient(self.cfg)
            out: Dict[str, Any] = {}
            for name, func in (("info", client.info), ("parameters", client.parameters)):
                try:
                    out[name] = func()
                except Exception as exc:
                    out[name] = {"error": str(exc)}
            return out

        self._run_api(fetch, on_done=self._on_app_info)

    def _on_app_info(self, data: Dict[str, Any]) -> None:
        info = data.get("info") or {}
        params = data.get("parameters") or {}
        self.app_info_view.setPlainText(json.dumps(data, ensure_ascii=False, indent=2))

        if isinstance(info, dict) and info.get("name"):
            self.setWindowTitle(f"{APP_NAME} — {info.get('name')} [{info.get('mode', '')}]")

        opening = str(params.get("opening_statement") or "").strip()
        if opening and not self.conversation_id and not self._has_bubbles():
            self._add_bubble("assistant", opening, title="开场白")

        suggestions = params.get("suggested_questions") or []
        if suggestions:
            self._add_bubble("system", "建议问题：\n" + "\n".join(
                f"- {s}" for s in suggestions))

        names = _extract_variable_names(params.get("user_input_form"))
        missing = [n for n in names if n not in (self.cfg.inputs or {})]
        if missing:
            for name in missing:
                self.cfg.inputs[name] = ""
            self.cfg.save()
            self._add_bubble("system",
                             f"检测到 App 变量：{', '.join(names)}；"
                             "已补入 inputs，请在「设置 → 应用变量」中填写值。")

    def open_settings(self) -> None:
        dialog = SettingsDialog(self.cfg, self)
        if dialog.exec():
            self.client = DifyClient(self.cfg)
            self.executor.cfg = self.cfg
            tm = T.theme_manager()
            tm.set_theme(theme=self.cfg.ui_theme, accent=self.cfg.ui_accent)
            self._refresh_icons()
            self._refresh_status()
            self.load_conversations()
            self._refresh_skills()
            self._log_exec("[settings] 配置已更新并保存")

    def open_config_dir(self) -> None:
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices
        QDesktopServices.openUrl(
            QUrl.fromLocalFile(os.path.dirname(self.cfg.config_path)))

    def show_about(self) -> None:
        QMessageBox.about(
            self, "关于",
            f"<b>{APP_NAME}</b><br/>"
            "基于 PySide6 (LGPL) 的 AI 桌面客户端，"
            "支持 Dify Service API 与 OpenAI 兼容模式"
            "（Qwen / DeepSeek / Kimi / GLM），流式对话、会话持久化、"
            "Dify 文件上传与工作流节点跟踪，"
            "并可把模型下发的命令在本机受控执行。<br/><br/>"
            f"调用方式: {'OpenAI 兼容模式' if self.cfg.provider == 'openai' else 'Dify Service API'}"
            f"<br/>接口: {self.cfg.api_base}<br/>配置文件: {self.cfg.config_path}")

    def show_protocol_help(self) -> None:
        QMessageBox.information(
            self, "Harness 协议",
            "模型在回答中输出如下代码块即可触发本机执行：\n\n"
            "```harness\n"
            '{"command": "python -V", "cwd": ".", "timeout": 60, '
            '"reason": "检查 Python 版本"}\n'
            "```\n\n"
            "• 默认每条命令都会弹窗确认，可在「设置 → 安全规则」中配置允许/禁止正则；\n"
            "• 执行结果会以 <harness_execution_result> 包裹自动回传给 Dify 继续推理；\n"
            "• 也支持直接执行 ```bash / ```powershell 代码块（可在设置中关闭）；\n"
            "• Python 脚本请用隔离沙箱执行，避免污染本机 Python 环境：\n"
            "```harness\n"
            '{"language": "python", "script": "print(1 + 1)", "timeout": 60, '
            '"reason": "示例"}\n'
            "```\n"
            "  或直接输出 ```python 代码块；沙箱默认禁止写入沙箱外路径、联网与子进程。\n"
            "• 需要检查屏幕 / 界面 / 任务实时状态时，模型可下发「截屏」动作（不执行命令）：\n"
            "```harness\n"
            '{"action": "screenshot", "region": "full", '
            '"reason": "检查界面状态"}\n'
            "```\n"
            "  截图保存到本地，并随下一轮结果以图片形式回传给模型继续分析。\n"
            "• 「工具 → 手动执行本地命令 / 手动执行 Python 脚本」可跳过模型直接运行。")

    def show_skill_help(self) -> None:
        QMessageBox.information(
            self, "Skill 使用说明",
            "仿照 Claude Code 的 Agent Skills：\n\n"
            "• 在输入框输入「@」会弹出 Skill 列表，用方向键选择、Enter/Tab 插入，"
            "输入关键字可过滤；\n"
            "• 可一次输入多个 @技能名 同时调用多个 Skill；\n"
            "• 发送后，对应 SKILL.md 的内容会以 <skill v3> 标签注入模型，"
            "并提示模型严格按 Skill 的步骤执行；\n"
            "• Skill 管理：在「设置 → Skill」标签页可以查看、预览、新建、编辑、删除；\n"
            "• 存储：配置目录 skills/<技能名>/SKILL.md（Markdown，"
            "头部含 name/description frontmatter），支持外部工具直接添加。")

    # ================= 发送消息 =================
    def send_message(self, text: str = "",
                     files: Optional[List[Dict[str, Any]]] = None,
                     extra_inputs: Optional[Dict[str, Any]] = None) -> None:
        """发送消息（Dify SSE 流式 / OpenAI SSE 流式）。files 为空时使用待发送附件。"""
        if not text:
            text = self.composer.text()
            if text:
                self.composer.set_text("")
        attach = list(files) if files is not None else list(self.pending_files)
        if not text and not attach:
            return
        # ---- Skill：解析 @提及，SKILL.md 注入模型上下文，命中 token 从消息移除 ----
        model_text, skill_block = self._apply_skills(text)
        if model_text and skill_block:
            model_text = f"{model_text}\n\n{skill_block}"
        elif skill_block:
            model_text = skill_block
        if not self.cfg.api_key:
            self.pending_user_text = text or ""
            if text:
                self.composer.set_text(text)
            QMessageBox.warning(self, "未配置",
                                "请先在「设置 → 接口」中填写 Base URL 与 API Key。")
            self.open_settings()
            if not self.cfg.api_key and self.pending_user_text:
                self.composer.set_text(self.pending_user_text)
            return
        if self.chat_worker is not None:
            self._add_bubble("system", "上一条请求仍在进行中，请等待完成或点击「停止」。")
            return
        if self.cfg.provider == "openai" and attach \
                and not self.cfg.openai_allow_images:
            QMessageBox.warning(
                self, "未启用图片附件",
                "OpenAI 兼容模式支持把本地图片作为多模态附件发送，"
                "但“允许图片附件”已在设置中关闭。")
            self.pending_files.clear()
            self._update_attach_label()
            if not text:
                return

        self._add_bubble("user", text or "(仅附件)")
        self.pending_files.clear()
        self._update_attach_label()
        if text:
            if self.cfg.provider == "openai":
                # OpenAI 模式会话 ID 在 _build_openai_payload 内生成，
                # 用户消息由该方法负责落库，避免首条消息写进空会话。
                self.turn_user_text = ""
            elif self.conversation_id:
                self.history.append(self.conversation_id, "user", text)
            else:
                self.turn_user_text = text

        if self.cfg.provider == "openai":
            payload = self._build_openai_payload(model_text, attach)
        else:
            payload = self.client.build_payload(
                query=self._inject_protocol(model_text),
                conversation_id=self.conversation_id,
                inputs=extra_inputs,
                files=attach or None)

        self.workflow_panel.clear()
        self.answer_text = ""
        self.task_id = ""
        self.message_id = ""
        self.active_spec = None
        self.active_tool_bubble = None
        self.assistant_bubble = self._add_bubble("assistant", "")
        self._set_busy(True, "生成中…")

        self.chat_thread = QThread(self)
        worker = ChatWorker(self.cfg, payload)
        worker.moveToThread(self.chat_thread)
        self.chat_thread.started.connect(worker.run)
        worker.sig_event.connect(self._on_event)
        worker.sig_error.connect(self._on_stream_error)
        worker.sig_done.connect(self._on_stream_done)
        self.chat_worker = worker
        self.chat_thread.start()
        self._log_exec(f"[send] provider={self.cfg.provider} "
                       f"conv={self.conversation_id or '(new)'} "
                       f"files={len(attach)} query={text[:60]!r}")

    def _new_local_conversation_id(self) -> str:
        """OpenAI 模式没有服务端会话，会话 ID 由本地生成并持久化。"""
        return f"openai_{uuid.uuid4().hex[:16]}"

    def _build_openai_payload(self, text: str,
                             files: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
        """OpenAI 兼容模式：组装 /chat/completions 所需字段。

        - 首轮在 system 位置注入 Harness 协议提示词（与 Dify 的 query 前缀等价）
        - 历史消息通过 ``OpenAIClient.make_messages`` 转换（跳过 tool 角色）
        - 本地图片附件以 ``content: [{type:text}, {type:image_url, url: data:...}]``
          多模态结构发送（需模型支持 vision）；非图片附件读取少量文本随消息附带
        - conversation_id 由本地生成，无服务端对齐需求
        """
        cid = self.conversation_id
        if not cid:
            cid = self._new_local_conversation_id()
            self.conversation_id = cid
            self.cfg.last_conversation_id = cid
            self.cfg.save()
        messages: List[Dict[str, Any]] = []
        if self.cfg.prepend_system_prompt:
            hint = (self.cfg.system_prompt or "").strip()
            if hint and not self.protocol_injected:
                messages.append({"role": "system", "content": hint})
        self.protocol_injected = True
        messages.extend(OpenAIClient.make_messages(self.history.messages(cid)))
        user_msg, image_note = self._make_openai_user_message(text or "(请继续)", files or [])
        messages.append(user_msg)
        self.history.append(cid, "user", (text or "(请继续)") + image_note)
        return {
            "provider": "openai",
            "messages": messages,
            "model": self.cfg.model or "",
            "conversation_id": cid,
            "response_mode": "blocking",      # OpenAI 恒定流式，blocking 字段仅为对齐 Dify
        }

    def _make_openai_user_message(self, text: str,
                                  files: List[Dict[str, Any]]) -> tuple[Dict[str, Any], str]:
        """把文本 + 本地附件转成 OpenAI 多模态 user 消息。

        返回 (message, image_note)，image_note 用于落历史记录的图片提示说明。
        """
        refs = [f for f in (files or []) if f.get("_local_path")]
        parts: List[Dict[str, Any]] = [{"type": "text", "text": text}]
        image_note = ""
        images: List[str] = []
        for ref in refs:
            local = str(ref.get("_local_path") or "")
            if not os.path.isfile(local):
                continue
            if self.cfg.openai_allow_images and is_image_path(local):
                data_url = encode_image_data_url(local)
                if data_url is None:
                    image_note += f"\n[图片 {os.path.basename(local)} 超过大小限制，未编码]"
                    images.append(str(os.path.basename(local)))
                    continue
                parts.append({"type": "text",
                              "text": f"\n[图片附件 {os.path.basename(local)}]:"})
                parts.append({"type": "image_url", "image_url": {"url": data_url}})
                images.append(str(os.path.basename(local)))
            else:
                # 非图片 / 关闭图片时：读取文件前段文本作为上下文
                try:
                    with open(local, "r", encoding="utf-8", errors="ignore") as fp:
                        snippet = fp.read(4000)
                except OSError:
                    snippet = ""
                if snippet.strip():
                    parts.append({"type": "text",
                                  "text": f"\n[附件 {os.path.basename(local)}]:\n{snippet}"})
        if images:
            image_note = "\n[已附加图片: " + ", ".join(images) + "]"
        content: Any = parts if len(parts) > 1 else text  # 无有效附件时保持纯文本消息
        if not self.cfg.openai_allow_images:
            content = text               # 未开启图片时一律回退纯文本（含非图片附件文本）
        return {"role": "user", "content": content}, image_note

    def _inject_protocol(self, text: str) -> str:
        """首轮把 Harness 协议提示词拼在 query 前面。"""
        if not self.cfg.prepend_system_prompt:
            return text
        hint = (self.cfg.system_prompt or "").strip()
        if not hint or self.protocol_injected:
            return text
        self.protocol_injected = True
        return f"{hint}\n\n---\n\n{text}"

    def stop_response(self) -> None:
        if self.executor.busy:
            self.executor.cancel()
            self._log_exec("[stop] 已终止本地命令")
        if self.chat_worker is not None:
            self._log_exec("[stop] 请求停止生成…")
            self._set_status("停止中…", "warn")
            self._run_api(self.chat_worker.request_cancel,
                          on_done=lambda _d: None,
                          on_error=lambda msg: self._log_exec(f"[stop-error] {msg}"))

    def _cleanup_chat(self) -> None:
        thread, worker = self.chat_thread, self.chat_worker
        self.chat_thread, self.chat_worker = None, None
        if thread is not None:
            thread.quit()
            thread.wait(3000)
            if worker is not None:
                worker.deleteLater()
            thread.deleteLater()

    def _update_attach_label(self) -> None:
        if not self.pending_files:
            self.attach_chip.hide()
            self.attach_label.setText("")
            return
        names = ", ".join(str(f.get("name") or f.get("upload_file_id") or "?")[:32]
                          for f in self.pending_files)
        self.attach_label.setText(f"待发送附件 {len(self.pending_files)} 个：{names}")
        self.attach_label.setToolTip(names)
        self.attach_chip.show()

    # ================= SSE 事件处理 =================
    WORKFLOW_EVENTS = ("workflow_started", "node_started", "node_finished",
                       "workflow_finished", "parallel_branch_started",
                       "parallel_branch_finished")

    def _on_event(self, event: Dict[str, Any]) -> None:
        etype = str(event.get("event") or "")
        cid = str(event.get("conversation_id") or "")
        if cid and cid != self.conversation_id:
            self.conversation_id = cid
            self.cfg.last_conversation_id = cid
            self.cfg.save()
            self._remember_user_turn(cid)
            self._refresh_status()
        if event.get("task_id"):
            self.task_id = str(event["task_id"])
        if event.get("message_id"):
            self.message_id = str(event["message_id"])

        if etype in self.WORKFLOW_EVENTS or etype in ("message_end", "error"):
            try:
                self.workflow_panel.handle_event(event)
            except Exception as exc:                      # noqa: BLE001
                self._log_exec(f"[panel-error] {etype}: {exc}")

        handler = getattr(self, "_ev_" + etype.replace("-", "_"), None)
        if handler is None:
            if etype not in ("ping", "tts_message", "tts_message_end"):
                self._log_exec(f"[event] {etype}")
            return
        try:
            handler(event)
        except Exception as exc:                          # noqa: BLE001
            self._log_exec(f"[event-error] {etype}: {exc}")

    def _ev_message(self, event: Dict[str, Any]) -> None:
        answer = event.get("answer")
        if not answer:
            return
        self.answer_text += str(answer)
        if self.assistant_bubble is not None:
            self.assistant_bubble.set_text(self.answer_text)
            self._scroll_to_bottom()

    def _ev_message_replace(self, event: Dict[str, Any]) -> None:
        answer = event.get("answer")
        if answer is None:
            return
        self.answer_text = str(answer)
        if self.assistant_bubble is not None:
            self.assistant_bubble.set_text(self.answer_text)

    def _ev_message_file(self, event: Dict[str, Any]) -> None:
        url = event.get("url")
        if url and self.assistant_bubble is not None:
            self.assistant_bubble.append_text(
                f"\n\n[生成的文件: {event.get('type', 'image')}]({url})\n")

    def _ev_agent_message(self, event: Dict[str, Any]) -> None:
        self._ev_message(event)

    def _ev_agent_thought(self, event: Dict[str, Any]) -> None:
        thought = str(event.get("thought") or "")
        tool = str(event.get("tool") or "")
        if (thought or tool) and self.assistant_bubble is not None:
            self.assistant_bubble.append_text(f"\n> 🤖 Agent {tool}: {thought}\n")
        self._log_exec(f"[agent] {tool} {thought[:120]}")

    def _ev_message_end(self, event: Dict[str, Any]) -> None:
        metadata = event.get("metadata") or {}
        usage = metadata.get("usage") or event.get("usage") or {}
        bits: List[str] = []
        if usage.get("total_tokens"):
            bits.append(f"tokens={usage.get('total_tokens')}")
        if usage.get("total_price"):
            bits.append(f"费用={usage.get('total_price')}{usage.get('currency', '')}")
        resources = metadata.get("retriever_resources") or []
        if resources:
            names = [str(r.get("document_name") or r.get("dataset_name") or "")
                     for r in resources]
            bits.append("引用=" + ", ".join(n for n in names if n))
        if bits and self.assistant_bubble is not None:
            self.assistant_bubble.set_meta(" · ".join(bits))

    def _ev_error(self, event: Dict[str, Any]) -> None:
        message = event.get("message") or "未知错误"
        code = event.get("code") or event.get("status") or ""
        if self.assistant_bubble is not None:
            self.assistant_bubble.append_text(
                f"\n\n**接口错误**: {message} ({code})")
            self.assistant_bubble.set_meta(f"error: {code}")
        self._log_exec(f"[error] {code} {message}")

    def _ev_harness_cancelled(self, _event: Dict[str, Any]) -> None:
        if self.assistant_bubble is not None:
            self.assistant_bubble.set_meta("已停止生成")
        self._log_exec("[cancelled] 生成已停止")

    def _on_stream_error(self, message: str, code: str) -> None:
        self._log_exec(f"[stream-error] {code}: {message}")
        if self.assistant_bubble is not None:
            self.assistant_bubble.append_text(f"\n\n**请求失败**: {message} ({code})")
            self.assistant_bubble.set_meta(f"error: {code}")
        self._set_status(f"错误: {code}", "danger")




    # ---- 工作流事件 ----
    def _ev_workflow_started(self, event: Dict[str, Any]) -> None:
        data = event.get("data") if isinstance(event.get("data"), dict) else {}
        run_id = event.get("workflow_run_id") or data.get("id") or ""
        self.workflow_run_id = str(run_id)
        self._set_status("工作流执行中…", "warn")
        self._log_exec(f"[workflow] started run_id={run_id}")

    def _ev_node_started(self, event: Dict[str, Any]) -> None:
        data = event.get("data") if isinstance(event.get("data"), dict) else {}
        title = data.get("title") or data.get("node_type") or "node"
        self._set_status(f"节点执行中: {title}", "warn")

    def _ev_node_finished(self, event: Dict[str, Any]) -> None:
        data = event.get("data") if isinstance(event.get("data"), dict) else {}
        if data.get("error"):
            self._log_exec(f"[node-error] {data.get('title')}: {data.get('error')}")

    def _ev_workflow_finished(self, event: Dict[str, Any]) -> None:
        data = event.get("data") if isinstance(event.get("data"), dict) else {}
        status = str(data.get("status") or "unknown")
        self._set_status(f"工作流结束: {status}",
                         "ok" if status in ("succeeded", "success") else "danger")
        self._log_exec(f"[workflow] finished status={status} "
                       f"steps={data.get('total_steps')} tokens={data.get('total_tokens')}")
        outputs = data.get("outputs")
        if isinstance(outputs, dict) and outputs:
            if not self.answer_text.strip():
                for key in ("answer", "text", "result", "output"):
                    value = outputs.get(key)
                    if isinstance(value, str) and value.strip():
                        self.answer_text = value
                        if self.assistant_bubble is not None:
                            self.assistant_bubble.set_text(value)
                        break
            if self.assistant_bubble is not None:
                self.assistant_bubble.set_meta(
                    f"workflow {status} · steps={data.get('total_steps')} · "
                    f"tokens={data.get('total_tokens')} · {data.get('elapsed_time')}s")
        if data.get("error") and self.assistant_bubble is not None:
            self.assistant_bubble.append_text(f"\n\n**工作流错误**: {data.get('error')}")

    # ---- 流结束 ----
    def _on_stream_done(self, state: Dict[str, Any]) -> None:
        self._cleanup_chat()
        cid = str(state.get("conversation_id") or "")
        if cid and cid != self.conversation_id:
            self.conversation_id = cid
            self.cfg.last_conversation_id = cid
            self.cfg.save()
            self._remember_user_turn(cid)
        if state.get("task_id"):
            self.task_id = str(state["task_id"])

        answer = str(state.get("answer") or "") or self.answer_text
        self.answer_text = answer
        if answer and self.assistant_bubble is not None and not self.assistant_bubble.text():
            self.assistant_bubble.set_text(answer)
        if state.get("cancelled") and self.assistant_bubble is not None:
            self.assistant_bubble.set_meta("已停止生成")

        self._refresh_status()
        if answer.strip():
            self.history.append(self.conversation_id, "assistant", answer)
        if self.cfg.provider == "openai" and cid:
            self._ensure_local_title(cid)
        self._after_answer(answer)
        self.load_conversations()

    def _ensure_local_title(self, cid: str) -> None:
        """OpenAI 模式没有服务端 auto_generate_name，用第一条用户消息生成标题。"""
        entries = {entry["id"]: entry for entry in self.history.conversations()}
        title = str((entries.get(cid) or {}).get("title") or "").strip()
        if title and title != "新会话":
            return
        for msg in self.history.messages(cid):
            if msg.get("role") == "user":
                content = str(msg.get("content") or "").strip()
                if content:
                    title = content.replace("\n", " ")[:24]
                    break
        if not title:
            title = f"会话 {str(cid)[-8:]}"
        self.history.set_title(cid, title)

    # ================= Harness 命令闭环 =================
    def _after_answer(self, answer: str) -> None:
        """解析模型回复中的命令并进入执行闭环。"""
        specs = parse_commands(
            answer,
            extract_fenced_code=self.cfg.extract_fenced_code,
            extract_python=(self.cfg.sandbox_enabled
                            and self.cfg.sandbox_extract_python_fenced),
            max_commands=self.cfg.max_commands_per_message)
        fresh: List[CommandSpec] = []
        for spec in specs:
            if spec.fingerprint in self.executed_fingerprints:
                continue
            self.executed_fingerprints.add(spec.fingerprint)
            fresh.append(spec)
        if not fresh:
            self._end_turn()
            return
        self.command_queue = fresh
        self.round_results = []
        listing = "\n".join(
            f"{i + 1}. `{s.one_liner}`" + (f" — {s.reason}" if s.reason else "")
            for i, s in enumerate(fresh))
        self._add_bubble("system", f"检测到 {len(fresh)} 条待执行命令：\n\n{listing}")
        self._log_exec(f"[harness] 解析到 {len(fresh)} 条命令")
        QTimer.singleShot(0, self._next_command)

    def _next_command(self) -> None:
        if not self.command_queue:
            if self.round_results and self.cfg.auto_feedback and self.conversation_id:
                self._send_feedback()
            else:
                if self.round_results and not self.cfg.auto_feedback:
                    self._add_bubble("system", "已关闭自动回传，执行结果不会发送给 Dify。")
                self._end_turn()
            return
        if self.agent_steps >= self.cfg.max_agent_steps:
            self._add_bubble("system",
                             f"已达到最大闭环轮数 {self.cfg.max_agent_steps}，"
                             f"剩余 {len(self.command_queue)} 条命令不再执行。")
            self.command_queue.clear()
            if self.round_results and self.cfg.auto_feedback and self.conversation_id:
                self._send_feedback()
            else:
                self._end_turn()
            return

        spec = self.command_queue.pop(0)
        decision = self.executor.check_policy(spec)
        self.active_spec = spec
        cwd = self.executor.preview_cwd(spec)
        self.active_tool_bubble = self._add_bubble(
            "tool", title=f"命令 #{self.agent_steps + 1} · {spec.source}", markdown=False)
        label = ("screenshot" if spec.is_screenshot
                 else ("python-sandbox" if spec.is_python else "shell"))
        self.active_tool_bubble.append_text(
            f"$ {spec.command}\nmode: {label}\ncwd: {cwd}\ntimeout: {spec.timeout}s\n"
            + (f"reason: {spec.reason}\n" if spec.reason else ""))

        if not decision["allowed"]:
            self.active_tool_bubble.append_text(f"\n✖ 已拒绝：{decision['reason']}")
            self.active_tool_bubble.set_meta("denied")
            self._record_result(spec, {
                "status": "denied", "exit_code": None, "cwd": cwd,
                "kind": spec.kind, "language": spec.language,
                "sandbox_dir": cwd if spec.is_python else "",
                "elapsed": 0.0, "stdout": "", "stderr": decision["reason"]})
            return
        if decision["needs_confirm"] and not self._ask_confirm(spec, decision["reason"]):
            self.active_tool_bubble.append_text("\n⏭ 用户取消执行")
            self.active_tool_bubble.set_meta("cancelled by user")
            self._record_result(spec, {
                "status": "cancelled", "exit_code": None, "cwd": cwd,
                "kind": spec.kind, "language": spec.language,
                "sandbox_dir": cwd if spec.is_python else "",
                "elapsed": 0.0, "stdout": "", "stderr": "用户取消执行"})
            return

        self.agent_steps += 1
        self._set_busy(True, f"执行命令 {self.agent_steps}/{self.cfg.max_agent_steps}")
        self.executor.run(spec)

    def _ask_confirm(self, spec: CommandSpec, reason: str) -> bool:
        cwd = self.executor.preview_cwd(spec)
        if spec.is_screenshot:
            title = "确认截取屏幕"
            header = f"模型请求截取当前屏幕以检查任务执行状态（{reason}）："
            meta = (f"截图保存目录: {os.path.dirname(self.cfg.config_path)}\\screenshots\\\n"
                    "截图会以图片形式回传给模型，用于它继续分析执行结果")
            caption = "截屏动作"
        elif spec.is_python:
            title = "确认执行 Python 沙箱脚本"
            header = f"模型请求在隔离的 Python 沙箱中执行脚本（{reason}）："
            meta = (f"沙箱目录: {cwd}\n超时: {spec.timeout}s\n"
                    "每次运行使用独立目录；默认禁止写入沙箱外路径、联网与子进程")
            caption = "脚本内容"
        else:
            title = "确认执行本地命令"
            header = f"模型请求在本机执行命令（{reason}）："
            meta = f"工作目录: {cwd}\n超时: {spec.timeout}s"
            caption = "命令内容"
        if spec.reason:
            meta = f"{meta}\n说明: {spec.reason}"
        # 使用可滚动对话框而不是 QMessageBox：超长脚本会把 QMessageBox
        # 撑出屏幕，导致底部按钮点不到。
        return confirm_command(
            self, title=title, header=header, code=spec.command,
            meta=meta, caption=caption, question="是否允许执行该脚本？"
            if spec.is_python else "是否允许执行该命令？")

    def _record_result(self, spec: CommandSpec, result: Dict[str, Any]) -> None:
        """记录一条命令结果并推进队列。"""
        spec.status = str(result.get("status") or "unknown")
        spec.result = dict(result)
        self.round_results.append({"spec": spec, "result": result})
        self.history.append(self.conversation_id, "tool",
                            build_report(spec, result, self.cfg.max_output_chars))
        self.active_spec = None
        self.active_tool_bubble = None
        QTimer.singleShot(0, self._next_command)

    # ---- 执行器回调 ----
    def _on_cmd_started(self, info: Dict[str, Any]) -> None:
        if self.active_tool_bubble is not None:
            mode = "python-sandbox" if info.get("kind") == "python" else info.get("shell")
            self.active_tool_bubble.set_meta(
                f"running · {mode} · {info.get('cwd')}")
        self._set_status(f"执行中: {str(info.get('command'))[:60]}", "warn")
        self._log_exec(f"[exec-start] shell={info.get('shell')} cwd={info.get('cwd')} "
                       f"cmd={info.get('command')}")

    def _on_cmd_output(self, text: str, channel: str) -> None:
        if self.active_tool_bubble is not None:
            self.active_tool_bubble.append_text(text)
        tail = str(text).strip()
        if tail:
            self._log_exec(f"[{channel}] {tail[:300]}")

    def _on_cmd_finished(self, result: Dict[str, Any]) -> None:
        spec, bubble = self.active_spec, self.active_tool_bubble
        status = str(result.get("status") or "unknown")
        if bubble is not None:
            bubble.set_meta(f"{status} · exit={result.get('exit_code')} · "
                            f"{result.get('elapsed')}s")
            if not str(result.get("stdout") or "").strip() \
                    and not str(result.get("stderr") or "").strip():
                bubble.append_text("\n(无输出)")
            # 截屏动作：把截图缩略图直接显示在工具气泡里；大图同时进入反馈附件
            screen_path = str(result.get("screenshot_path") or "")
            if screen_path and os.path.isfile(screen_path):
                bubble.append_image(screen_path)
        self._log_exec(f"[exec-done] {status} exit={result.get('exit_code')} "
                       f"{result.get('command')}")
        if spec is None:                       # 手动执行，不进入闭环
            self._set_busy(False, "就绪")
            return
        self._record_result(spec, result)

    def _send_feedback(self) -> None:
        """把本轮命令的真实执行结果回传给模型，形成 Agent 闭环。

        - Dify 模式：以新 query 发送给同一会话
        - OpenAI 模式：以新的 user 消息追加（tool 角色不会被历史转换包含）；
          本轮产生的截图会以图片附件（base64 多模态）随反馈一起回传，让模型
          可以“看”到屏幕 / 界面状态后继续任务
        """
        reports = [build_report(item["spec"], item["result"], self.cfg.max_output_chars)
                   for item in self.round_results]
        count = len(reports)
        attach: List[Dict[str, Any]] = []
        if self.cfg.provider == "openai" and self.cfg.openai_allow_images:
            for item in self.round_results:
                path = str(item["result"].get("screenshot_path") or "")
                if path and os.path.isfile(path):
                    attach.append({"_local_path": path,
                                   "name": os.path.basename(path),
                                   "type": "image", "kind": "local"})
        self.round_results = []
        self._log_exec(f"[feedback] 回传 {count} 条执行结果，"
                       f"截图 {len(attach)} 张")
        self._add_bubble("system",
                         f"↩ 已将 {count} 条执行结果回传给模型"
                         + (f"（含 {len(attach)} 张截图）" if attach else "")
                         + "，等待继续…")
        self.send_message("\n\n".join(reports), files=attach or None)

    def _end_turn(self) -> None:
        self.command_queue.clear()
        self.round_results = []
        self.active_spec = None
        self.active_tool_bubble = None
        self._set_busy(False, "就绪")

    # ================= 文件上传 / 手动命令 =================
    def upload_files(self) -> None:
        if self.cfg.provider == "openai":
            # OpenAI 兼容模式：本地附件直接拿到路径，图片以 base64 多模态内容随下一条
            # 消息发送，不经过任何服务端上传接口。
            self._pick_local_files()
            return
        if not self.cfg.api_key:
            QMessageBox.warning(self, "未配置", "请先在设置中填写 API Key。")
            return
        paths, _selected = QFileDialog.getOpenFileNames(
            self, "选择要上传的文件", self.cfg.effective_workdir)
        if not paths:
            return
        self._set_status(f"上传中 {len(paths)} 个文件…", "warn")
        thread = QThread(self)
        worker = UploadWorker(self.cfg, paths)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        relay = _GuiRelay(
            lambda data: self._on_upload_done(data),
            lambda msg: self._log_exec(f"[upload-error] {msg}"),
            quit_on_error=False,
        )
        worker.sig_done.connect(relay.done)
        worker.sig_error.connect(relay.error)
        relay.finished.connect(thread.quit)
        pair = (thread, worker, relay)
        relay.on_finished = lambda: self._drop_aux(pair)
        thread.finished.connect(relay.cleanup)
        self.aux_threads.append(pair)
        thread.start()

    def _pick_local_files(self) -> None:
        """OpenAI 兼容模式的“上传”按钮：本地文件选择，不做服务端上传。

        - 图片（png/jpg/gif/webp/bmp）→ 随下一条消息以 base64 多模态内容发送；
        - 其他文件 → 读取前 4000 字符作为文本片段随消息附带；
        - 由 ``openai_allow_images`` 设置统一开关（关闭时图片也按文本附件处理）。
        """
        if not self.cfg.openai_allow_images:
            QMessageBox.warning(
                self, "未启用图片附件",
                "OpenAI 兼容模式未开启“允许把本地图片作为附件发送”。\n"
                "请在「设置 → OpenAI 兼容模式 → 多模态」中开启后重试。")
            return
        dialog = QFileDialog(self, "选择要附带的本地文件（图片将以 base64 多模态发送）",
                             self.cfg.effective_workdir)
        dialog.setFileMode(QFileDialog.FileMode.ExistingFiles)
        dialog.setNameFilter("图片/文件 (*.png *.jpg *.jpeg *.gif *.webp *.bmp;*.*)")
        paths = dialog.selectedFiles() if dialog.exec() else []
        if not paths:
            return
        refs: List[Dict[str, Any]] = []
        for path in paths:
            refs.append({
                "_local_path": path,
                "name": os.path.basename(path),
                "type": "image" if is_image_path(path) else "file",
                "kind": "local",
            })
        self.pending_files.extend(refs)
        self._update_attach_label()
        n_images = sum(1 for f in refs if f["type"] == "image")
        self._set_status(f"已选择 {len(refs)} 个本地文件", "ok")
        self._add_bubble(
            "system",
            f"已选择 {len(refs)} 个本地文件（图片 {n_images} 个）。\n"
            "下一条消息会以 OpenAI 多模态内容发送图片（base64），"
            "不经过服务端上传。")
        self._log_exec("[attach] OpenAI 本地附件: "
                       + ", ".join(str(f["_local_path"]) for f in refs))

    def _on_upload_done(self, data: Dict[str, Any]) -> None:
        refs = []
        for item in data.get("files") or []:
            local = str(item.get("_local_path") or "")
            upload_id = str(item.get("id") or "")
            if not upload_id:
                continue
            refs.append(DifyClient.make_local_file_ref(local, upload_id))
            refs[-1]["name"] = os.path.basename(local)
            self._log_exec(f"[upload] ok {local} -> {upload_id}")
        self.pending_files.extend(refs)
        self._update_attach_label()
        self._set_status(f"上传完成 {len(refs)} 个文件", "ok")
        if refs:
            self._add_bubble("system", "附件已上传，将在下一条消息中随 query 一起发送。")

    def manual_command(self) -> None:
        from PySide6.QtWidgets import QInputDialog
        command, ok = QInputDialog.getMultiLineText(
            self, "手动执行本地命令",
            "命令（将使用设置中的 shell 与工作目录执行）：", "")
        if not ok or not command.strip():
            return
        timeout, ok2 = QInputDialog.getInt(self, "超时", "超时秒数：",
                                           self.cfg.command_timeout, 1, 2147483647)
        if not ok2:
            return
        spec = CommandSpec(command=command.strip(), cwd=".", timeout=int(timeout),
                           reason="用户手动执行", source="manual", raw=command.strip())
        self.active_spec = None            # 不进入 Agent 闭环
        self.active_tool_bubble = self._add_bubble(
            "tool", title="手动命令", markdown=False)
        self.active_tool_bubble.append_text(f"$ {spec.command}\n")
        self._set_busy(True, "执行手动命令…")
        self.executor.run(spec)

    def manual_python_script(self) -> None:
        """手动把一段 Python 脚本交给沙箱执行（不经过模型）。"""
        from PySide6.QtWidgets import QInputDialog
        if not self.cfg.sandbox_enabled:
            QMessageBox.information(
                self, "Python 沙箱已关闭",
                "请先在「设置 → Python 沙箱」中启用沙箱。")
            return
        script, ok = QInputDialog.getMultiLineText(
            self, "手动执行 Python 脚本（隔离沙箱）",
            "脚本内容（在独立解释器与独立目录中执行）：\n", "")
        if not ok or not script.strip():
            return
        timeout, ok2 = QInputDialog.getInt(self, "超时", "超时秒数：",
                                           self.cfg.command_timeout, 1, 2147483647)
        if not ok2:
            return
        spec = CommandSpec(command=script.strip(), cwd=".", timeout=int(timeout),
                           reason="用户手动执行（Python 沙箱）", kind="python",
                           source="manual", raw=script.strip())
        self.active_spec = None            # 不进入 Agent 闭环
        self.active_tool_bubble = self._add_bubble(
            "tool", title="手动 Python 脚本（沙箱）", markdown=False)
        self.active_tool_bubble.append_text(f"$ {spec.command}\n")
        self._set_busy(True, "执行 Python 沙箱脚本…")
        self.executor.run(spec)

    def open_sandbox_dir(self) -> None:
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices
        path = sandbox_runs_dir(self.cfg)
        try:
            os.makedirs(path, exist_ok=True)
        except OSError as exc:
            QMessageBox.warning(self, "无法创建沙箱目录", f"{path}\n{exc}")
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(path))

    # ================= 生命周期 =================
    def closeEvent(self, event) -> None:                     # noqa: N802
        try:
            self.cfg.window_geometry = bytes(
                self.saveGeometry().toBase64()).decode("ascii")
            self.cfg.last_conversation_id = self.conversation_id
            self.cfg.save()
        except Exception as exc:                             # noqa: BLE001
            print(f"[main] 保存窗口状态失败: {exc}")

        if self.chat_worker is not None:
            try:
                self.chat_worker.request_cancel()
            except Exception:                                # noqa: BLE001
                pass
        if self.executor.busy:
            self.executor.cancel()
        self._cleanup_chat()
        for thread, _worker in list(self.aux_threads):
            thread.quit()
            thread.wait(2000)
        try:
            self.history.flush()
        except Exception:                                    # noqa: BLE001
            pass
        super().closeEvent(event)
