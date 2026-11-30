"""工作流执行跟踪面板：解析 workflow_started / node_started / node_finished /
workflow_finished / error 等事件，表格化展示节点耗时与 token 用量。"""
from __future__ import annotations

import json
from typing import Any, Dict, Optional

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QFont
from PySide6.QtWidgets import (QHeaderView, QLabel, QPlainTextEdit,
                               QTableWidget, QTableWidgetItem, QVBoxLayout,
                               QWidget)

from . import theme as T

COLUMNS = ["#", "节点", "类型", "状态", "耗时(s)", "tokens"]

_STATUS_TOKEN = {
    "succeeded": "ok", "failed": "error", "running": "accent",
    "stopped": "busy", "cancelled": "busy",
}


def _status_color(status: str) -> str:
    return T.color(_STATUS_TOKEN.get(status, "text_muted"))


class WorkflowPanel(QWidget):
    """右侧「工作流跟踪」页。"""

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 4, 0, 4)
        layout.setSpacing(8)

        self.summary = QLabel("尚未开始执行")
        self.summary.setObjectName("emptySub")
        layout.addWidget(self.summary)

        self.table = QTableWidget(0, len(COLUMNS))
        self.table.setHorizontalHeaderLabels(COLUMNS)
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setShowGrid(False)
        self.table.setAlternatingRowColors(False)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(5, QHeaderView.ResizeMode.ResizeToContents)
        layout.addWidget(self.table, 3)

        self.log = QPlainTextEdit()
        self.log.setObjectName("logView")
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(3000)
        mono = QFont(T.MONO_FAMILIES[0])
        mono.setStyleHint(QFont.StyleHint.Monospace)
        self.log.setFont(mono)
        layout.addWidget(self.log, 2)

        self._row_by_node: Dict[str, int] = {}
        self._status_by_row: Dict[int, str] = {}
        self.table.itemSelectionChanged.connect(self._show_detail)
        self._details: Dict[int, str] = {}
        T.theme_manager().subscribe(self._recolor)

    # ---------------- 事件处理 ----------------
    def clear(self) -> None:
        self.table.setRowCount(0)
        self.log.clear()
        self._row_by_node.clear()
        self._status_by_row.clear()
        self._details.clear()
        self.summary.setText("尚未开始执行")

    def _recolor(self) -> None:
        for row, status in self._status_by_row.items():
            item = self.table.item(row, 3)
            if item is not None:
                item.setForeground(QColor(_status_color(status)))

    def handle_event(self, event: Dict[str, Any]) -> None:
        etype = str(event.get("event") or "")
        data = event.get("data") if isinstance(event.get("data"), dict) else {}
        if etype == "workflow_started":
            self.summary.setText("工作流执行中…")
            self.append_log(f"▶ workflow_started  run_id={event.get('workflow_run_id', '')}")
        elif etype == "node_started":
            self._upsert_node(data, "running")
        elif etype == "node_finished":
            self._upsert_node(data, str(data.get("status") or "succeeded"))
        elif etype == "workflow_finished":
            status = data.get("status")
            self.summary.setText(
                f"结束：{status} · {data.get('total_steps')} 步 · "
                f"{data.get('total_tokens')} tokens · {data.get('elapsed_time')}s"
                if status else "尚未开始执行")
            self.append_log(
                f"■ workflow_finished  status={status}  steps={data.get('total_steps')}"
                f"  tokens={data.get('total_tokens')}  elapsed={data.get('elapsed_time')}s")
            if data.get("error"):
                self.append_log(f"  error: {data['error']}")
        elif etype == "error":
            self.append_log(f"✖ error: {event.get('code')} {event.get('message')}")
        elif etype == "message_end":
            usage = (event.get("metadata") or {}).get("usage") or {}
            if usage:
                self.append_log(
                    f"◆ message_end tokens={usage.get('total_tokens')} "
                    f"price={usage.get('total_price')} {usage.get('currency', '')} "
                    f"latency={round(float(usage.get('latency') or 0), 3)}s")

    def _upsert_node(self, data: Dict[str, Any], status: str) -> None:
        node_id = str(data.get("node_id") or data.get("id") or "")
        title = str(data.get("title") or node_id or "node")
        meta = json.dumps(data, ensure_ascii=False, default=str)
        if node_id in self._row_by_node:
            row = self._row_by_node[node_id]
        else:
            row = self.table.rowCount()
            self.table.insertRow(row)
            self._row_by_node[node_id] = row
            self._set(row, 0, str(data.get("index", row)))
            self._set(row, 1, title)
            self._set(row, 2, str(data.get("node_type") or ""))
        self._set(row, 3, status)
        item = self.table.item(row, 3)
        if item is not None:
            item.setForeground(QColor(_status_color(status)))
        self._status_by_row[row] = status
        elapsed = data.get("elapsed_time")
        self._set(row, 4, f"{float(elapsed):.3f}" if elapsed is not None else "")
        exec_meta = data.get("execution_metadata") or {}
        tokens = exec_meta.get("total_tokens")
        self._set(row, 5, str(tokens) if tokens is not None else "")
        self._details[row] = meta
        self.append_log(f"· node {title} [{data.get('node_type', '')}] -> {status}")

    def _set(self, row: int, col: int, text: str) -> None:
        item = QTableWidgetItem(text)
        item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
        self.table.setItem(row, col, item)

    def _show_detail(self) -> None:
        rows = {i.row() for i in self.table.selectedItems()}
        for row in rows:
            detail = self._details.get(row)
            if detail:
                self.log.setPlainText(detail)
                return

    def append_log(self, text: str) -> None:
        self.log.appendPlainText(text)
