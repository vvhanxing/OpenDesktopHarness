"""设置对话框：接口（Dify / OpenAI 兼容）、应用变量 inputs、Harness 执行策略、安全规则、协议提示词、Skill 管理。"""
from __future__ import annotations

import os
from typing import Any, Dict, List, Optional

from PySide6.QtCore import Qt, QThread
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox,
                               QFileDialog, QFormLayout, QHBoxLayout, QHeaderView,
                               QLabel, QLineEdit, QListWidget, QListWidgetItem,
                               QMessageBox, QPlainTextEdit, QPushButton, QSpinBox,
                               QSplitter, QStackedWidget, QTabWidget,
                               QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

from ..config import DEFAULT_SYSTEM_PROMPT, OPENAI_PROVIDER_PRESETS, AppConfig
from ..dify_client import DifyClient
from ..openai_client import OpenAIClient
from ..skills import CREATE_TEMPLATE, SKILL_FILE, Skill, SkillStore
from ..workers import ApiWorker


def _extract_variable_names(user_input_form: Any) -> List[str]:
    """从 /parameters 的 user_input_form 中抽取变量名。"""
    names: List[str] = []
    for item in user_input_form or []:
        if not isinstance(item, dict):
            continue
        for _field_type, field_def in item.items():
            if isinstance(field_def, dict) and field_def.get("variable"):
                names.append(str(field_def["variable"]))
    return names


class SettingsDialog(QDialog):
    def __init__(self, cfg: AppConfig, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.cfg = cfg
        self._thread: Optional[QThread] = None
        self._worker: Optional[ApiWorker] = None
        self.setWindowTitle("设置")
        self.resize(780, 640)

        root = QVBoxLayout(self)
        self.tabs = QTabWidget()
        root.addWidget(self.tabs)
        self.tabs.addTab(self._build_api_tab(), "接口")
        self.tabs.addTab(self._build_inputs_tab(), "应用变量 inputs")
        self.tabs.addTab(self._build_harness_tab(), "Harness 执行")
        self.tabs.addTab(self._build_sandbox_tab(), "Python 沙箱")
        self.tabs.addTab(self._build_security_tab(), "安全规则")
        self.tabs.addTab(self._build_skills_tab(), "Skill")
        self.tabs.addTab(self._build_prompt_tab(), "协议提示词")
        self.tabs.addTab(self._build_appearance_tab(), "外观")

        self.test_result = QLabel("")
        self.test_result.setObjectName("testResult")
        self.test_result.setWordWrap(True)
        root.addWidget(self.test_result)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                                   | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self._on_accept)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

    # ---------------- Tab 1: 接口 ----------------
    def _build_api_tab(self) -> QWidget:
        page = QWidget()
        root = QVBoxLayout(page)
        root.setContentsMargins(12, 4, 12, 12)

        # 调用方式切换
        prov_row = QHBoxLayout()
        prov_row.addWidget(QLabel("调用方式"))
        self.provider_combo = QComboBox()
        self.provider_combo.addItem("Dify Service API", "dify")
        self.provider_combo.addItem("OpenAI 兼容模式", "openai")
        idx = self.provider_combo.findData(str(self.cfg.provider or "dify"))
        self.provider_combo.setCurrentIndex(idx if idx >= 0 else 0)
        self.provider_combo.currentIndexChanged.connect(self._on_provider_changed)
        prov_row.addWidget(self.provider_combo, 1)
        root.addLayout(prov_row)

        self.provider_stack = QStackedWidget()

        # ---------- Dify 页 ----------
        dify_page = QWidget()
        form = QFormLayout(dify_page)
        form.setContentsMargins(0, 4, 0, 0)

        self.base_url = QLineEdit(self.cfg.base_url)
        self.base_url.setPlaceholderText("https://ookoo.is.panasonic.cn/v1")
        form.addRow("接口 Base URL", self.base_url)

        key_row = QHBoxLayout()
        self.api_key = QLineEdit(self.cfg.api_key)
        self.api_key.setEchoMode(QLineEdit.EchoMode.Password)
        self.api_key.setPlaceholderText("app-xxxxxxxx（Service API Key）")
        self.show_key = QPushButton("显示")
        self.show_key.setCheckable(True)
        self.show_key.toggled.connect(
            lambda on: self.api_key.setEchoMode(
                QLineEdit.EchoMode.Normal if on else QLineEdit.EchoMode.Password))
        key_row.addWidget(self.api_key, 1)
        key_row.addWidget(self.show_key)
        form.addRow("API Key", key_row)

        self.user = QLineEdit(self.cfg.user)
        form.addRow("用户标识 user", self.user)

        self.response_mode = QComboBox()
        self.response_mode.addItems(["streaming", "blocking"])
        self.response_mode.setCurrentText(self.cfg.response_mode)
        form.addRow("响应模式", self.response_mode)

        self.workflow_id = QLineEdit(self.cfg.workflow_id)
        self.workflow_id.setPlaceholderText("可选：指定工作流版本 UUID，留空使用已发布版本")
        form.addRow("workflow_id", self.workflow_id)

        self.verify_ssl = QCheckBox("校验 HTTPS 证书 (verify_ssl)")
        self.verify_ssl.setChecked(self.cfg.verify_ssl)
        form.addRow("", self.verify_ssl)

        self.auto_name = QCheckBox("自动生成会话标题 (auto_generate_name)")
        self.auto_name.setChecked(self.cfg.auto_generate_name)
        form.addRow("", self.auto_name)

        self.trace_id = QCheckBox("自动附带 trace_id / X-Trace-Id 头")
        self.trace_id.setChecked(self.cfg.enable_trace_id)
        form.addRow("", self.trace_id)
        self.provider_stack.addWidget(dify_page)

        # ---------- OpenAI 兼容页 ----------
        oa_page = QWidget()
        oa_form = QFormLayout(oa_page)
        oa_form.setContentsMargins(0, 4, 0, 0)

        self.oa_preset = QComboBox()
        for preset in OPENAI_PROVIDER_PRESETS:
            self.oa_preset.addItem(str(preset["name"]), dict(preset))
        current_base = (self.cfg.openai_base_url or "").strip().rstrip("/")
        preset_idx = self.oa_preset.findData(
            next((p for p in OPENAI_PROVIDER_PRESETS
                  if (p["base_url"] or "").strip().rstrip("/") == current_base), None))
        oa_form.addRow("服务商预设", self.oa_preset)

        self.oa_base_url = QLineEdit(self.cfg.openai_base_url)
        self.oa_base_url.setPlaceholderText(
            "https://dashscope.aliyuncs.com/compatible-mode/v1（OpenAI 兼容端点）")
        oa_form.addRow("接口 Base URL", self.oa_base_url)

        oa_key_row = QHBoxLayout()
        self.oa_api_key = QLineEdit(self.cfg.api_key)
        self.oa_api_key.setEchoMode(QLineEdit.EchoMode.Password)
        self.oa_api_key.setPlaceholderText("sk-xxxxxxxx（模型服务商密钥）")
        self.oa_show_key = QPushButton("显示")
        self.oa_show_key.setCheckable(True)
        self.oa_show_key.toggled.connect(
            lambda on: self.oa_api_key.setEchoMode(
                QLineEdit.EchoMode.Normal if on else QLineEdit.EchoMode.Password))
        oa_key_row.addWidget(self.oa_api_key, 1)
        oa_key_row.addWidget(self.oa_show_key)
        oa_form.addRow("API Key", oa_key_row)

        self.oa_model = QLineEdit(self.cfg.model)
        self.oa_model.setPlaceholderText("qwen-vl-plus / qwen-plus / deepseek-chat / moonshot-v1-autos / glm-4-flash")
        oa_form.addRow("模型 Model", self.oa_model)

        self.oa_allow_images = QCheckBox(
            "允许把本地图片作为 base64 多模态附件发送（需模型支持 vision，"
            "如 qwen-vl / glm-4v；纯文本模型请关闭）")
        self.oa_allow_images.setChecked(self.cfg.openai_allow_images)
        oa_form.addRow("", self.oa_allow_images)

        note = QLabel("OpenAI 兼容模式适用于通义千问 Qwen、DeepSeek、Kimi (Moonshot)、\n"
                      "智谱 GLM 等主流模型；会话与执行结果由客户端本地维护。\n"
                      "“上传”= 本地文件选择：图片以 data URL 随消息发送，不经过服务端上传。\n"
                      "开启“模型可请求截屏”后，模型执行任务时可自主截屏并检查界面状态。")
        note.setWordWrap(True)
        note.setStyleSheet("color: #888;")
        oa_form.addRow("", note)
        self.provider_stack.addWidget(oa_page)

        # 必须等 oa_base_url / oa_model 创建完成后，再首次触发预设填充，
        # 否则 setCurrentIndex 立即触发 _apply_oa_preset 会访问尚未创建的控件。
        self.oa_preset.currentIndexChanged.connect(self._apply_oa_preset)
        self.oa_preset.setCurrentIndex(preset_idx if preset_idx >= 0 else 0)

        root.addWidget(self.provider_stack, 1)

        # ---------- 公共配置 ----------
        self.verify_ssl = QCheckBox("校验 HTTPS 证书 (verify_ssl)")
        self.verify_ssl.setChecked(self.cfg.verify_ssl)
        root.addWidget(self.verify_ssl)

        to_row = QHBoxLayout()
        self.connect_timeout = QSpinBox()
        self.connect_timeout.setRange(1, 300)
        self.connect_timeout.setValue(int(self.cfg.connect_timeout))
        self.connect_timeout.setSuffix(" s")
        self.read_timeout = QSpinBox()
        self.read_timeout.setRange(5, 3600)
        self.read_timeout.setValue(int(self.cfg.read_timeout))
        self.read_timeout.setSuffix(" s")
        to_row.addWidget(QLabel("连接超时"))
        to_row.addWidget(self.connect_timeout)
        to_row.addWidget(QLabel("读取超时"))
        to_row.addWidget(self.read_timeout)
        to_row.addStretch(1)
        root.addLayout(to_row)

        self.test_btn = QPushButton("测试连接")
        self.test_btn.clicked.connect(self._test_connection)
        root.addWidget(self.test_btn)

        self._on_provider_changed()
        return page

    def _on_provider_changed(self, *_args) -> None:
        provider = str(self.provider_combo.currentData() or "dify")
        self.provider_stack.setCurrentIndex(0 if provider == "dify" else 1)
        if hasattr(self, "tabs"):
            self.tabs.setTabEnabled(1, provider != "openai")  # 应用变量仅 Dify 有效
        if hasattr(self, "test_result"):
            self.test_result.setText("")

    def _apply_oa_preset(self, *_args) -> None:
        preset = self.oa_preset.currentData() or {}
        if preset.get("base_url"):
            self.oa_base_url.setText(str(preset["base_url"]))
        if preset.get("model"):
            self.oa_model.setText(str(preset["model"]))

    # ---------------- 连接测试 ----------------
    def _snapshot_cfg(self) -> AppConfig:
        """把界面当前值写入临时配置，用于测试连接。"""
        snap = AppConfig.from_dict(self.cfg.to_dict())
        snap.provider = str(self.provider_combo.currentData() or "dify")
        snap.verify_ssl = self.verify_ssl.isChecked()
        snap.connect_timeout = self.connect_timeout.value()
        snap.read_timeout = self.read_timeout.value()
        if snap.provider == "openai":
            snap.openai_base_url = self.oa_base_url.text().strip()
            snap.api_key = self.oa_api_key.text().strip()
            snap.model = self.oa_model.text().strip()
        else:
            snap.base_url = self.base_url.text().strip() or snap.base_url
            snap.api_key = self.api_key.text().strip()
            snap.user = self.user.text().strip() or "desktop-harness-user"
            snap.response_mode = self.response_mode.currentText()
            snap.workflow_id = self.workflow_id.text().strip()
            snap.auto_generate_name = self.auto_name.isChecked()
            snap.enable_trace_id = self.trace_id.isChecked()
        return snap

    def _test_connection(self) -> None:
        snap = self._snapshot_cfg()
        if not snap.api_key:
            QMessageBox.warning(self, "缺少 API Key", "请先填写 API Key 再测试连接。")
            return
        self._test_mode = snap.provider
        if snap.provider == "openai":
            client = OpenAIClient(snap)
            job = client.models
            self.test_result.setText(f"正在请求 GET {client.base}/models …")
        else:
            client = DifyClient(snap)
            job = client.parameters
            self.test_result.setText("正在请求 /parameters …")
        self.test_btn.setEnabled(False)
        self._thread = QThread(self)
        self._worker = ApiWorker(job)
        self._worker.moveToThread(self._thread)
        self._thread.started.connect(self._worker.run)
        self._worker.sig_done.connect(self._on_test_done)
        self._worker.sig_error.connect(self._on_test_error)
        self._worker.sig_done.connect(self._thread.quit)
        self._worker.sig_error.connect(self._thread.quit)
        self._thread.start()

    def _on_test_done(self, result: Any) -> None:
        self.test_btn.setEnabled(True)
        if getattr(self, "_test_mode", "dify") == "openai":
            self._on_openai_test_done(result)
            return
        data = result if isinstance(result, dict) else {}
        variables = _extract_variable_names(data.get("user_input_form"))
        text = f"✅ 连接成功。App 定义变量: {', '.join(variables) if variables else '无'}"
        opening = str(data.get("opening_statement") or "").strip().replace("\n", " ")
        if opening:
            text += f"\n开场白: {opening[:120]}"
        upload = data.get("file_upload") or {}
        if upload:
            image_cfg = upload.get("image") or {}
            if image_cfg.get("enabled"):
                text += f"\n文件上传: 已启用（数量上限 {upload.get('file', {}).get('upload_file_types') or image_cfg.get('number_limits', '')}）"
        self.test_result.setText(text)
        if variables:
            existing = {k for k, _v in self._read_inputs_table()}
            for name in variables:
                if name not in existing:
                    self._add_input_row(name, "")

    def _on_openai_test_done(self, result: Any) -> None:
        data = result if isinstance(result, dict) else {}
        items = data.get("data") or []
        ids = [str(m.get("id")) for m in items if isinstance(m, dict) and m.get("id")]
        shown = ", ".join(ids[:12]) + (" …" if len(ids) > 12 else "")
        self.test_result.setText(
            f"✅ 连接成功。可用模型: {shown if shown else '未知（响应为空）'}")

    def _on_test_error(self, message: str) -> None:
        self.test_btn.setEnabled(True)
        self.test_result.setText(f"❌ 连接失败: {message}")

    # ---------------- Tab 2: 应用变量 ----------------
    def _build_inputs_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.addWidget(QLabel("对应 Dify App「开始节点」定义的变量，随每次请求放入 inputs 字段："))

        self.inputs_table = QTableWidget(0, 2)
        self.inputs_table.setHorizontalHeaderLabels(["变量名 (key)", "值 (value)"])
        self.inputs_table.horizontalHeader().setSectionResizeMode(
            0, QHeaderView.ResizeMode.ResizeToContents)
        self.inputs_table.horizontalHeader().setSectionResizeMode(
            1, QHeaderView.ResizeMode.Stretch)
        for key, value in (self.cfg.inputs or {}).items():
            self._add_input_row(str(key), "" if value is None else str(value))
        layout.addWidget(self.inputs_table, 1)

        btns = QHBoxLayout()
        add_btn = QPushButton("新增变量")
        add_btn.clicked.connect(lambda: self._add_input_row("", ""))
        del_btn = QPushButton("删除选中")
        del_btn.clicked.connect(self._remove_input_row)
        reload_btn = QPushButton("从服务器加载变量名")
        reload_btn.clicked.connect(self._load_variables_from_server)
        btns.addWidget(add_btn)
        btns.addWidget(del_btn)
        btns.addWidget(reload_btn)
        btns.addStretch(1)
        layout.addLayout(btns)
        return page

    def _add_input_row(self, key: str, value: str) -> None:
        row = self.inputs_table.rowCount()
        self.inputs_table.insertRow(row)
        self.inputs_table.setItem(row, 0, QTableWidgetItem(key))
        self.inputs_table.setItem(row, 1, QTableWidgetItem(value))

    def _remove_input_row(self) -> None:
        rows = {i.row() for i in self.inputs_table.selectedItems()}
        for row in sorted(rows, reverse=True):
            self.inputs_table.removeRow(row)

    def _read_inputs_table(self) -> List[tuple]:
        items: List[tuple] = []
        for row in range(self.inputs_table.rowCount()):
            key_item = self.inputs_table.item(row, 0)
            val_item = self.inputs_table.item(row, 1)
            key = (key_item.text().strip() if key_item else "")
            if not key:
                continue
            items.append((key, val_item.text() if val_item else ""))
        return items

    def _load_variables_from_server(self) -> None:
        snap = self._snapshot_cfg()
        if snap.provider == "openai":
            QMessageBox.information(
                self, "仅 Dify 模式", "应用变量 inputs 仅在使用 Dify Service API 时生效。")
            return
        if not snap.api_key:
            QMessageBox.warning(self, "缺少 API Key", "请先填写 API Key。")
            return
        try:
            data = DifyClient(snap).parameters()
        except Exception as exc:
            QMessageBox.critical(self, "加载失败", str(exc))
            return
        names = _extract_variable_names(data.get("user_input_form"))
        if not names:
            QMessageBox.information(self, "无变量", "该 App 未定义任何输入变量。")
            return
        existing = {k for k, _v in self._read_inputs_table()}
        for name in names:
            if name not in existing:
                self._add_input_row(name, "")
        self.test_result.setText(f"✅ 已同步变量: {', '.join(names)}")


    # ---------------- Tab 3: Harness 执行 ----------------
    def _build_harness_tab(self) -> QWidget:
        page = QWidget()
        form = QFormLayout(page)
        form.setContentsMargins(12, 12, 12, 12)

        wd_row = QHBoxLayout()
        self.workdir = QLineEdit(self.cfg.workdir)
        self.workdir.setPlaceholderText("命令执行的根工作目录，留空为程序启动目录")
        browse = QPushButton("浏览…")
        browse.clicked.connect(self._pick_workdir)
        wd_row.addWidget(self.workdir, 1)
        wd_row.addWidget(browse)
        form.addRow("工作目录", wd_row)

        self.shell = QComboBox()
        self.shell.addItems(["auto", "powershell", "cmd", "bash"])
        self.shell.setCurrentText(self.cfg.shell)
        form.addRow("Shell", self.shell)

        self.command_timeout = QSpinBox()
        self.command_timeout.setRange(1, 2147483647)  # 不设实际上限
        self.command_timeout.setValue(int(self.cfg.command_timeout))
        self.command_timeout.setSuffix(" s")
        form.addRow("默认命令超时", self.command_timeout)

        self.max_commands = QSpinBox()
        self.max_commands.setRange(1, 10)
        self.max_commands.setValue(int(self.cfg.max_commands_per_message))
        form.addRow("单条回答最多执行命令数", self.max_commands)

        self.max_steps = QSpinBox()
        self.max_steps.setRange(1, 1000)
        self.max_steps.setValue(int(self.cfg.max_agent_steps))
        form.addRow("命令闭环最大轮数", self.max_steps)

        self.max_output = QSpinBox()
        self.max_output.setRange(1000, 300000)
        self.max_output.setSingleStep(1000)
        self.max_output.setValue(int(self.cfg.max_output_chars))
        self.max_output.setSuffix(" 字符")
        form.addRow("回传模型的最大输出", self.max_output)

        self.auto_execute = QCheckBox("自动执行命令，无需每次确认（谨慎开启）")
        self.auto_execute.setChecked(self.cfg.auto_execute)
        form.addRow("", self.auto_execute)

        self.auto_feedback = QCheckBox("执行完成后自动把结果回传给 Dify 继续对话")
        self.auto_feedback.setChecked(self.cfg.auto_feedback)
        form.addRow("", self.auto_feedback)

        self.extract_fenced = QCheckBox("同时从 ```bash/```powershell 等代码块提取命令")
        self.extract_fenced.setChecked(self.cfg.extract_fenced_code)
        form.addRow("", self.extract_fenced)

        self.ai_screenshot = QCheckBox(
            "允许模型通过 harness 协议请求截屏：截图会以图片回传给模型，\n"
            "让它在执行任务时自主检查屏幕 / 界面 / 执行状态")
        self.ai_screenshot.setChecked(self.cfg.ai_screenshot_enabled)
        form.addRow("", self.ai_screenshot)
        return page

    def _pick_workdir(self) -> None:
        path = QFileDialog.getExistingDirectory(self, "选择工作目录",
                                                self.workdir.text() or "")
        if path:
            self.workdir.setText(path)

    # ---------------- Tab 4: Python 沙箱 ----------------
    def _build_sandbox_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(8)

        intro = QLabel(
            "Agent 生成的 Python 脚本只在独立解释器进程与独立运行目录中执行，"
            "不会读写或污染用户本机的 Python 环境。默认禁止网络、子进程与 ctypes；"
            "这是尽力而为的隔离，不是针对恶意代码的强安全边界。")
        intro.setWordWrap(True)
        intro.setObjectName("emptySub")
        layout.addWidget(intro)

        form = QFormLayout()
        self.sandbox_enabled = QCheckBox("启用 Python 沙箱（允许模型下发 python 脚本）")
        self.sandbox_enabled.setChecked(self.cfg.sandbox_enabled)
        form.addRow("", self.sandbox_enabled)

        py_row = QHBoxLayout()
        self.sandbox_python = QLineEdit(self.cfg.sandbox_python)
        self.sandbox_python.setPlaceholderText(
            "留空自动使用内置环境 python3.12.10；也可指定 python.exe 绝对路径")
        py_browse = QPushButton("浏览…")
        py_browse.clicked.connect(self._pick_sandbox_python)
        py_bundled = QPushButton("使用内置环境")
        py_bundled.setToolTip("使用程序目录下随包分发的 python3.12.10")
        py_bundled.clicked.connect(self._use_bundled_python)
        py_row.addWidget(self.sandbox_python, 1)
        py_row.addWidget(py_browse)
        py_row.addWidget(py_bundled)
        form.addRow("Python 解释器", py_row)

        self.sandbox_use_venv = QCheckBox("使用沙箱专用虚拟环境（<沙箱根目录>/.venv）")
        self.sandbox_use_venv.setChecked(self.cfg.sandbox_use_venv)
        form.addRow("", self.sandbox_use_venv)

        root_row = QHBoxLayout()
        self.sandbox_root = QLineEdit(self.cfg.sandbox_root)
        self.sandbox_root.setPlaceholderText("留空使用配置目录下的 sandbox 目录")
        root_browse = QPushButton("浏览…")
        root_browse.clicked.connect(self._pick_sandbox_root)
        root_row.addWidget(self.sandbox_root, 1)
        root_row.addWidget(root_browse)
        form.addRow("沙箱根目录", root_row)

        self.sandbox_keep_runs = QSpinBox()
        self.sandbox_keep_runs.setRange(1, 500)
        self.sandbox_keep_runs.setValue(int(self.cfg.sandbox_keep_runs))
        self.sandbox_keep_runs.setSuffix(" 次运行")
        form.addRow("保留最近运行目录", self.sandbox_keep_runs)
        layout.addLayout(form)

        layout.addWidget(QLabel("运行时护栏："))
        self.sandbox_guard_writes = QCheckBox("只允许写入沙箱运行目录（用户工作目录只读）")
        self.sandbox_guard_writes.setChecked(self.cfg.sandbox_guard_writes)
        layout.addWidget(self.sandbox_guard_writes)
        self.sandbox_allow_network = QCheckBox("允许脚本访问网络")
        self.sandbox_allow_network.setChecked(self.cfg.sandbox_allow_network)
        layout.addWidget(self.sandbox_allow_network)
        self.sandbox_allow_subprocess = QCheckBox("允许脚本启动子进程")
        self.sandbox_allow_subprocess.setChecked(self.cfg.sandbox_allow_subprocess)
        layout.addWidget(self.sandbox_allow_subprocess)
        self.sandbox_allow_ctypes = QCheckBox("允许脚本通过 ctypes 调用本机动态库")
        self.sandbox_allow_ctypes.setChecked(self.cfg.sandbox_allow_ctypes)
        layout.addWidget(self.sandbox_allow_ctypes)
        self.sandbox_extract_python = QCheckBox("自动执行回答中的 ```python 代码块")
        self.sandbox_extract_python.setChecked(self.cfg.sandbox_extract_python_fenced)
        layout.addWidget(self.sandbox_extract_python)

        btns = QHBoxLayout()
        venv_btn = QPushButton("创建 / 修复虚拟环境")
        venv_btn.clicked.connect(self._create_sandbox_venv)
        test_btn = QPushButton("运行自检")
        test_btn.clicked.connect(self._run_sandbox_test)
        info_btn = QPushButton("刷新诊断信息")
        info_btn.clicked.connect(self._refresh_sandbox_info)
        btns.addWidget(venv_btn)
        btns.addWidget(test_btn)
        btns.addWidget(info_btn)
        btns.addStretch(1)
        layout.addLayout(btns)

        self.sandbox_info = QPlainTextEdit()
        self.sandbox_info.setReadOnly(True)
        self.sandbox_info.setPlaceholderText("诊断信息 / 自检输出")
        layout.addWidget(self.sandbox_info, 1)
        self._refresh_sandbox_info()
        return page

    def _pick_sandbox_python(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "选择 Python 解释器", self.sandbox_python.text() or "",
            "可执行文件 (*.exe);;所有文件 (*)")
        if path:
            self.sandbox_python.setText(path)

    def _use_bundled_python(self) -> None:
        """把解释器设置为随包分发的 python3.12.10。"""
        from .. import runtime_env
        exe = runtime_env.bundled_python_exe()
        if not exe:
            QMessageBox.warning(
                self, "Python 沙箱",
                "未找到随包分发的 Python 环境（python3.12.10/python.exe）。\n"
                "请确认该文件夹与 Harness.exe 位于同一目录。")
            return
        self.sandbox_python.setText(exe)
        self._refresh_sandbox_info()

    def _pick_sandbox_root(self) -> None:
        path = QFileDialog.getExistingDirectory(
            self, "选择沙箱根目录", self.sandbox_root.text() or "")
        if path:
            self.sandbox_root.setText(path)

    # ---------------- 沙箱辅助 ----------------
    def _sandbox_cfg(self) -> AppConfig:
        """按界面当前值构造配置快照（不修改原配置，便于自检 / 建 venv）。"""
        snap = AppConfig.from_dict(self.cfg.to_dict())
        snap.sandbox_enabled = self.sandbox_enabled.isChecked()
        snap.sandbox_python = self.sandbox_python.text().strip()
        snap.sandbox_use_venv = self.sandbox_use_venv.isChecked()
        snap.sandbox_root = self.sandbox_root.text().strip()
        snap.sandbox_keep_runs = self.sandbox_keep_runs.value()
        snap.sandbox_guard_writes = self.sandbox_guard_writes.isChecked()
        snap.sandbox_allow_network = self.sandbox_allow_network.isChecked()
        snap.sandbox_allow_subprocess = self.sandbox_allow_subprocess.isChecked()
        snap.sandbox_allow_ctypes = self.sandbox_allow_ctypes.isChecked()
        snap.sandbox_extract_python_fenced = self.sandbox_extract_python.isChecked()
        return snap

    def _refresh_sandbox_info(self) -> None:
        import os as _os

        from .. import sandbox as SB
        snap = self._sandbox_cfg()
        lines = [SB.describe(snap), f"运行目录: {SB.runs_dir(snap)}"]
        if snap.sandbox_use_venv:
            exists = _os.path.isfile(SB.venv_python(snap))
            lines.append(f"虚拟环境: {SB.venv_dir(snap)}"
                         f"（{'已存在' if exists else '未创建'}）")
        self.sandbox_info.setPlainText("\n".join(lines))

    def _run_sandbox_async(self, func, title: str) -> None:
        """在后台线程执行耗时操作（创建 venv / 自检），避免卡住界面。"""
        if self._thread is not None and self._thread.isRunning():
            QMessageBox.information(self, "请稍候", "上一个后台任务尚未结束。")
            return
        self.sandbox_info.setPlainText(f"{title} …")
        self._thread = QThread(self)
        self._worker = ApiWorker(func)
        self._worker.moveToThread(self._thread)
        self._thread.started.connect(self._worker.run)
        self._worker.sig_done.connect(self._on_sandbox_task_done)
        self._worker.sig_error.connect(self._on_sandbox_task_error)
        self._worker.sig_done.connect(self._thread.quit)
        self._worker.sig_error.connect(self._thread.quit)
        self._thread.start()

    def _create_sandbox_venv(self) -> None:
        from .. import sandbox as SB
        snap = self._sandbox_cfg()
        self._run_sandbox_async(lambda: SB.ensure_venv(snap),
                                "正在创建沙箱虚拟环境（首次可能需要几十秒）")

    def _run_sandbox_test(self) -> None:
        from .. import sandbox as SB
        snap = self._sandbox_cfg()
        self._run_sandbox_async(lambda: SB.smoke_test(snap), "正在运行沙箱自检")

    def _on_sandbox_task_done(self, result: Any) -> None:
        data = result if isinstance(result, dict) else {"status": str(result)}
        status = data.get("status")
        lines = [f"状态: {status}"]
        for key in ("path", "program", "interpreter_source", "cwd", "sandbox_dir",
                    "exit_code", "elapsed"):
            if data.get(key) not in (None, ""):
                lines.append(f"{key}: {data[key]}")
        if data.get("stdout"):
            lines += ["--- stdout ---", str(data["stdout"])]
        if data.get("stderr"):
            lines += ["--- stderr ---", str(data["stderr"])]
        if status == "succeeded":
            self.test_result.setText("✅ Python 沙箱任务完成")
        else:
            self.test_result.setText(f"⚠️ Python 沙箱任务未成功: {status}")
        from .. import sandbox as SB
        header = SB.describe(self._sandbox_cfg())
        self.sandbox_info.setPlainText(f"{header}\n\n" + "\n".join(lines))

    def _on_sandbox_task_error(self, message: str) -> None:
        self.sandbox_info.setPlainText(f"任务失败: {message}")
        self.test_result.setText(f"❌ Python 沙箱任务失败: {message}")

    # ---------------- Tab 5: 安全规则 ----------------
    def _build_security_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.addWidget(QLabel("每行一条正则表达式，匹配对象为「命令字符串」。禁止规则优先于允许规则。"))

        layout.addWidget(QLabel("允许自动执行（命中后免确认）："))
        self.allow_edit = QPlainTextEdit("\n".join(self.cfg.allow_patterns))
        self.allow_edit.setPlaceholderText("^(python|pip|git status|dir|ls)\\b")
        layout.addWidget(self.allow_edit, 1)

        layout.addWidget(QLabel("禁止执行（命中后直接拒绝）："))
        self.deny_edit = QPlainTextEdit("\n".join(self.cfg.deny_patterns))
        layout.addWidget(self.deny_edit, 1)
        return page

    # ---------------- Tab 6: Skill 管理 ----------------
    def _build_skills_tab(self) -> QWidget:
        self.skill_store = SkillStore(self.cfg.skills_dir)
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(12, 4, 12, 12)
        layout.setSpacing(8)

        top = QHBoxLayout()
        intro = QLabel(
            "仿照 Claude Code 的 Agent Skills——在输入框输入 @ 即可选择一个或多个 Skill，"
            "发送后其 SKILL.md 内容会注入模型。\n"
            f"存储目录：{self.skill_store.base_dir}\\<技能名>\\{SKILL_FILE}")
        intro.setObjectName("skillTabIntro")
        intro.setWordWrap(True)
        top.addWidget(intro, 1)
        btn_open_dir = QPushButton("打开目录")
        btn_open_dir.clicked.connect(self._open_skills_dir)
        top.addWidget(btn_open_dir)
        layout.addLayout(top)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        left = QWidget()
        left_lay = QVBoxLayout(left)
        left_lay.setContentsMargins(0, 0, 0, 0)
        left_lay.setSpacing(6)

        self.skill_list = QListWidget()
        self.skill_list.setObjectName("skillList")
        self.skill_list.setSelectionMode(
            QListWidget.SelectionMode.SingleSelection)
        self.skill_list.currentRowChanged.connect(self._on_skill_selected)
        left_lay.addWidget(self.skill_list, 1)

        btn_row = QHBoxLayout()
        btn_new = QPushButton("＋ 新建")
        btn_new.setObjectName("primary")
        btn_new.clicked.connect(self._create_skill)
        btn_edit = QPushButton("✎ 编辑")
        btn_edit.clicked.connect(self._edit_skill)
        btn_del = QPushButton("🗑 删除")
        btn_del.clicked.connect(self._delete_skill)
        btn_row.addWidget(btn_new)
        btn_row.addWidget(btn_edit)
        btn_row.addWidget(btn_del)
        btn_row.addStretch(1)
        left_lay.addLayout(btn_row)
        splitter.addWidget(left)

        right = QWidget()
        right_lay = QVBoxLayout(right)
        right_lay.setContentsMargins(0, 0, 0, 0)
        right_lay.setSpacing(6)
        self.skill_name_label = QLabel("未选择 Skill")
        self.skill_name_label.setObjectName("skillPreviewTitle")
        right_lay.addWidget(self.skill_name_label)
        self.skill_desc_label = QLabel("")
        self.skill_desc_label.setObjectName("skillPreviewDesc")
        self.skill_desc_label.setWordWrap(True)
        right_lay.addWidget(self.skill_desc_label)
        self.skill_content = QPlainTextEdit()
        self.skill_content.setObjectName("skillPreview")
        self.skill_content.setReadOnly(True)
        self.skill_content.setPlaceholderText("选中左侧 Skill 后在此预览 SKILL.md 内容…")
        right_lay.addWidget(self.skill_content, 1)
        splitter.addWidget(right)

        splitter.setStretchFactor(0, 2)
        splitter.setStretchFactor(1, 3)
        splitter.setSizes([240, 480])
        layout.addWidget(splitter, 1)

        self._reload_skills()
        return page

    def _reload_skills(self) -> None:
        self.skill_store = SkillStore(self.cfg.skills_dir)
        self.skill_list.clear()
        try:
            skills = self.skill_store.list_skills()
        except Exception as exc:
            QMessageBox.warning(self, "加载 Skill 失败", str(exc))
            skills = []
        for skill in skills:
            item = QListWidgetItem(f"✨  {skill.name}")
            item.setData(Qt.ItemDataRole.UserRole, skill.name)
            item.setToolTip(skill.description or skill.name)
            self.skill_list.addItem(item)
        if skills:
            self.skill_list.setCurrentRow(0)
        else:
            self.skill_name_label.setText("尚未创建 Skill")
            self.skill_desc_label.setText(
                "点击「＋ 新建」创建第一个 Skill，"
                "或在磁盘中直接添加 skills\\<名称>\\SKILL.md。")
            self.skill_content.clear()

    def _current_skill(self):
        current = self.skill_list.currentItem()
        name = current.data(Qt.ItemDataRole.UserRole) if current else None
        return self.skill_store.get_skill(name) if name else None

    def _on_skill_selected(self, _row: int) -> None:
        skill = self._current_skill()
        if skill is None:
            return
        self.skill_name_label.setText(f"✨  {skill.name}")
        self.skill_desc_label.setText(skill.description or "（无描述）")
        self.skill_content.setPlainText(skill.content)
        self.skill_name_label.setToolTip(skill.path)

    def _open_skills_dir(self) -> None:
        try:
            os.makedirs(self.skill_store.base_dir, exist_ok=True)
        except OSError:
            pass
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices
        QDesktopServices.openUrl(
            QUrl.fromLocalFile(self.skill_store.base_dir))

    def _create_skill(self) -> None:
        dialog = _SkillEditorDialog(self.skill_store, title="新建 Skill")
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self._reload_skills()
            self._select_skill(dialog.name_edit.text().strip())

    def _edit_skill(self) -> None:
        skill = self._current_skill()
        if skill is None:
            QMessageBox.information(self, "编辑 Skill",
                                    "请先选中要编辑的 Skill。")
            return
        dialog = _SkillEditorDialog(self.skill_store, existing=skill,
                                    title="编辑 Skill")
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self._reload_skills()
            self._select_skill(dialog.name_edit.text().strip())

    def _delete_skill(self) -> None:
        skill = self._current_skill()
        if skill is None:
            QMessageBox.information(self, "删除 Skill",
                                    "请先选中要删除的 Skill。")
            return
        ret = QMessageBox.question(
            self, "删除 Skill",
            f"确定删除 Skill [{skill.name}]？\n{skill.path}\n该操作不可撤销。",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        if ret != QMessageBox.StandardButton.Yes:
            return
        self.skill_store.delete_skill(skill.name)
        self._reload_skills()
        QMessageBox.information(self, "删除完成",
                                f"Skill [{skill.name}] 已删除。")

    def _select_skill(self, name: str) -> None:
        for i in range(self.skill_list.count()):
            item = self.skill_list.item(i)
            if item.data(Qt.ItemDataRole.UserRole) == name:
                self.skill_list.setCurrentRow(i)
                return

    # ---------------- Tab 5: 协议提示词 ----------------
    def _build_prompt_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(12, 12, 12, 12)

        self.prepend_prompt = QCheckBox("在每次 query 前注入 Harness 协议提示词")
        self.prepend_prompt.setChecked(self.cfg.prepend_system_prompt)
        layout.addWidget(self.prepend_prompt)
        layout.addWidget(QLabel(
            "说明：Dify 对话应用无法从客户端覆盖系统提示词，因此协议以「前缀」形式随 query 发送；"
            "若已在 Dify 编排中写入同样的协议，可关闭该选项。"))

        self.prompt_edit = QPlainTextEdit(self.cfg.system_prompt)
        layout.addWidget(self.prompt_edit, 1)

        reset = QPushButton("恢复默认提示词")
        reset.clicked.connect(lambda: self.prompt_edit.setPlainText(DEFAULT_SYSTEM_PROMPT))
        layout.addWidget(reset)
        return page

    # ---------------- Tab 6: 外观 ----------------
    def _build_appearance_tab(self) -> QWidget:
        from . import theme as T
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(14)

        form = QFormLayout()
        form.setSpacing(12)

        self.theme_combo = QComboBox()
        for name in T.THEME_NAMES:
            self.theme_combo.addItem(T.THEME_LABELS.get(name, name), name)
        idx = self.theme_combo.findData(self.cfg.ui_theme)
        if idx >= 0:
            self.theme_combo.setCurrentIndex(idx)
        form.addRow("界面主题", self.theme_combo)

        self.accent_combo = QComboBox()
        for name in T.ACCENT_NAMES:
            self.accent_combo.addItem(T.ACCENT_LABELS.get(name, name), name)
        idx = self.accent_combo.findData(self.cfg.ui_accent)
        if idx >= 0:
            self.accent_combo.setCurrentIndex(idx)
        form.addRow("强调色", self.accent_combo)
        layout.addLayout(form)

        self.theme_combo.currentIndexChanged.connect(self._preview_theme)
        self.accent_combo.currentIndexChanged.connect(self._preview_theme)

        note = QLabel("主题与强调色会即时预览并立即生效；点击「确定」后写入配置文件。\n"
                      "快捷键：Ctrl+B 折叠 / 展开右侧检查器，Esc 停止当前任务。")
        note.setObjectName("emptySub")
        note.setWordWrap(True)
        layout.addWidget(note)
        layout.addStretch(1)
        return page

    def _preview_theme(self, *_args) -> None:
        from . import theme as T
        T.theme_manager().set_theme(
            theme=self.theme_combo.currentData(),
            accent=self.accent_combo.currentData())

    # ---------------- 保存 ----------------
    @staticmethod
    def _lines_to_list(text: str) -> List[str]:
        return [ln.strip() for ln in (text or "").splitlines() if ln.strip()]

    def _on_accept(self) -> None:
        cfg = self.cfg
        cfg.provider = str(self.provider_combo.currentData() or "dify")
        cfg.verify_ssl = self.verify_ssl.isChecked()
        cfg.connect_timeout = self.connect_timeout.value()
        cfg.read_timeout = self.read_timeout.value()
        if cfg.provider == "openai":
            cfg.openai_base_url = self.oa_base_url.text().strip()
            cfg.api_key = self.oa_api_key.text().strip()
            cfg.model = self.oa_model.text().strip()
            cfg.openai_allow_images = self.oa_allow_images.isChecked()
        else:
            cfg.base_url = self.base_url.text().strip() or cfg.base_url
            cfg.api_key = self.api_key.text().strip()
            cfg.user = self.user.text().strip() or "desktop-harness-user"
            cfg.response_mode = self.response_mode.currentText()
            cfg.workflow_id = self.workflow_id.text().strip()
            cfg.auto_generate_name = self.auto_name.isChecked()
            cfg.enable_trace_id = self.trace_id.isChecked()
        cfg.inputs = {k: v for k, v in self._read_inputs_table()}
        cfg.workdir = self.workdir.text().strip()
        cfg.shell = self.shell.currentText()
        cfg.command_timeout = self.command_timeout.value()
        cfg.max_commands_per_message = self.max_commands.value()
        cfg.max_agent_steps = self.max_steps.value()
        cfg.max_output_chars = self.max_output.value()
        cfg.auto_execute = self.auto_execute.isChecked()
        cfg.auto_feedback = self.auto_feedback.isChecked()
        cfg.extract_fenced_code = self.extract_fenced.isChecked()
        cfg.ai_screenshot_enabled = self.ai_screenshot.isChecked()
        cfg.allow_patterns = self._lines_to_list(self.allow_edit.toPlainText())
        cfg.deny_patterns = self._lines_to_list(self.deny_edit.toPlainText())
        cfg.sandbox_enabled = self.sandbox_enabled.isChecked()
        cfg.sandbox_python = self.sandbox_python.text().strip()
        cfg.sandbox_use_venv = self.sandbox_use_venv.isChecked()
        cfg.sandbox_root = self.sandbox_root.text().strip()
        cfg.sandbox_keep_runs = self.sandbox_keep_runs.value()
        cfg.sandbox_guard_writes = self.sandbox_guard_writes.isChecked()
        cfg.sandbox_allow_network = self.sandbox_allow_network.isChecked()
        cfg.sandbox_allow_subprocess = self.sandbox_allow_subprocess.isChecked()
        cfg.sandbox_allow_ctypes = self.sandbox_allow_ctypes.isChecked()
        cfg.sandbox_extract_python_fenced = self.sandbox_extract_python.isChecked()
        cfg.system_prompt = self.prompt_edit.toPlainText()
        cfg.prepend_system_prompt = self.prepend_prompt.isChecked()
        cfg.ui_theme = str(self.theme_combo.currentData() or cfg.ui_theme)
        cfg.ui_accent = str(self.accent_combo.currentData() or cfg.ui_accent)
        from . import theme as T
        T.theme_manager().set_theme(theme=cfg.ui_theme, accent=cfg.ui_accent)
        try:
            cfg.save()
        except Exception as exc:
            QMessageBox.critical(self, "保存失败", f"配置写入失败：{exc}")
            return
        self.accept()


class _SkillEditorDialog(QDialog):
    """新建 / 编辑 Skill：使用 SkillStore.create_skill / update_skill 持久化。"""

    def __init__(self, store: SkillStore, existing: Optional[Skill] = None,
                 title: str = "新建 Skill", parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.store = store
        self.existing = existing
        self.setWindowTitle(title)
        self.resize(660, 760)

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 16, 16, 12)
        root.setSpacing(10)

        form = QFormLayout()
        form.setSpacing(8)
        root.addLayout(form)

        # 名称
        hint = QLabel("名称将作为输入框 @ 后的触发词（字母、数字、下划线、点、短横线）")
        hint.setObjectName("emptySub")
        hint.setWordWrap(True)
        form.addRow("名称", hint)
        self.name_edit = QLineEdit(existing.name if existing else "")
        if existing:
            self.name_edit.setReadOnly(True)
        form.addRow("", self.name_edit)

        # 描述
        self.desc_edit = QLineEdit(existing.description if existing else "")
        self.desc_edit.setPlaceholderText("一句话说明该 Skill 的用途（可留空）")
        form.addRow("描述", self.desc_edit)

        # SKILL.md 正文
        body_label = QLabel("SKILL.md 正文（可选 YAML frontmatter，name/description 会自动同步到上表）")
        body_label.setObjectName("emptySub")
        root.addWidget(body_label)
        self.content_edit = QPlainTextEdit()
        self.content_edit.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth)
        if existing:
            self.content_edit.setPlainText(existing.content)
        else:
            self.content_edit.setPlaceholderText(
                "留空则自动生成内置模板；也可直接编写 / 粘贴完整 SKILL.md 全文（含 --- frontmatter ---）。")
        root.addWidget(self.content_edit, 1)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self._on_accept)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

    def _on_accept(self) -> None:
        try:
            name = SkillStore.validate_slug(self.name_edit.text())
        except ValueError as exc:
            QMessageBox.warning(self, "名称不合法", str(exc))
            return
        description = self.desc_edit.text().strip()
        content = self.content_edit.toPlainText().strip()
        try:
            if self.existing:
                # 编辑：更新正文（同步改写 frontmatter 中的描述）
                self.store.update_skill(self.existing.name,
                                        description=description, content=content)
            else:
                if not content:
                    content = CREATE_TEMPLATE.format(name=name,
                                                     description=description)
                self.store.create_skill(name, description=description,
                                        content=content)
            self.accept()
        except (ValueError, OSError) as exc:
            QMessageBox.warning(self, "保存失败", str(exc))
