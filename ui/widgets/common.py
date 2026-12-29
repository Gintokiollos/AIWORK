"""Shared native desktop widgets: StepGuideBar, Drag-and-Drop file list with empty hint, OS reveal, friendly alerts."""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Iterable, List, Set

from PySide6.QtCore import QEvent, QObject, QPoint, QRect, QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QAction, QColor, QDesktopServices, QDragEnterEvent, QDropEvent, QPainter, QPalette, QPen
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLayout,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QStyle,
    QTableWidget,
    QToolTip,
    QVBoxLayout,
    QWidget,
)


def reveal_in_file_manager(path: Path | str) -> None:
    """Open a file or folder in Windows Explorer / macOS Finder / Linux file manager."""
    p = Path(path)
    if not p.exists():
        return
    if sys.platform == "win32":
        if p.is_file():
            subprocess.Popen(["explorer", "/select,", str(p)])
        else:
            os.startfile(str(p))  # type: ignore[attr-defined]
    elif sys.platform == "darwin":
        if p.is_file():
            subprocess.Popen(["open", "-R", str(p)])
        else:
            subprocess.Popen(["open", str(p)])
    else:
        target = p.parent if p.is_file() else p
        subprocess.Popen(["xdg-open", str(target)])


_WIN_PATH_RE = re.compile(r"(?<!file:///)(?<!\()([A-Za-z]:\\[^\s<>\"'\]\)）」，。；;]+)")


def linkify_local_paths_markdown(text: str) -> str:
    """Turn bare Windows file/folder paths in AI replies into clickable file:/// markdown links."""
    raw = str(text or "")
    if not raw:
        return ""

    def _repl(m: re.Match[str]) -> str:
        p_str = m.group(1).rstrip(".,;:!?`'\"")
        uri = QUrl.fromLocalFile(p_str).toString()
        label = Path(p_str).name or p_str
        return f"[{label}（點擊開啟位置）]({uri})"

    return _WIN_PATH_RE.sub(_repl, raw)


def open_local_or_web_link(href: str) -> bool:
    """Open a clicked file:/// link in OS file manager, or http(s):// link in browser."""
    raw = str(href or "").strip()
    if not raw:
        return False
    if raw.startswith(("http://", "https://")):
        return bool(QDesktopServices.openUrl(QUrl(raw)))
    if raw.lower().startswith("file://"):
        local_p = QUrl(raw).toLocalFile()
        if local_p and Path(local_p).exists():
            reveal_in_file_manager(local_p)
            return True
    elif Path(raw).exists():
        reveal_in_file_manager(raw)
        return True
    return False


def show_friendly_error(parent: QWidget | None, title: str, detail: str, next_step: str = "") -> None:
    """Show a plain-language desktop error dialog without exposing raw Python tracebacks."""
    msg = detail.strip() or "操作未完成，請檢查輸入內容或檔案狀態。"
    if next_step:
        msg = f"{msg}\n\n建議下一步：{next_step}"
    QMessageBox.warning(parent, title, msg)


def show_export_success_dialog(
    parent: QWidget | None,
    title: str,
    summary: str,
    primary_file: Path | str,
    preview_file: Path | str | None = None,
) -> None:
    """Show a native desktop completion dialog with direct Open File / Open Folder actions."""
    box = QMessageBox(parent)
    box.setIcon(QMessageBox.Icon.Information)
    box.setWindowTitle(title)
    box.setText(summary)
    btn_open = box.addButton("開啟匯出檔案", QMessageBox.ButtonRole.ActionRole)
    btn_preview = (
        box.addButton("開啟網頁版預覽", QMessageBox.ButtonRole.ActionRole)
        if preview_file
        else None
    )
    btn_folder = box.addButton("開啟所在資料夾", QMessageBox.ButtonRole.ActionRole)
    box.addButton("確定", QMessageBox.ButtonRole.AcceptRole)
    box.exec()
    clicked = box.clickedButton()
    if clicked is btn_open:
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(Path(primary_file).resolve())))
    elif btn_preview is not None and clicked is btn_preview and preview_file:
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(Path(preview_file).resolve())))
    elif clicked is btn_folder:
        reveal_in_file_manager(primary_file)


class _ResponsiveTableFitFilter(QObject):
    """Automatically scales Interactive QTableWidget columns to fit visible viewport width.

    Prevents right-side columns from being clipped behind neighboring QSplitter panels on any screen size,
    while still allowing manual header drag and showing full cell text on hover.
    """

    _COMPACT_HEADERS = frozenset({"單號", "鏡頭", "秒數", "狀態", "單位", "數量", "勾選", "序號", "等級", "天數", "幣別"})

    def __init__(self, table: QTableWidget) -> None:
        super().__init__(table)
        self._table = table
        self._applying = False
        self._user_resized = False
        self._weights: list[float] | None = None
        table.viewport().installEventFilter(self)
        hdr = table.horizontalHeader()
        hdr.sectionResized.connect(self._on_section_resized)
        hdr.sectionDoubleClicked.connect(self._reset_auto_fit)

    def _on_section_resized(self, _idx: int, _old: int, _new: int) -> None:
        if not self._applying and QApplication.mouseButtons() != Qt.MouseButton.NoButton:
            self._user_resized = True

    def _reset_auto_fit(self, _idx: int) -> None:
        self._user_resized = False
        self.fit_now()

    def _compute_weights(self, visible_cols: list[int]) -> list[float]:
        weights: list[float] = []
        for c in visible_cols:
            hi = self._table.horizontalHeaderItem(c)
            title = hi.text().strip() if hi else ""
            w = self._table.columnWidth(c)
            if title in self._COMPACT_HEADERS:
                weights.append(0.75)
            elif w > 0 and w != 100:
                weights.append(max(0.95, min(2.6, w / 95.0)))
            elif len(title) >= 4:
                weights.append(1.5)
            else:
                weights.append(1.1)
        return weights

    def fit_now(self) -> None:
        if self._applying or self._user_resized:
            return
        t = self._table
        col_cnt = t.columnCount()
        if col_cnt <= 0:
            return
        hdr = t.horizontalHeader()
        visible_cols = [c for c in range(col_cnt) if not t.isColumnHidden(c)]
        if not visible_cols:
            return
        # Only auto-fit when interactive columns are present (Stretch tables already fit)
        if all(hdr.sectionResizeMode(c) == QHeaderView.ResizeMode.Stretch for c in visible_cols):
            return
        vp_w = t.viewport().width()
        if vp_w <= 80:
            return

        if self._weights is None or len(self._weights) != len(visible_cols):
            self._weights = self._compute_weights(visible_cols)

        avail = max(80, vp_w - 2)
        min_w = min(46, max(12, avail // len(visible_cols)))
        total_wt = sum(self._weights) or float(len(visible_cols))

        widths = [max(min_w, int(avail * (wt / total_wt))) for wt in self._weights]
        # Shrink widest columns if clamping to min_w caused sum(widths) > avail
        excess = sum(widths) - avail
        if excess > 0:
            for idx in sorted(range(len(widths)), key=lambda i: widths[i], reverse=True):
                can_cut = widths[idx] - min_w
                if can_cut > 0:
                    cut = min(can_cut, excess)
                    widths[idx] -= cut
                    excess -= cut
                if excess <= 0:
                    break
        elif excess < 0 and widths:
            widths[-1] += -excess

        self._applying = True
        try:
            for c, w in zip(visible_cols, widths):
                if hdr.sectionResizeMode(c) == QHeaderView.ResizeMode.Interactive:
                    t.setColumnWidth(c, w)
        finally:
            self._applying = False

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:
        etype = event.type()
        if etype in (QEvent.Type.Resize, QEvent.Type.Show):
            QTimer.singleShot(0, self.fit_now)
        elif etype == QEvent.Type.ToolTip:
            pos = event.pos()  # type: ignore[attr-defined]
            idx = self._table.indexAt(pos)
            if idx.isValid():
                item = self._table.item(idx.row(), idx.column())
                if item and item.text().strip():
                    tip = item.toolTip().strip() or item.text().strip()
                    QToolTip.showText(event.globalPos(), tip, self._table)  # type: ignore[attr-defined]
                    return True
        return super().eventFilter(obj, event)


def configure_accessible_table(table: QTableWidget) -> None:
    """Apply senior-friendly ergonomics and responsive auto-fit to native QTableWidget."""
    table.setAlternatingRowColors(True)
    table.verticalHeader().setDefaultSectionSize(34)
    table.verticalHeader().setVisible(False)
    table.setWordWrap(False)
    table.setTextElideMode(Qt.TextElideMode.ElideRight)
    table.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
    if not hasattr(table, "_responsive_fit_filter"):
        table._responsive_fit_filter = _ResponsiveTableFitFilter(table)  # type: ignore[attr-defined]


class DismissibleGuideBar(QFrame):
    """Compact single-line operation hint strip with a one-click dismiss button."""

    def __init__(self, steps_text: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("StepGuideBar")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(10, 4, 6, 4)
        lay.setSpacing(8)

        self._label = QLabel(steps_text)
        self._label.setObjectName("StepGuideLabel")
        self._label.setWordWrap(True)
        lay.addWidget(self._label, 1)

        self._btn_close = QPushButton("✕")
        self._btn_close.setProperty("ghost", True)
        self._btn_close.setFixedSize(24, 24)
        self._btn_close.setToolTip("收合操作提示")
        self._btn_close.clicked.connect(self.hide)
        lay.addWidget(self._btn_close, 0, Qt.AlignmentFlag.AlignTop)

    def setText(self, text: str) -> None:
        self._label.setText(text)

    def text(self) -> str:
        return self._label.text()


def create_step_guide(steps_text: str) -> DismissibleGuideBar:
    """Create a calm, dismissible 1-2-3 desktop operation guide strip."""
    return DismissibleGuideBar(steps_text)


class CollapsibleSection(QWidget):
    """Clean collapsible panel to hide advanced/low-frequency controls by default."""

    def __init__(
        self,
        title: str,
        expanded: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._title = title
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 4, 0, 0)
        root.setSpacing(6)

        self.toggle_btn = QPushButton()
        self.toggle_btn.setCheckable(True)
        self.toggle_btn.setChecked(expanded)
        self.toggle_btn.setProperty("ghost", True)
        self.toggle_btn.setStyleSheet("text-align: left; padding: 4px 6px; font-weight: 700;")
        self.toggle_btn.toggled.connect(self._on_toggled)
        root.addWidget(self.toggle_btn)

        self.content = QWidget()
        self.content_layout = QVBoxLayout(self.content)
        self.content_layout.setContentsMargins(2, 2, 2, 4)
        self.content_layout.setSpacing(6)
        self.content.setVisible(expanded)
        root.addWidget(self.content)
        self._on_toggled(expanded)

    def _on_toggled(self, checked: bool) -> None:
        arrow = "▾" if checked else "▸"
        self.toggle_btn.setText(f"{arrow}  {self._title}")
        self.content.setVisible(checked)


class FlowLayout(QLayout):
    """Responsive wrapping layout so toolbar controls never cause horizontal overflow at 14-16pt fonts."""

    def __init__(self, parent: QWidget | None = None, margin: int = 0, h_spacing: int = 8, v_spacing: int = 6) -> None:
        super().__init__(parent)
        self._items = []
        self._h_space = h_spacing
        self._v_space = v_spacing
        self.setContentsMargins(margin, margin, margin, margin)

    def __del__(self) -> None:
        while self._items:
            self.takeAt(0)

    def addItem(self, item) -> None:
        self._items.append(item)

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index: int):
        if 0 <= index < len(self._items):
            return self._items[index]
        return None

    def takeAt(self, index: int):
        if 0 <= index < len(self._items):
            return self._items.pop(index)
        return None

    def expandingDirections(self) -> Qt.Orientation:
        return Qt.Orientation(0)

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        return self._do_layout(QRect(0, 0, width, 0), test_only=True)

    def setGeometry(self, rect: QRect) -> None:
        super().setGeometry(rect)
        self._do_layout(rect, test_only=False)

    def sizeHint(self) -> QSize:
        return self.minimumSize()

    def minimumSize(self) -> QSize:
        size = QSize()
        for item in self._items:
            w = item.widget()
            if w is not None and not w.isVisibleTo(self.parentWidget()):
                continue
            size = size.expandedTo(item.minimumSize())
        m = self.contentsMargins()
        size += QSize(m.left() + m.right(), m.top() + m.bottom())
        return size

    def _do_layout(self, rect: QRect, test_only: bool) -> int:
        m = self.contentsMargins()
        effective = rect.adjusted(m.left(), m.top(), -m.right(), -m.bottom())
        x = effective.x()
        y = effective.y()
        line_height = 0

        for item in self._items:
            w = item.widget()
            if w is not None and not w.isVisibleTo(self.parentWidget()):
                continue
            hint = item.sizeHint()
            next_x = x + hint.width() + self._h_space
            if next_x - self._h_space > effective.right() and line_height > 0:
                x = effective.x()
                y = y + line_height + self._v_space
                next_x = x + hint.width() + self._h_space
                line_height = 0
            if not test_only:
                item.setGeometry(QRect(QPoint(x, y), hint))
            x = next_x
            line_height = max(line_height, hint.height())
        return y + line_height - rect.y() + m.bottom()


class DropFileListWidget(QListWidget):
    """Native list widget supporting Drag & Drop of files/folders with clear visual empty-state guidance."""

    files_changed = Signal(list)

    def __init__(
        self,
        allowed_extensions: Set[str],
        placeholder: str = "將檔案或資料夾拖曳至此處\n或點擊上方「匯入」按鈕選取檔案",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.allowed_extensions = {e.lower() for e in allowed_extensions}
        self._placeholder = placeholder
        self.setAcceptDrops(True)
        self.setAlternatingRowColors(True)
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(self._show_context_menu)
        self.setToolTip(placeholder.replace("\n", " "))

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        if self.count() == 0:
            painter = QPainter(self.viewport())
            painter.save()
            rect = self.viewport().rect().adjusted(10, 10, -10, -10)
            pen = QPen(QColor("#94A3B8"), 1.5, Qt.PenStyle.DashLine)
            painter.setPen(pen)
            painter.drawRoundedRect(rect, 6, 6)
            text_color = self.palette().color(QPalette.ColorRole.WindowText)
            text_color.setAlpha(185)
            painter.setPen(text_color)
            painter.drawText(
                rect.adjusted(10, 10, -10, -10),
                Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap,
                self._placeholder,
            )
            painter.restore()

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
        else:
            super().dragEnterEvent(event)

    def dragMoveEvent(self, event) -> None:
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
        else:
            super().dragMoveEvent(event)

    def dropEvent(self, event: QDropEvent) -> None:
        if not event.mimeData().hasUrls():
            super().dropEvent(event)
            return
        paths: List[Path] = []
        for url in event.mimeData().urls():
            local = url.toLocalFile()
            if local:
                paths.append(Path(local))
        self.add_paths(paths)
        event.acceptProposedAction()

    def add_paths(self, paths: Iterable[Path | str]) -> int:
        existing = set(self.get_file_paths())
        added = 0
        for raw in paths:
            p = Path(raw)
            if p.is_dir():
                for child in sorted(p.rglob("*")):
                    if not child.is_file():
                        continue
                    rel_parts = child.relative_to(p).parts
                    if any(part.startswith(".") for part in rel_parts) or child.name.startswith("~$"):
                        continue
                    if child.suffix.lower() in self.allowed_extensions:
                        s = str(child.resolve())
                        if s not in existing:
                            self._append_item(child)
                            existing.add(s)
                            added += 1
            elif p.is_file():
                if not self.allowed_extensions or p.suffix.lower() in self.allowed_extensions:
                    s = str(p.resolve())
                    if s not in existing:
                        self._append_item(p)
                        existing.add(s)
                        added += 1
        if added:
            self.files_changed.emit(self.get_file_paths())
        self.viewport().update()
        return added

    def _append_item(self, path: Path) -> None:
        display = f"{path.name}  [{path.parent.name}]"
        item = QListWidgetItem(display)
        item.setData(Qt.ItemDataRole.UserRole, str(path.resolve()))
        item.setToolTip(str(path.resolve()))
        self.addItem(item)

    def get_file_paths(self) -> List[str]:
        return [
            str(self.item(i).data(Qt.ItemDataRole.UserRole))
            for i in range(self.count())
        ]

    def remove_selected(self) -> None:
        for item in self.selectedItems():
            self.takeItem(self.row(item))
        self.files_changed.emit(self.get_file_paths())
        self.viewport().update()

    def clear_all(self) -> None:
        self.clear()
        self.files_changed.emit([])
        self.viewport().update()

    def _show_context_menu(self, pos) -> None:
        menu = QMenu(self)
        item = self.itemAt(pos)
        if item is not None:
            act_open = QAction("開啟原檔位置", self)
            act_open.triggered.connect(
                lambda: reveal_in_file_manager(item.data(Qt.ItemDataRole.UserRole))
            )
            menu.addAction(act_open)

            act_remove = QAction("移除選取項目", self)
            act_remove.triggered.connect(self.remove_selected)
            menu.addAction(act_remove)
            menu.addSeparator()

        act_clear = QAction("清空清單", self)
        act_clear.triggered.connect(self.clear_all)
        menu.addAction(act_clear)
        menu.exec(self.mapToGlobal(pos))
