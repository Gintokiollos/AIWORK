"""Auxiliary View: Recent Task Execution History."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QAction
from PySide6.QtWidgets import (
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMenu,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from core.db import WorkbenchDB
from ui.views.base_view import BaseModuleView
from ui.widgets.common import reveal_in_file_manager


class TaskLogView(BaseModuleView):
    """Displays recent workbench tasks stored in SQLite with right-click open output folder."""

    def __init__(self, db: WorkbenchDB, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.db = db
        self._logs = []

        lay = QVBoxLayout(self)
        lay.setContentsMargins(6, 6, 6, 6)

        top = QHBoxLayout()
        top.addWidget(QLabel("最近工作紀錄（雙擊任一列或按右鍵即可直接開啟輸出檔案）"))
        top.addStretch()
        btn_ref = QPushButton("重新整理 (F5)")
        btn_ref.clicked.connect(self.on_refresh)
        top.addWidget(btn_ref)
        lay.addLayout(top)

        self.table = QTableWidget(0, 6)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().setDefaultSectionSize(34)
        self.table.verticalHeader().setVisible(False)
        self.table.setHorizontalHeaderLabels(["時間", "模組", "任務名稱", "狀態", "摘要", "輸出路徑"])
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.table.horizontalHeader().setStretchLastSection(True)
        for col, w in enumerate([155, 125, 190, 75, 290]):
            self.table.setColumnWidth(col, w)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._show_menu)
        self.table.cellDoubleClicked.connect(self._on_double_click)
        lay.addWidget(self.table, 1)
        self.on_refresh()

    def _on_double_click(self, row: int, _col: int) -> None:
        if 0 <= row < len(self._logs):
            out = self._logs[row].get("output_path", "")
            if out and Path(out).exists():
                reveal_in_file_manager(out)

    def on_refresh(self) -> None:
        self._logs = self.db.list_task_logs(100)
        self.table.setRowCount(len(self._logs))
        for r, log in enumerate(self._logs):
            self.table.setItem(r, 0, QTableWidgetItem(log["created_at"]))
            self.table.setItem(r, 1, QTableWidgetItem(log["module"]))
            self.table.setItem(r, 2, QTableWidgetItem(log["title"]))
            self.table.setItem(r, 3, QTableWidgetItem(log["status"]))
            self.table.setItem(r, 4, QTableWidgetItem(log["summary"]))
            self.table.setItem(r, 5, QTableWidgetItem(log["output_path"]))
        self.emit_count_summary(f"歷史紀錄：{len(self._logs)} 筆")

    def _show_menu(self, pos) -> None:
        row = self.table.rowAt(pos.y())
        if not (0 <= row < len(self._logs)):
            return
        out = self._logs[row].get("output_path", "")
        if out and Path(out).exists():
            menu = QMenu(self)
            act = QAction("開啟輸出檔案位置", self)
            act.triggered.connect(lambda: reveal_in_file_manager(out))
            menu.addAction(act)
            menu.exec(self.table.viewport().mapToGlobal(pos))
