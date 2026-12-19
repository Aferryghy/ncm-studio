"""PySide6 desktop interface for NCM Studio.

The UI thread only paints state.  Discovery, decryption, ffmpeg checks, tag
writes and online enrichment all run inside :class:`JobWorker` (a QThread).
The worker never sends settings or cookies to the UI; logs and job events are
limited to display fields and are passed through :func:`online.redact`.
"""

from __future__ import annotations

import copy
import json
import os
import sys
import time
from dataclasses import fields
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable

from PySide6.QtCore import QEvent, QSize, Qt, QThread, QTimer, QUrl, Signal
from PySide6.QtGui import (
    QBrush,
    QColor,
    QDesktopServices,
    QDragEnterEvent,
    QDropEvent,
    QFont,
    QIcon,
    QLinearGradient,
    QPainter,
    QPen,
    QPixmap,
)
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
    QAbstractItemView,
)

from . import APP_NAME, APP_NAME_EN, __version__
from .config import ALLOWED_CONFLICTS, ALLOWED_MP3_POLICIES, Settings, data_root
from .online import redact
from .pipeline import Engine
from .state import JobStore


# ---------------------------------------------------------------------------
# Theme
# ---------------------------------------------------------------------------

STYLESHEET = r"""
* {
    font-family: "Microsoft YaHei UI", "Segoe UI", "Noto Sans CJK SC", sans-serif;
    font-size: 13px;
    color: #1E293B;
}
QMainWindow, QWidget#root { background: #F1F4FA; }
QFrame#header {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #101932, stop:0.52 #1B2C68, stop:1 #2C4AA6);
    border-radius: 18px;
}
QLabel#brandMark {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #5C8CFF, stop:1 #36C5F0);
    color: #FFFFFF; border-radius: 14px; font-size: 18px; font-weight: 800;
}
QLabel#appTitle { color: #FFFFFF; font-size: 22px; font-weight: 800; }
QLabel#appSubtitle { color: #C8D5FF; font-size: 12px; }
QLabel#headerBadge {
    color: #E5EDFF; background: rgba(255,255,255,28); border: 1px solid rgba(255,255,255,56);
    border-radius: 14px; padding: 6px 13px; font-size: 12px; font-weight: 600;
}
QFrame#dropZone {
    background: #FAFBFF; border: 2px dashed #A9B8F4; border-radius: 16px;
}
QFrame#dropZone[drag="true"] { background: #ECF2FF; border: 2px solid #4767EB; }
QLabel#dropGlyph {
    background: #E7EDFF; color: #3156D9; border-radius: 12px; font-size: 14px; font-weight: 800;
}
QLabel#dropTitle { color: #172554; font-size: 16px; font-weight: 700; }
QLabel#dropSubtitle { color: #64748B; font-size: 12px; }
QLabel#sectionTitle { color: #17233F; font-size: 14px; font-weight: 700; }
QLabel#hint { color: #748199; font-size: 11px; }
QLabel#sidebarTitle { color: #17233F; font-size: 16px; font-weight: 800; }
QLabel#sidebarSubtitle { color: #748199; font-size: 11px; }
QFrame#card { background: #FFFFFF; border: 1px solid #E0E6F2; border-radius: 16px; }
QFrame#statusCard { background: #FFFFFF; border: 1px solid #E0E6F2; border-radius: 16px; }
QFrame#groupCard { background: #FFFFFF; border: 1px solid #E0E6F2; border-radius: 14px; }
QLabel#groupTitle { color: #1C2B4A; font-size: 13px; font-weight: 700; }
QLabel#fieldLabel { color: #3F4E69; font-size: 12px; font-weight: 600; }
QFrame#emptyState { background: transparent; border: none; }
QLabel#emptyTitle { color: #5D6F8F; font-size: 14px; font-weight: 700; }
QLabel#emptyHint { color: #8A97AC; font-size: 12px; }
QPushButton {
    background: #FFFFFF; color: #263553; border: 1px solid #D5DDEC; border-radius: 9px;
    padding: 7px 13px; min-height: 20px; font-weight: 600;
}
QPushButton:hover { background: #F4F7FF; border-color: #AFC1F6; }
QPushButton:pressed { background: #E9EFFF; }
QPushButton:disabled { color: #99A5BC; background: #EEF1F7; border-color: #E3E8F1; }
QPushButton#primaryButton {
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #4265F0, stop:1 #3153DF);
    color: #FFFFFF; border: 1px solid #2C4CD5; padding: 9px 18px; font-size: 14px; font-weight: 700;
}
QPushButton#primaryButton:hover { background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #5375F7, stop:1 #3C5EEB); }
QPushButton#primaryButton:pressed { background: #2847CB; }
QPushButton#primaryButton:disabled { background: #BDCAEE; border-color: #BDCAEE; color: #F8FAFF; }
QPushButton#dangerButton { color: #B4233C; background: #FFF7F8; border-color: #F1BFC8; }
QPushButton#dangerButton:hover { background: #FDECEF; border-color: #E795A4; }
QPushButton#dangerButton:disabled { color: #B3A2A8; background: #F5F0F1; border-color: #EAE1E4; }
QPushButton#linkButton {
    background: transparent; border: none; color: #3156D9; padding: 3px 7px; min-height: 16px; font-weight: 600;
}
QPushButton#linkButton:hover { color: #1D40BD; background: #EAF0FF; border-radius: 7px; }
QPushButton#linkButton:pressed { background: #DDE7FF; }
QPushButton#linkButton:disabled { color: #A4AFC3; background: transparent; border: none; }
QPushButton#smallButton { padding: 5px 11px; min-height: 18px; font-size: 12px; }
QPushButton#browseButton { padding: 6px 9px; min-height: 18px; min-width: 38px; }
QLineEdit, QComboBox, QSpinBox {
    background: #F8FAFD; border: 1px solid #D8E0EE; border-radius: 8px; padding: 6px 9px;
    min-height: 20px; color: #1E2C48; selection-background-color: #C4D3FF; selection-color: #172554;
}
QLineEdit:focus, QComboBox:focus, QSpinBox:focus { border: 1px solid #4A6AE8; background: #FFFFFF; }
QLineEdit:disabled, QComboBox:disabled, QSpinBox:disabled { color: #8B98AE; background: #F0F3F8; }
QComboBox { padding-right: 24px; }
QComboBox::drop-down { border: none; width: 24px; }
QComboBox QAbstractItemView {
    background: #FFFFFF; color: #1E2C48; border: 1px solid #D8E0EE; outline: 0;
    selection-background-color: #E8EEFF; selection-color: #172554; padding: 4px;
}
QCheckBox { color: #2D3B57; spacing: 7px; font-size: 12px; font-weight: 500; }
QCheckBox:disabled { color: #8B98AE; }
QTableWidget {
    background: #FFFFFF; border: none; gridline-color: transparent; outline: 0;
    alternate-background-color: #FAFBFE; selection-background-color: #EEF3FF; selection-color: #1E293B;
}
QTableWidget::item { padding: 0 7px; border: none; }
QHeaderView::section {
    background: #F7F9FD; color: #73829A; border: none; border-bottom: 1px solid #E7ECF5;
    padding: 8px 7px; font-size: 11px; font-weight: 700;
}
QTableCornerButton::section { background: #F7F9FD; border: none; }
QProgressBar { background: #E9EEF7; border: none; border-radius: 4px; }
QProgressBar::chunk { background: #4767EB; border-radius: 4px; }
QProgressBar#overallBar { background: #E8EDF7; border: none; border-radius: 5px; min-height: 9px; max-height: 9px; }
QProgressBar#overallBar::chunk { background: #4163EE; border-radius: 5px; }
QPlainTextEdit#logView {
    background: #101827; color: #C8D4E6; border: 1px solid #1E2D45; border-radius: 10px;
    padding: 7px 9px; font-family: "Cascadia Mono", "Consolas", monospace; font-size: 12px;
    selection-background-color: #334A71; selection-color: #FFFFFF;
}
QScrollArea { background: transparent; border: none; }
QWidget#settingsPanel { background: transparent; }
QScrollBar:vertical { background: transparent; width: 8px; margin: 0; }
QScrollBar::handle:vertical { background: #C5D0E1; border-radius: 4px; min-height: 28px; }
QScrollBar::handle:vertical:hover { background: #9EADC4; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; background: transparent; }
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: transparent; }
QScrollBar:horizontal { background: transparent; height: 8px; }
QScrollBar::handle:horizontal { background: #C5D0E1; border-radius: 4px; min-width: 28px; }
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal { width: 0; }
QLabel[tone="neutral"] { background: #F0F3F9; color: #5D6E88; border-radius: 9px; padding: 4px 9px; font-size: 11px; font-weight: 700; }
QLabel[tone="ok"] { background: #E2F7EE; color: #087F5B; border-radius: 9px; padding: 4px 9px; font-size: 11px; font-weight: 700; }
QLabel[tone="warn"] { background: #FFF2D8; color: #9A5B06; border-radius: 9px; padding: 4px 9px; font-size: 11px; font-weight: 700; }
QLabel[tone="bad"] { background: #FDE8EC; color: #B4233C; border-radius: 9px; padding: 4px 9px; font-size: 11px; font-weight: 700; }
QLabel[tone="info"] { background: #E8EEFF; color: #2848D1; border-radius: 9px; padding: 4px 9px; font-size: 11px; font-weight: 700; }
QToolTip { background: #17223B; color: #F1F5FF; border: 1px solid #31456D; padding: 5px 7px; }
"""

STATUS_LABEL = {
    "pending": "等待",
    "running": "处理中",
    "publishing": "发布中",
    "completed": "已完成",
    "needs_attention": "需关注",
    "skipped": "已跳过",
    "failed": "失败",
    "cancelled": "已取消",
}
STATUS_STYLE = {
    "pending": ("#EEF2F7", "#5D6E88"),
    "running": ("#E7EDFF", "#2848D1"),
    "publishing": ("#E7EDFF", "#2848D1"),
    "completed": ("#E1F6EC", "#087F5B"),
    "needs_attention": ("#FFF1D6", "#9A5B06"),
    "skipped": ("#EDF1F6", "#53657F"),
    "failed": ("#FDE7EB", "#B4233C"),
    "cancelled": ("#FFF0E2", "#A4540A"),
}
PROGRESS_COLOR = {
    "pending": "#A8B6CB",
    "running": "#4767EB",
    "publishing": "#4767EB",
    "completed": "#19A875",
    "needs_attention": "#E2A128",
    "skipped": "#91A1B8",
    "failed": "#DB4D66",
    "cancelled": "#D58A3A",
}
JOB_STATUS_LABEL = {
    "queued": "等待开始",
    "created": "等待开始",
    "running": "正在整理",
    "cancelled": "已取消 · 可继续",
    "interrupted": "已中断 · 可恢复",
    "completed": "全部完成",
    "completed_with_issues": "已结束 · 请查看需关注或失败项",
}
TERMINAL_ITEM = {"completed", "needs_attention", "skipped", "failed"}
RESUMABLE_JOB = {"cancelled", "interrupted", "running", "queued", "created"}


def _now() -> str:
    return datetime.now().strftime("%H:%M:%S")


def _shorten(text: Any, limit: int = 180) -> str:
    value = " ".join(str(text or "").split())
    return value if len(value) <= limit else value[: limit - 1] + "…"


def _make_app_icon() -> QIcon:
    pix = QPixmap(96, 96)
    pix.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    grad = QLinearGradient(0, 0, 96, 96)
    grad.setColorAt(0.0, QColor("#10214B"))
    grad.setColorAt(1.0, QColor("#456BF2"))
    painter.setBrush(QBrush(grad))
    painter.setPen(Qt.PenStyle.NoPen)
    painter.drawRoundedRect(4, 4, 88, 88, 22, 22)
    # A small waveform mark, drawn without relying on any external asset.
    pen = QPen(QColor("#FFFFFF"))
    pen.setWidth(7)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    painter.setPen(pen)
    for x, top, bottom in ((27, 39, 57), (41, 28, 68), (55, 34, 62), (69, 23, 73)):
        painter.drawLine(x, top, x, bottom)
    painter.end()
    return QIcon(pix)


# ---------------------------------------------------------------------------
# Small reusable widgets
# ---------------------------------------------------------------------------


class DropZone(QFrame):
    pathsDropped = Signal(list)
    pickFilesRequested = Signal()
    pickFolderRequested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("dropZone")
        self.setAcceptDrops(True)
        self.setProperty("drag", False)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMinimumHeight(122)
        self.setMaximumHeight(138)
        root = QHBoxLayout(self)
        root.setContentsMargins(20, 12, 20, 12)
        root.setSpacing(15)
        glyph = QLabel("NCM")
        glyph.setObjectName("dropGlyph")
        glyph.setFixedSize(54, 54)
        glyph.setAlignment(Qt.AlignmentFlag.AlignCenter)
        root.addWidget(glyph, 0, Qt.AlignmentFlag.AlignVCenter)
        text = QVBoxLayout()
        text.setSpacing(2)
        title = QLabel("把 .ncm 文件或整个文件夹拖到这里")
        title.setObjectName("dropTitle")
        sub = QLabel("支持多选与递归扫描 · 也可以点击此区域选择文件，或点右侧按钮")
        sub.setObjectName("dropSubtitle")
        sub.setWordWrap(True)
        text.addWidget(title)
        text.addWidget(sub)
        root.addLayout(text, 1)
        buttons = QVBoxLayout()
        buttons.setSpacing(6)
        self.pick_file_btn = QPushButton("选择 .ncm 文件")
        self.pick_file_btn.setObjectName("smallButton")
        self.pick_dir_btn = QPushButton("选择文件夹")
        self.pick_dir_btn.setObjectName("smallButton")
        self.pick_file_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.pick_dir_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.pick_file_btn.clicked.connect(self.pickFilesRequested.emit)
        self.pick_dir_btn.clicked.connect(self.pickFolderRequested.emit)
        buttons.addWidget(self.pick_file_btn)
        buttons.addWidget(self.pick_dir_btn)
        root.addLayout(buttons)

    def _set_drag(self, active: bool) -> None:
        self.setProperty("drag", bool(active))
        self.style().unpolish(self)
        self.style().polish(self)
        self.update()

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:  # noqa: N802 (Qt API)
        mime = event.mimeData()
        if mime is not None and mime.hasUrls() and any(u.isLocalFile() for u in mime.urls()):
            event.acceptProposedAction()
            self._set_drag(True)
        else:
            event.ignore()

    def dragLeaveEvent(self, event) -> None:  # noqa: N802
        self._set_drag(False)
        super().dragLeaveEvent(event)

    def dropEvent(self, event: QDropEvent) -> None:  # noqa: N802
        self._set_drag(False)
        mime = event.mimeData()
        paths = [u.toLocalFile() for u in mime.urls() if u.isLocalFile()] if mime is not None and mime.hasUrls() else []
        if paths:
            event.acceptProposedAction()
            self.pathsDropped.emit(paths)
        else:
            event.ignore()

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.position().toPoint()):
            self.pickFilesRequested.emit()
            event.accept()
            return
        super().mouseReleaseEvent(event)


class BadgeCell(QWidget):
    """A status pill centered in a table cell."""

    def __init__(self, status: str = "pending", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setStyleSheet("background: transparent;")
        layout = QHBoxLayout(self)
        layout.setContentsMargins(4, 0, 4, 0)
        self.label = QLabel()
        self.label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.label.setMinimumWidth(58)
        layout.addWidget(self.label, 0, Qt.AlignmentFlag.AlignCenter)
        self.set_status(status)

    def set_status(self, status: str) -> None:
        if getattr(self, "_status", None) == status:
            return
        self._status = status
        bg, fg = STATUS_STYLE.get(status, STATUS_STYLE["pending"])
        self.label.setText(STATUS_LABEL.get(status, status))
        self.label.setStyleSheet(
            f"background-color: {bg}; color: {fg}; border-radius: 9px; padding: 3px 8px; "
            f"font-size: 11px; font-weight: 700;"
        )


class ProgressCell(QWidget):
    """Compact progress bar + percentage label used per queue row."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setStyleSheet("background: transparent;")
        layout = QHBoxLayout(self)
        layout.setContentsMargins(5, 0, 8, 0)
        layout.setSpacing(7)
        self.bar = QProgressBar()
        self.bar.setTextVisible(False)
        self.bar.setFixedHeight(8)
        self.bar.setRange(0, 100)
        self.bar.setValue(0)
        self.bar.setMaximumWidth(84)
        self.bar.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.pct = QLabel("0%")
        self.pct.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.pct.setFixedWidth(38)
        self.pct.setStyleSheet("color: #6B7C95; font-size: 11px; font-weight: 600; background: transparent;")
        layout.addWidget(self.bar, 1)
        layout.addWidget(self.pct)
        self._state: tuple[str, str] | None = None

    def set_progress(self, progress: float | None, status: str, mode: str = "determinate") -> None:
        color = PROGRESS_COLOR.get(status, PROGRESS_COLOR["pending"])
        state = (color, status)
        if self._state != state:
            self._state = state
            self.bar.setStyleSheet(
                "QProgressBar { background-color: #E8EDF6; border: none; border-radius: 4px; }"
                f"QProgressBar::chunk {{ background-color: {color}; border-radius: 4px; }}"
            )
        if status in ("completed", "needs_attention", "skipped"):
            self.bar.setRange(0, 100)
            self.bar.setValue(100)
            self.pct.setText("100%")
        elif status == "failed":
            self.bar.setRange(0, 100)
            self.bar.setValue(100)
            self.pct.setText("—")
        elif status == "cancelled":
            self.bar.setRange(0, 100)
            self.bar.setValue(0)
            self.pct.setText("—")
        elif status in ("running", "publishing"):
            if mode == "indeterminate":
                if self.bar.minimum() != 0 or self.bar.maximum() != 0:
                    self.bar.setRange(0, 0)
                self.pct.setText("…")
            else:
                value = int(round(max(0.0, min(1.0, float(progress if progress is not None else 0.0))) * 100))
                if self.bar.maximum() == 0:
                    self.bar.setRange(0, 100)
                self.bar.setValue(value)
                self.pct.setText(f"{value}%")
        else:
            self.bar.setRange(0, 100)
            value = int(round(max(0.0, min(1.0, float(progress or 0.0))) * 100))
            self.bar.setValue(value)
            self.pct.setText(f"{value}%")


# ---------------------------------------------------------------------------
# Background worker
# ---------------------------------------------------------------------------


class JobWorker(QThread):
    """Runs Engine.new_job / Engine.run_job entirely off the UI thread."""

    event = Signal(str, object)
    finished_job = Signal(object)
    failed_start = Signal(str)
    no_inputs = Signal(object)

    def __init__(
        self,
        settings: Settings,
        *,
        inputs: list[str] | None = None,
        job: dict[str, Any] | None = None,
        retry_failed: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.settings = settings
        self.inputs = list(inputs or [])
        self.job = copy.deepcopy(job) if job is not None else None
        self.retry_failed = bool(retry_failed)
        self.cancel_event = __import__("threading").Event()
        self._engine: Engine | None = None

    def request_cancel(self) -> None:
        self.cancel_event.set()

    def run(self) -> None:  # noqa: D401 - QThread entry point
        try:
            engine = Engine(self.settings)
            self._engine = engine
            job = self.job
            if job is None:
                job, _disc = engine.new_job(self.inputs)
                if not job.get("items"):
                    self.no_inputs.emit({"ignored": list(job.get("ignored_inputs") or []), "requested": list(job.get("requested_inputs") or [])})
                    return
            # Deep copy: the worker mutates its own job while the UI renders.
            snapshot = copy.deepcopy(job)
            self.event.emit("job_created", {"job": snapshot})
            final_job = engine.run_job(
                job,
                cancel_event=self.cancel_event,
                retry_failed=self.retry_failed,
                listener=lambda ev, payload: self.event.emit(ev, payload),
            )
            self.finished_job.emit(final_job)
        except Exception as exc:  # shown inline and logged (redacted), never a modal
            message = redact(_shorten(exc, 360), getattr(self.settings, "cookie", None))
            self.failed_start.emit(message or exc.__class__.__name__)


# ---------------------------------------------------------------------------
# Main window
# ---------------------------------------------------------------------------


class NCMStudioWindow(QMainWindow):
    """Main desktop window. Public methods (add_paths/start/cancel/...) are also
    used by the automated offscreen UI tests."""

    PREF_KEYS = (
        "output_dir",
        "output_mode",
        "conflict_policy",
        "mp3_policy",
        "device_compat_cover",
        "fetch_cover_online",
        "fetch_lyrics_online",
        "use_lrclib",
        "strip_credits",
        "remove_source",
        "embed_lyrics_in_flac",
        "allow_legacy_gb18030",
        "max_workers",
    )

    def __init__(self, initial_inputs: Iterable[str] | None = None) -> None:
        super().__init__()
        self.setWindowTitle(f"{APP_NAME} · {APP_NAME_EN}")
        self.setWindowIcon(_make_app_icon())
        self.setAcceptDrops(True)
        self.setMinimumSize(1080, 680)
        self._queue_inputs: list[str] = []
        self._job: dict[str, Any] | None = None
        self._job_settings: Settings | None = None
        self._items_by_id: dict[str, dict[str, Any]] = {}
        self._rows: dict[str, dict[str, Any]] = {}
        self._row_keys: list[str] = []
        self._worker: JobWorker | None = None
        self._cancel_requested = False
        self._close_when_done = False
        self._report_path: str | None = None
        self._restore_job_id: str | None = None
        self._worker_error: str | None = None
        self._last_stage_logged: dict[str, tuple[Any, Any]] = {}
        self._prefs: dict[str, Any] = {}
        self._last_input_dir: str = ""
        self._syncing_controls = False

        self._load_prefs()
        self._build_ui()
        self._apply_controls(self._prefs)
        self._wire_signals()
        self._refresh_restore_available()
        self._refresh_controls()
        self._refresh_overall()
        self._log(f"{APP_NAME} {__version__} 已就绪 · 仅保留转换后的文件；落盘校验成功后才会清理源 NCM 与同名原歌词")
        if initial_inputs:
            self.add_paths(list(initial_inputs))

    # ------------------------------------------------------------------ UI
    def _build_ui(self) -> None:
        root = QWidget()
        root.setObjectName("root")
        self.setCentralWidget(root)
        outer = QVBoxLayout(root)
        outer.setContentsMargins(22, 18, 22, 16)
        outer.setSpacing(14)

        # Header
        header = QFrame()
        header.setObjectName("header")
        header.setFixedHeight(86)
        hl = QHBoxLayout(header)
        hl.setContentsMargins(22, 13, 22, 13)
        hl.setSpacing(15)
        brand = QLabel("NCM")
        brand.setObjectName("brandMark")
        brand.setFixedSize(52, 52)
        brand.setAlignment(Qt.AlignmentFlag.AlignCenter)
        hl.addWidget(brand)
        titles = QVBoxLayout()
        titles.setSpacing(1)
        title = QLabel("NCM 曲库工坊")
        title.setObjectName("appTitle")
        subtitle = QLabel("网易云 NCM 无损提取  ·  元数据与封面补全  ·  确定性歌词清洗")
        subtitle.setObjectName("appSubtitle")
        titles.addWidget(title)
        titles.addWidget(subtitle)
        hl.addLayout(titles)
        hl.addStretch(1)
        badge = QLabel("本地优先 · 仅保留转换结果")
        badge.setObjectName("headerBadge")
        badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        hl.addWidget(badge, 0, Qt.AlignmentFlag.AlignVCenter)
        outer.addWidget(header)

        content = QHBoxLayout()
        content.setSpacing(16)
        outer.addLayout(content, 1)

        # Left column
        left = QVBoxLayout()
        left.setSpacing(10)
        content.addLayout(left, 1)

        self.dropzone = DropZone()
        left.addWidget(self.dropzone)

        # Action toolbar
        bar = QHBoxLayout()
        bar.setSpacing(8)
        self.start_btn = QPushButton("开始整理")
        self.start_btn.setObjectName("primaryButton")
        self.start_btn.setMinimumWidth(112)
        self.start_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.cancel_btn = QPushButton("取消")
        self.cancel_btn.setObjectName("dangerButton")
        self.cancel_btn.setToolTip("当前步骤安全收尾后停止；未完成曲目保留为可继续状态")
        self.resume_btn = QPushButton("继续任务")
        self.resume_btn.setToolTip("继续被取消或因中断而停止的任务")
        self.retry_btn = QPushButton("重试失败项")
        self.retry_btn.setToolTip("沿用本任务的设置，只重新处理状态为失败的曲目")
        self.open_report_btn = QPushButton("打开 JSON 报告")
        self.open_report_btn.setToolTip("打开本任务的完整逐曲目 JSON 报告")
        for button in (self.start_btn, self.cancel_btn, self.resume_btn, self.retry_btn, self.open_report_btn):
            bar.addWidget(button)
        bar.addStretch(1)
        left.addLayout(bar)

        # Overall status card
        status_card = QFrame()
        status_card.setObjectName("statusCard")
        sc = QVBoxLayout(status_card)
        sc.setContentsMargins(15, 10, 15, 11)
        sc.setSpacing(6)
        srow = QHBoxLayout()
        srow.setSpacing(8)
        overall_title = QLabel("总进度")
        overall_title.setObjectName("sectionTitle")
        srow.addWidget(overall_title)
        self.job_status_label = QLabel("尚未开始")
        self.job_status_label.setStyleSheet("color: #6D7E98; font-size: 12px;")
        srow.addWidget(self.job_status_label)
        srow.addStretch(1)
        self.overall_pct = QLabel("0%")
        self.overall_pct.setStyleSheet("color: #203253; font-size: 15px; font-weight: 800;")
        srow.addWidget(self.overall_pct)
        sc.addLayout(srow)
        self.overall_bar = QProgressBar()
        self.overall_bar.setObjectName("overallBar")
        self.overall_bar.setRange(0, 100)
        self.overall_bar.setValue(0)
        self.overall_bar.setTextVisible(False)
        sc.addWidget(self.overall_bar)
        chips = QHBoxLayout()
        chips.setSpacing(6)
        self.counter_labels: dict[str, QLabel] = {}
        chip_specs = (
            ("completed", "完成", "ok"),
            ("needs_attention", "需关注", "warn"),
            ("skipped", "跳过", "neutral"),
            ("failed", "失败", "bad"),
            ("pending", "待处理", "info"),
        )
        for key, caption, tone in chip_specs:
            label = QLabel(f"{caption} 0")
            label.setProperty("tone", tone)
            self.counter_labels[key] = label
            chips.addWidget(label)
        self._counter_captions = {k: c for k, c, _t in chip_specs}
        chips.addStretch(1)
        sc.addLayout(chips)
        left.addWidget(status_card)

        # Queue card
        queue_card = QFrame()
        queue_card.setObjectName("card")
        qv = QVBoxLayout(queue_card)
        qv.setContentsMargins(14, 11, 14, 10)
        qv.setSpacing(8)
        qhead = QHBoxLayout()
        qhead.setSpacing(4)
        qtitle = QLabel("曲目队列")
        qtitle.setObjectName("sectionTitle")
        self.queue_summary = QLabel("队列为空")
        self.queue_summary.setStyleSheet("color: #748199; font-size: 12px;")
        qhead.addWidget(qtitle)
        qhead.addSpacing(6)
        qhead.addWidget(self.queue_summary)
        qhead.addStretch(1)
        self.restore_btn = QPushButton("恢复上次任务")
        self.restore_btn.setObjectName("linkButton")
        self.restore_btn.setToolTip("从本机状态目录恢复被取消、中断或异常退出的任务")
        self.clear_btn = QPushButton("清空列表")
        self.clear_btn.setObjectName("linkButton")
        qhead.addWidget(self.restore_btn)
        qhead.addWidget(self.clear_btn)
        qv.addLayout(qhead)

        self.queue_stack = QStackedWidget()
        self.queue_stack.setMinimumHeight(168)
        self.queue_stack.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        empty = QFrame()
        empty.setObjectName("emptyState")
        ev = QVBoxLayout(empty)
        ev.setContentsMargins(12, 12, 12, 12)
        ev.setSpacing(5)
        ev.addStretch(1)
        e1 = QLabel("还没有曲目 · 把 .ncm 拖进来开始整理")
        e1.setObjectName("emptyTitle")
        e1.setAlignment(Qt.AlignmentFlag.AlignCenter)
        e2 = QLabel("每首歌都会显示当前阶段、进度与最终结果；失败或需关注的原因会列在“说明”里。")
        e2.setObjectName("emptyHint")
        e2.setAlignment(Qt.AlignmentFlag.AlignCenter)
        e2.setWordWrap(True)
        ev.addWidget(e1)
        ev.addWidget(e2)
        ev.addStretch(1)
        self.queue_stack.addWidget(empty)

        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["文件", "状态", "当前阶段", "进度", "说明"])
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(False)
        self.table.setWordWrap(False)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.table.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(42)
        self.table.verticalHeader().setMinimumSectionSize(38)
        header_view = self.table.horizontalHeader()
        header_view.setFixedHeight(34)
        header_view.setHighlightSections(False)
        header_view.setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        header_view.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        header_view.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        self.table.setColumnWidth(0, 214)
        self.table.setColumnWidth(1, 86)
        self.table.setColumnWidth(2, 112)
        self.table.setColumnWidth(3, 134)
        self.queue_stack.addWidget(self.table)
        qv.addWidget(self.queue_stack, 1)
        left.addWidget(queue_card, 1)

        # Log card
        log_card = QFrame()
        log_card.setObjectName("card")
        lv = QVBoxLayout(log_card)
        lv.setContentsMargins(14, 9, 14, 10)
        lv.setSpacing(6)
        lhead = QHBoxLayout()
        ltitle = QLabel("处理日志")
        ltitle.setObjectName("sectionTitle")
        lhead.addWidget(ltitle)
        lhead.addStretch(1)
        lhint = QLabel("只记录阶段变化 · 凭据自动脱敏")
        lhint.setObjectName("hint")
        lhead.addWidget(lhint)
        lv.addLayout(lhead)
        self.log_view = QPlainTextEdit()
        self.log_view.setObjectName("logView")
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumBlockCount(1200)
        self.log_view.setMinimumHeight(72)
        self.log_view.setMaximumHeight(94)
        self.log_view.setPlaceholderText("等待任务…")
        lv.addWidget(self.log_view)
        left.addWidget(log_card)

        # Right settings sidebar (scrolls when height is tight)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setFixedWidth(354)
        self.settings_scroll = scroll
        self.settings_panel = QWidget()
        self.settings_panel.setObjectName("settingsPanel")
        sp = QVBoxLayout(self.settings_panel)
        sp.setContentsMargins(0, 0, 8, 4)
        sp.setSpacing(10)
        sidebar_title = QLabel("整理策略")
        sidebar_title.setObjectName("sidebarTitle")
        sidebar_sub = QLabel("转换选项随任务保存；Cookie 仅保存在本次内存，绝不落盘")
        sidebar_sub.setObjectName("sidebarSubtitle")
        sidebar_sub.setWordWrap(True)
        sp.addWidget(sidebar_title)
        sp.addWidget(sidebar_sub)

        # --- group: output
        g, body = self._make_group("输出与冲突")
        body.addWidget(self._field_label("输出布局"))
        self.output_mode_combo = QComboBox()
        self.output_mode_combo.addItem("按 语种 / 歌手 归档", "organize")
        self.output_mode_combo.addItem("平铺到输出目录", "archive")
        self._compact_combo(self.output_mode_combo)
        body.addWidget(self.output_mode_combo)
        body.addWidget(self._field_label("输出目录（留空则跟随源文件）"))
        out_row = QHBoxLayout()
        out_row.setSpacing(6)
        self.output_dir_edit = QLineEdit()
        self.output_dir_edit.setPlaceholderText("留空：源文件旁 / NCM整理输出")
        self.output_dir_edit.setClearButtonEnabled(True)
        self.browse_output_btn = QPushButton("浏览")
        self.browse_output_btn.setObjectName("browseButton")
        out_row.addWidget(self.output_dir_edit, 1)
        out_row.addWidget(self.browse_output_btn)
        body.addLayout(out_row)
        body.addWidget(self._field_label("同名冲突策略"))
        self.conflict_combo = QComboBox()
        self.conflict_combo.addItem("跳过已存在（推荐，不改动旧文件）", "skip")
        self.conflict_combo.addItem("自动重命名新输出（保留旧文件）", "rename")
        self.conflict_combo.addItem("显式覆盖（仅校验为本工具发布产物）", "overwrite")
        self._compact_combo(self.conflict_combo)
        body.addWidget(self.conflict_combo)
        self.remove_source_chk = QCheckBox("仅保留转换结果（成功后移除源 NCM 与同名原歌词）")
        self.remove_source_chk.setChecked(True)
        body.addWidget(self.remove_source_chk)
        body.addWidget(self._hint("默认清理源 .ncm 和实际采用的原歌词；仅当音频与歌词落盘并校验成功后才删除，失败或取消不删源文件。写入先落同目录临时文件再原子替换。"))
        sp.addWidget(g)

        # --- group: MP3
        g, body = self._make_group("内部有损 MP3 策略")
        self.mp3_combo = QComboBox()
        self.mp3_combo.addItem("保留原 MP3（原样提取，明确标注有损）", "preserve")
        self.mp3_combo.addItem("跳过内部 MP3（不输出）", "skip")
        self.mp3_combo.addItem("显式有损转码为 FLAC（绝不冒充无损）", "transcode-flac")
        self._compact_combo(self.mp3_combo)
        body.addWidget(self.mp3_combo)
        body.addWidget(self._hint("只认真实魔数：仅原生 FLAC 可无损直出；转码选项会标注有损，且校验解码 PCM 不变。"))
        sp.addWidget(g)

        # --- group: cover
        g, body = self._make_group("封面补全")
        self.fetch_cover_chk = QCheckBox("缺失时联网补抓（网易云公开接口）")
        self.device_cover_chk = QCheckBox("设备兼容规范化（JPEG · ≤960px · RGB）")
        body.addWidget(self.fetch_cover_chk)
        body.addWidget(self.device_cover_chk)
        body.addWidget(self._hint("优先内嵌 NCM 原始封面；仅缺失时联网。启用规范化时只调整输出文件的封面，不重编码音频、不另存原封面。"))
        sp.addWidget(g)

        # --- group: lyrics
        g, body = self._make_group("歌词获取与清洗")
        self.fetch_lyrics_chk = QCheckBox("联网获取主歌词（songId 精确优先）")
        self.lrclib_chk = QCheckBox("启用 LRCLIB 备用源（仅高置信自动应用）")
        self.embed_lyrics_chk = QCheckBox("同步嵌入清洗后的主歌词到 FLAC")
        self.strip_credits_chk = QCheckBox("清洗时移除署名 / 制作信息等噪声行（推荐）")
        self.strip_credits_chk.setChecked(True)
        self.legacy_chk = QCheckBox("兼容旧 GB18030 歌词（仅无 UTF 标记时）")
        for chk in (self.fetch_lyrics_chk, self.lrclib_chk, self.embed_lyrics_chk, self.strip_credits_chk, self.legacy_chk):
            body.addWidget(chk)
        body.addWidget(self._hint("优先读取本地已有歌词（内嵌、同名或按歌曲信息匹配的 .lrc）；联网只作补充。清洗会去掉网址、JSON 残留、宣传语、署名制作行、重复行与多余空白，不改写正文、不伪造时间戳；翻译单独保存，不保留原歌词备份。"))
        sp.addWidget(g)

        # --- group: performance & session
        g, body = self._make_group("性能与会话")
        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(self._field_label("并行任务数"))
        row.addStretch(1)
        self.workers_spin = QSpinBox()
        self.workers_spin.setRange(1, 8)
        self.workers_spin.setValue(2)
        self.workers_spin.setSuffix(" 个")
        self.workers_spin.setFixedWidth(82)
        row.addWidget(self.workers_spin)
        body.addLayout(row)
        body.addWidget(self._field_label("网易云 Cookie（可选）"))
        self.cookie_edit = QLineEdit()
        self.cookie_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.cookie_edit.setPlaceholderText("仅本次会话使用 · 不保存、不写日志")
        self.cookie_edit.setClearButtonEnabled(True)
        self.cookie_edit.setAccessibleName("网易云 Cookie（仅内存）")
        body.addWidget(self.cookie_edit)
        body.addWidget(self._hint("Cookie 可提高歌词接口成功率；只随请求头发送，不会出现在日志、报告或任务文件中。"))
        sp.addWidget(g)
        sp.addStretch(1)
        scroll.setWidget(self.settings_panel)
        content.addWidget(scroll, 0)

    def _make_group(self, title: str) -> tuple[QFrame, QVBoxLayout]:
        frame = QFrame()
        frame.setObjectName("groupCard")
        layout = QVBoxLayout(frame)
        layout.setContentsMargins(14, 11, 14, 12)
        layout.setSpacing(7)
        label = QLabel(title)
        label.setObjectName("groupTitle")
        layout.addWidget(label)
        return frame, layout

    @staticmethod
    def _field_label(text: str) -> QLabel:
        label = QLabel(text)
        label.setObjectName("fieldLabel")
        return label

    @staticmethod
    def _hint(text: str) -> QLabel:
        label = QLabel(text)
        label.setObjectName("hint")
        label.setWordWrap(True)
        return label

    @staticmethod
    def _compact_combo(combo: QComboBox) -> None:
        """Keep long Chinese option labels inside the fixed-width sidebar.

        Default QComboBox sizeHint follows its longest item, which would force
        the whole scroll-area content wider than the viewport (and hide the
        right edge because horizontal scrolling is off).
        """
        combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        combo.setMinimumContentsLength(4)
        combo.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def _wire_signals(self) -> None:
        self.dropzone.pathsDropped.connect(self.add_paths)
        self.dropzone.pickFilesRequested.connect(self._choose_files)
        self.dropzone.pickFolderRequested.connect(self._choose_folder)
        self.start_btn.clicked.connect(self.start)
        self.cancel_btn.clicked.connect(self.cancel)
        self.resume_btn.clicked.connect(self.resume_current)
        self.retry_btn.clicked.connect(self.retry_failed)
        self.restore_btn.clicked.connect(self.restore_last)
        self.clear_btn.clicked.connect(self._on_clear)
        self.open_report_btn.clicked.connect(self.open_report)
        self.browse_output_btn.clicked.connect(self._choose_output_dir)

    # ------------------------------------------------------------- preferences
    def _prefs_path(self) -> Path:
        return data_root(Settings()) / "gui_prefs.json"

    def _load_prefs(self) -> None:
        path = self._prefs_path()
        data: dict[str, Any] = {}
        try:
            if path.is_file():
                raw = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    for key in self.PREF_KEYS:
                        if key in raw:
                            data[key] = raw[key]
                    # v1 的界面把 strip_credits 默认设为未勾选；升级时按新的推荐默认值
                    # 清洗，避免旧偏好让网址/署名等噪声继续漏进歌词。
                    if raw.get("_prefs_version") != 2:
                        data.pop("strip_credits", None)
                        data.pop("remove_source", None)
                    if isinstance(raw.get("last_input_dir"), str):
                        self._last_input_dir = raw["last_input_dir"]
        except Exception:
            data = {}
        self._prefs = data

    def _save_prefs(self, settings: Settings | None = None) -> None:
        try:
            if settings is None:
                try:
                    settings = self._collect_settings()
                except Exception:
                    return
            public = settings.public_dict()
            payload = {key: public.get(key) for key in self.PREF_KEYS}
            payload["last_input_dir"] = self._last_input_dir
            payload["_prefs_version"] = 2
            path = self._prefs_path()
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, path)
        except Exception:
            # Preference persistence must never interrupt conversion.
            pass

    def _apply_controls(self, data: dict[str, Any]) -> None:
        self._syncing_controls = True
        try:
            if "output_dir" in data and data["output_dir"] is not None:
                self.output_dir_edit.setText(str(data["output_dir"]))
            for attr, key in (
                ("output_mode_combo", "output_mode"),
                ("conflict_combo", "conflict_policy"),
                ("mp3_combo", "mp3_policy"),
            ):
                combo = getattr(self, attr)
                idx = combo.findData(data.get(key))
                if idx >= 0:
                    combo.setCurrentIndex(idx)
            for attr, key in (
                ("device_cover_chk", "device_compat_cover"),
                ("fetch_cover_chk", "fetch_cover_online"),
                ("fetch_lyrics_chk", "fetch_lyrics_online"),
                ("lrclib_chk", "use_lrclib"),
                ("strip_credits_chk", "strip_credits"),
                ("remove_source_chk", "remove_source"),
                ("embed_lyrics_chk", "embed_lyrics_in_flac"),
                ("legacy_chk", "allow_legacy_gb18030"),
            ):
                if key in data:
                    getattr(self, attr).setChecked(bool(data[key]))
            if "max_workers" in data:
                try:
                    self.workers_spin.setValue(max(1, min(8, int(data["max_workers"]))))
                except Exception:
                    pass
        finally:
            self._syncing_controls = False

    def _collect_settings(self) -> Settings:
        settings = Settings(
            output_dir=self.output_dir_edit.text().strip() or None,
            output_mode=str(self.output_mode_combo.currentData()),
            conflict_policy=str(self.conflict_combo.currentData()),
            mp3_policy=str(self.mp3_combo.currentData()),
            device_compat_cover=self.device_cover_chk.isChecked(),
            fetch_cover_online=self.fetch_cover_chk.isChecked(),
            fetch_lyrics_online=self.fetch_lyrics_chk.isChecked(),
            use_lrclib=self.lrclib_chk.isChecked(),
            strip_credits=self.strip_credits_chk.isChecked(),
            remove_source=self.remove_source_chk.isChecked(),
            embed_lyrics_in_flac=self.embed_lyrics_chk.isChecked(),
            allow_legacy_gb18030=self.legacy_chk.isChecked(),
            max_workers=self.workers_spin.value(),
            cookie=self.cookie_edit.text().strip() or None,
        )
        settings.validate()
        return settings

    @staticmethod
    def _cookie_from(settings: Settings) -> str | None:
        return getattr(settings, "cookie", None)

    def _settings_from_job(self, job: dict[str, Any], cookie: str | None) -> Settings:
        saved = job.get("settings") if isinstance(job.get("settings"), dict) else {}
        valid = {f.name for f in fields(Settings) if f.name != "cookie"}
        kwargs = {k: v for k, v in saved.items() if k in valid}
        kwargs["cookie"] = cookie
        settings = Settings(**kwargs)
        settings.validate()
        return settings

    # ------------------------------------------------------------------ events
    def dragEnterEvent(self, event: QDragEnterEvent) -> None:  # noqa: N802
        mime = event.mimeData()
        if self._worker is None and mime is not None and mime.hasUrls() and any(u.isLocalFile() for u in mime.urls()):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dropEvent(self, event: QDropEvent) -> None:  # noqa: N802
        mime = event.mimeData()
        paths = [u.toLocalFile() for u in mime.urls() if u.isLocalFile()] if mime is not None and mime.hasUrls() else []
        if paths and self._worker is None:
            event.acceptProposedAction()
            self.add_paths(paths)
        else:
            event.ignore()

    def closeEvent(self, event) -> None:  # noqa: N802
        self._save_prefs()
        if self._worker is not None:
            self._close_when_done = True
            self.cancel()
            event.ignore()
            return
        event.accept()

    # ------------------------------------------------------------------ logging
    def _log(self, text: str, *, cookie: str | None = None) -> None:
        secret = cookie if cookie is not None else self._cookie_from(self._collect_settings_safe())
        line = redact(str(text), secret)
        self.log_view.appendPlainText(f"[{_now()}] {_shorten(line, 420)}")
        bar = self.log_view.verticalScrollBar()
        bar.setValue(bar.maximum())

    def _collect_settings_safe(self) -> Settings:
        try:
            return self._collect_settings()
        except Exception:
            return Settings()

    # ------------------------------------------------------------------ queue
    def _choose_files(self) -> None:
        if self._worker is not None:
            return
        paths, _ = QFileDialog.getOpenFileNames(self, "选择网易云 NCM 文件", self._last_input_dir or "", "网易云 NCM (*.ncm);;所有文件 (*)")
        if paths:
            self._last_input_dir = str(Path(paths[0]).parent)
            self.add_paths(paths)

    def _choose_folder(self) -> None:
        if self._worker is not None:
            return
        path = QFileDialog.getExistingDirectory(self, "选择包含 NCM 的文件夹", self._last_input_dir or "")
        if path:
            self._last_input_dir = path
            self.add_paths([path])

    def _choose_output_dir(self) -> None:
        if self._worker is not None:
            return
        current = self.output_dir_edit.text().strip() or self._last_input_dir or ""
        path = QFileDialog.getExistingDirectory(self, "选择输出目录", current)
        if path:
            self.output_dir_edit.setText(path)

    def add_paths(self, paths: Iterable[str]) -> None:
        """Queue dropped/selected files or folders (deduplicated)."""
        if self._worker is not None:
            self._log("任务进行中，暂不接受新文件；完成或取消后再添加。")
            return
        candidates = [str(p) for p in paths if str(p)]
        accepted: list[str] = []
        for raw in candidates:
            try:
                p = Path(raw).expanduser()
                absolute = Path(os.path.abspath(str(p)))
            except Exception:
                self._log(f"忽略无法识别的路径：{_shorten(raw, 80)}")
                continue
            if not absolute.exists():
                self._log(f"忽略不存在的路径：{absolute.name or _shorten(raw, 60)}")
                continue
            if absolute.is_dir():
                marker = os.path.normcase(str(absolute))
                if marker not in {os.path.normcase(x) for x in self._queue_inputs}:
                    accepted.append(str(absolute))
                    self._last_input_dir = str(absolute.parent)
            elif absolute.is_file():
                if absolute.suffix.lower() != ".ncm":
                    self._log(f"忽略非 .ncm 文件：{absolute.name}")
                    continue
                marker = os.path.normcase(str(absolute))
                if marker not in {os.path.normcase(x) for x in self._queue_inputs}:
                    accepted.append(str(absolute))
                    self._last_input_dir = str(absolute.parent)
            else:
                self._log(f"忽略非常规文件：{absolute.name}")
        if not accepted:
            return
        # Adding new material after a finished/failed job starts a new queue view.
        if self._job is not None and self._worker is None:
            self._job = None
            self._job_settings = None
            self._report_path = None
            self._items_by_id = {}
            self._last_stage_logged.clear()
        self._queue_inputs.extend(accepted)
        self._render_queue_placeholders()
        n_files = sum(1 for x in accepted if Path(x).is_file())
        n_dirs = len(accepted) - n_files
        parts = []
        if n_files:
            parts.append(f"{n_files} 个文件")
        if n_dirs:
            parts.append(f"{n_dirs} 个文件夹（开始时递归扫描 .ncm）")
        self._log(f"已加入队列：{'、'.join(parts)}，当前共 {len(self._queue_inputs)} 项输入。")
        self._refresh_overall()
        self._refresh_controls()

    def _render_queue_placeholders(self) -> None:
        self.table.setRowCount(0)
        self._rows = {}
        self._row_keys = []
        for index, raw in enumerate(self._queue_inputs):
            key = f"input:{index}"
            path = Path(raw)
            is_dir = path.is_dir()
            item = {
                "id": key,
                "file_name": ("文件夹 · " if is_dir else "") + path.name,
                "source_path": str(path),
                "status": "pending",
                "stage": "待扫描 .ncm" if is_dir else "等待开始",
                "stage_key": "queued",
                "progress": 0.0,
                "progress_mode": "determinate",
                "detail": "递归查找 .ncm（忽略其他文件）" if is_dir else "就绪",
            }
            self._items_by_id[key] = item
            self._append_row(key, item)
        self.queue_stack.setCurrentIndex(1 if self._row_keys else 0)

    def _append_row(self, key: str, item: dict[str, Any]) -> None:
        row = self.table.rowCount()
        self.table.insertRow(row)
        name_item = QTableWidgetItem()
        stage_item = QTableWidgetItem()
        detail_item = QTableWidgetItem()
        name_font = QFont(name_item.font())
        name_font.setBold(True)
        name_item.setFont(name_font)
        self.table.setItem(row, 0, name_item)
        badge = BadgeCell(item.get("status", "pending"))
        self.table.setCellWidget(row, 1, badge)
        self.table.setItem(row, 2, stage_item)
        progress = ProgressCell()
        self.table.setCellWidget(row, 3, progress)
        self.table.setItem(row, 4, detail_item)
        self._rows[key] = {
            "row": row,
            "name": name_item,
            "badge": badge,
            "stage": stage_item,
            "progress": progress,
            "detail": detail_item,
        }
        self._row_keys.append(key)
        self._refresh_row(key, item)

    def _refresh_row(self, key: str, item: dict[str, Any]) -> None:
        widgets = self._rows.get(key)
        if not widgets:
            return
        status = str(item.get("status") or "pending")
        source = str(item.get("source_path") or "")
        name = str(item.get("file_name") or (Path(source).name if source else key))
        stage = str(item.get("stage") or ("等待" if status == "pending" else STATUS_LABEL.get(status, status)))
        detail = self._detail_text(item)
        widgets["name"].setText(name)
        widgets["name"].setToolTip(source or name)
        widgets["badge"].set_status(status)
        widgets["stage"].setText(stage)
        widgets["stage"].setToolTip(stage)
        widgets["progress"].set_progress(item.get("progress"), status, str(item.get("progress_mode") or "determinate"))
        widgets["detail"].setText(_shorten(detail, 120))
        widgets["detail"].setToolTip(detail or stage)
        widgets["detail"].setForeground(QBrush(QColor("#B4233C" if status == "failed" else "#5E6F89" if status in ("pending", "skipped", "cancelled") else "#334563")))

    @staticmethod
    def _detail_text(item: dict[str, Any]) -> str:
        status = item.get("status")
        result = item.get("result") if isinstance(item.get("result"), dict) else {}
        if status == "failed":
            err = item.get("error") if isinstance(item.get("error"), dict) else {}
            return str(err.get("message") or "处理失败，详见 JSON 报告")
        if status == "skipped":
            return str(result.get("message") or result.get("reason") or "按策略跳过")
        if status in ("completed", "needs_attention"):
            delivered = result.get("delivered") if isinstance(result.get("delivered"), dict) else {}
            label = str(delivered.get("losslessness_label") or result.get("message") or "已输出")
            warnings = result.get("warnings") or []
            if status == "needs_attention" and warnings:
                return f"{label} · {warnings[-1]}"
            return label
        if status == "cancelled":
            return "已取消，未完成内容可继续处理"
        if status == "running":
            detail = str(item.get("detail") or "")
            return detail or str(item.get("stage") or "处理中")
        if status == "publishing":
            return "正在校验并原子发布输出文件"
        return str(item.get("detail") or item.get("stage") or "等待开始")

    def _render_job(self, job: dict[str, Any]) -> None:
        self.table.setRowCount(0)
        self._rows = {}
        self._row_keys = []
        self._items_by_id = {}
        for item in job.get("items") or []:
            key = str(item.get("id"))
            self._items_by_id[key] = copy.deepcopy(item)
            self._append_row(key, self._items_by_id[key])
        self.queue_stack.setCurrentIndex(1 if self._row_keys else 0)

    def _row_count(self) -> int:
        return self.table.rowCount()

    # ---------------------------------------------------------------- actions
    def is_busy(self) -> bool:
        return self._worker is not None

    @property
    def current_job(self) -> dict[str, Any] | None:
        return self._job

    @property
    def report_path(self) -> str | None:
        return self._report_path

    def _refresh_restore_available(self) -> None:
        self._restore_job_id = None
        try:
            candidate = JobStore(Settings()).latest_resumable()
            if candidate:
                self._restore_job_id = candidate.get("job_id")
        except Exception:
            self._restore_job_id = None

    def _refresh_controls(self) -> None:
        busy = self._worker is not None
        job = self._job
        items = list(job.get("items") or []) if job else []
        pending_or_cancelled = any(it.get("status") in ("pending", "cancelled", "running", "publishing") for it in items)
        failed = any(it.get("status") == "failed" for it in items)
        job_status = str(job.get("status") or "") if job else ""
        resumable = bool(job and (pending_or_cancelled or (job_status in RESUMABLE_JOB and job_status not in ("completed", "completed_with_issues"))))
        self.start_btn.setEnabled(not busy and bool(self._queue_inputs))
        self.cancel_btn.setEnabled(busy and not self._cancel_requested)
        self.cancel_btn.setText("正在取消…" if (busy and self._cancel_requested) else "取消")
        self.resume_btn.setVisible(bool(job is not None and (resumable or job_status == "cancelled")))
        self.resume_btn.setEnabled(not busy and resumable)
        self.retry_btn.setEnabled(not busy and failed)
        self.open_report_btn.setEnabled(not busy and bool(self._report_path) and Path(self._report_path).is_file())
        self.restore_btn.setEnabled(not busy and bool(self._restore_job_id))
        self.clear_btn.setEnabled(not busy and (bool(self._queue_inputs) or job is not None))
        self.dropzone.pick_file_btn.setEnabled(not busy)
        self.dropzone.pick_dir_btn.setEnabled(not busy)
        self.settings_panel.setEnabled(not busy)

    def _set_counter(self, key: str, value: int) -> None:
        label = self.counter_labels.get(key)
        if label is None:
            return
        label.setText(f"{self._counter_captions[key]} {value}")

    def _refresh_overall(self) -> None:
        job = self._job
        if job is None:
            n = len(self._queue_inputs)
            self.overall_bar.setValue(0)
            self.overall_bar.setStyleSheet("")
            self.overall_pct.setText("0%")
            if self._worker is not None:
                self.job_status_label.setText("正在扫描输入…")
            elif self._worker_error:
                self.job_status_label.setText(self._worker_error)
            else:
                self.job_status_label.setText("已加入队列 · 等待开始" if n else "尚未开始")
            for key in self.counter_labels:
                self._set_counter(key, n if key == "pending" else 0)
            inputs_n = len(self._queue_inputs)
            self.queue_summary.setText(f"待开始 {inputs_n} 项输入" if inputs_n else "队列为空")
            return
        items = list(job.get("items") or [])
        total = len(items)
        counts = {k: 0 for k in ("completed", "needs_attention", "skipped", "failed", "pending", "cancelled", "running")}
        weighted = 0.0
        for it in items:
            st = str(it.get("status") or "pending")
            if st in ("publishing",):
                st = "running"
            if st not in counts:
                st = "pending"
            counts[st] += 1
            if st in TERMINAL_ITEM:
                weighted += 1.0
            elif st == "running":
                weighted += max(0.0, min(1.0, float(it.get("progress") or 0.0)))
        pct = int(round(weighted / total * 100.0)) if total else 0
        pct = max(0, min(100, pct))
        self.overall_bar.setValue(pct)
        self.overall_pct.setText(f"{pct}%")
        job_status = str(job.get("status") or "pending")
        if self._worker is not None:
            label = "正在整理" if not self._cancel_requested else "正在安全取消…"
            if self._worker_error:
                label = f"任务异常 · {self._worker_error}"
        else:
            label = JOB_STATUS_LABEL.get(job_status, "准备中")
            if self._worker_error:
                label = f"任务异常 · {self._worker_error}"
        self.job_status_label.setText(label)
        # Overall bar color reflects outcome.
        if job_status in ("completed",) and not (self._worker is not None):
            chunk_color = "#19A875"
        elif job_status in ("completed_with_issues", "cancelled", "interrupted") and not (self._worker is not None):
            chunk_color = "#E2A128" if job_status == "completed_with_issues" else "#A8B6CB"
        else:
            chunk_color = "#4163EE"
        self.overall_bar.setStyleSheet(
            "QProgressBar { background: #E8EDF7; border: none; border-radius: 5px; }"
            f"QProgressBar::chunk {{ background: {chunk_color}; border-radius: 5px; }}"
        )
        self._set_counter("completed", counts["completed"])
        self._set_counter("needs_attention", counts["needs_attention"])
        self._set_counter("skipped", counts["skipped"])
        self._set_counter("failed", counts["failed"])
        self._set_counter("pending", counts["pending"] + counts["cancelled"] + counts["running"])
        running = counts["running"]
        if self._worker is not None:
            self.queue_summary.setText(f"共 {total} 首 · 处理中 {running} · 等待 {counts['pending'] + counts['cancelled']}")
        else:
            self.queue_summary.setText(f"共 {total} 首 · 任务 #{str(job.get('job_id') or '')[:8]}")

    def start(self) -> None:
        if self._worker is not None:
            return
        if not self._queue_inputs:
            return
        try:
            settings = self._collect_settings()
        except Exception as exc:
            self._worker_error = f"设置无效：{_shorten(exc, 80)}"
            self._log(self._worker_error)
            self._refresh_overall()
            return
        self._save_prefs(settings)
        self._job = None
        self._job_settings = settings
        self._report_path = None
        self._worker_error = None
        self._items_by_id = {}
        self._last_stage_logged.clear()
        self._queue_inputs_backup = list(self._queue_inputs)
        self._launch_worker(worker_inputs=list(self._queue_inputs), job=None, retry_failed=False, settings=settings)
        self._log(f"开始扫描 {len(self._queue_inputs_backup)} 项输入…", cookie=settings.cookie)

    def _launch_worker(
        self,
        *,
        worker_inputs: list[str] | None,
        job: dict[str, Any] | None,
        retry_failed: bool,
        settings: Settings,
    ) -> None:
        if self._worker is not None:
            return
        worker = JobWorker(settings, inputs=worker_inputs, job=job, retry_failed=retry_failed, parent=self)
        worker.event.connect(self._on_worker_event)
        worker.finished_job.connect(self._on_job_done)
        worker.failed_start.connect(self._on_worker_failed)
        worker.no_inputs.connect(self._on_no_inputs)
        worker.finished.connect(self._on_worker_thread_finished)
        self._worker = worker
        self._cancel_requested = False
        self.cancel_btn.setText("取消")
        self._refresh_controls()
        worker.start()

    def cancel(self) -> None:
        if self._worker is None or self._cancel_requested:
            return
        self._cancel_requested = True
        self._worker.request_cancel()
        self.cancel_btn.setEnabled(False)
        self.cancel_btn.setText("正在取消…")
        self.job_status_label.setText("正在安全取消…")
        self._log("已请求取消：当前步骤安全收尾后停止，已完成的结果会保留，未完成项可继续。")

    def _load_for_existing(self, job_id: str) -> dict[str, Any]:
        return JobStore(Settings()).load(job_id)

    def resume_current(self) -> None:
        if self._worker is not None or not self._job:
            return
        job_id = str(self._job.get("job_id") or "")
        if not job_id:
            return
        try:
            job = self._load_for_existing(job_id)
        except Exception as exc:
            self._log(f"无法读取待继续的任务：{_shorten(exc, 120)}")
            return
        self._launch_existing(job, retry_failed=False, message="继续未完成任务")

    def retry_failed(self) -> None:
        if self._worker is not None or not self._job:
            return
        job_id = str(self._job.get("job_id") or "")
        try:
            job = self._load_for_existing(job_id)
        except Exception as exc:
            self._log(f"无法读取任务以重试：{_shorten(exc, 120)}")
            return
        failed_count = sum(1 for it in job.get("items", []) if it.get("status") == "failed")
        if not failed_count:
            return
        self._launch_existing(job, retry_failed=True, message=f"重试 {failed_count} 首失败曲目")

    def restore_last(self) -> None:
        if self._worker is not None:
            return
        self._refresh_restore_available()
        if not self._restore_job_id:
            self._log("没有可恢复的上次任务。")
            return
        try:
            job = JobStore(Settings()).load(self._restore_job_id)
        except Exception as exc:
            self._log(f"无法读取上次任务：{_shorten(exc, 120)}")
            return
        self._launch_existing(job, retry_failed=False, message="恢复上次未完成任务")

    def _launch_existing(self, job: dict[str, Any], *, retry_failed: bool, message: str) -> None:
        if self._worker is not None:
            return
        job_id = str(job.get("job_id") or "")
        try:
            settings = self._settings_from_job(job, self.cookie_edit.text().strip() or None)
        except Exception as exc:
            self._log(f"任务保存的设置不兼容：{_shorten(exc, 120)}")
            return
        # Controls mirror the task's original settings; cookie stays in memory only.
        saved_view = dict(job.get("settings") or {})
        self._apply_controls(saved_view)
        self._job = job
        self._job_settings = settings
        self._report_path = str(job.get("report_path") or JobStore(settings).report_file(job_id))
        self._worker_error = None
        self._queue_inputs = []
        self._last_stage_logged.clear()
        self._render_job(job)
        self._refresh_overall()
        self._log(f"{message} #{job_id[:8]}（沿用原任务设置）。")
        self._launch_worker(worker_inputs=None, job=job, retry_failed=retry_failed, settings=settings)

    def _on_clear(self) -> None:
        if self._worker is not None:
            return
        self._queue_inputs = []
        self._job = None
        self._job_settings = None
        self._report_path = None
        self._worker_error = None
        self._items_by_id = {}
        self._rows = {}
        self._row_keys = []
        self.table.setRowCount(0)
        self.queue_stack.setCurrentIndex(0)
        self._log("已清空当前队列。历史任务与 JSON 报告仍保留在本机数据目录。")
        self._refresh_restore_available()
        self._refresh_overall()
        self._refresh_controls()

    def open_report(self) -> None:
        if not self._report_path:
            return
        path = Path(self._report_path)
        if not path.is_file():
            self._log("报告文件尚不存在；任务结束后会自动写出。")
            return
        ok = QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))
        if not ok:
            self._log(f"系统未能打开报告，请手动访问：{path}")

    # ----------------------------------------------------------- worker events
    def _on_worker_event(self, event: str, payload: object) -> None:
        if not isinstance(payload, dict):
            return
        if event == "job_created":
            job = payload.get("job")
            if not isinstance(job, dict):
                return
            self._job = job
            self._report_path = str(job.get("report_path") or self._report_path or "")
            self._queue_inputs = []
            self._worker_error = None
            self._last_stage_logged.clear()
            self._render_job(job)
            ignored = job.get("ignored_inputs") or []
            total = len(job.get("items") or [])
            self._log(f"扫描完成：发现 {total} 首 .ncm" + (f"，忽略 {len(ignored)} 项非 NCM/不可用输入。" if ignored else "。"))
            for entry in ignored[:3]:
                if isinstance(entry, dict):
                    self._log(f"忽略：{Path(str(entry.get('path') or '')).name} · {_shorten(entry.get('reason') or '', 60)}")
            if len(ignored) > 3:
                self._log(f"另有 {len(ignored) - 3} 项被忽略，完整列表见 JSON 报告。")
            self._refresh_overall()
            self._refresh_controls()
            return
        if event == "job_started":
            if self._job is not None:
                self._job["status"] = "running"
            self._refresh_overall()
            return
        if event == "job_finished":
            # job_finished is handled exactly once in _on_job_done.
            return
        if not isinstance(payload.get("item"), dict):
            return
        incoming = payload["item"]
        key = str(incoming.get("id"))
        if not key:
            return
        previous = self._items_by_id.get(key)
        if event == "item_started":
            attempts = incoming.get("attempts")
            self._log(f"[{key}] {incoming.get('file_name', '')} · 开始处理（第 {attempts} 次）")
        elif event == "stage":
            signature = (incoming.get("stage_key"), incoming.get("stage_status"))
            if self._last_stage_logged.get(key) != signature:
                self._last_stage_logged[key] = signature
                detail = incoming.get("detail") or ""
                suffix = f" · {_shorten(detail, 120)}" if detail else ""
                self._log(f"[{key}] {incoming.get('file_name', '')} · {incoming.get('stage') or incoming.get('stage_key')}{suffix}")
        elif event == "item_finished":
            status = incoming.get("status")
            detail = self._detail_text(incoming)
            self._log(f"[{key}] {incoming.get('file_name', '')} · {STATUS_LABEL.get(str(status), str(status))}：{_shorten(detail, 180)}")
        self._items_by_id[key] = incoming
        if self._job is not None and isinstance(self._job.get("items"), list):
            for idx, entry in enumerate(self._job["items"]):
                if isinstance(entry, dict) and str(entry.get("id")) == key:
                    self._job["items"][idx] = incoming
                    break
        self._refresh_row(key, incoming)
        self._refresh_overall()

    def _on_job_done(self, final_job: object) -> None:
        if not isinstance(final_job, dict):
            return
        self._job = final_job
        self._report_path = str(final_job.get("report_path") or self._report_path or "")
        self._worker_error = None
        self._render_job(final_job)
        counts = {k: 0 for k in ("completed", "needs_attention", "skipped", "failed", "cancelled", "pending", "running")}
        for it in final_job.get("items") or []:
            st = str(it.get("status") or "pending")
            counts[st if st in counts else "pending"] += 1
        self._log(
            "任务结束：{label} · 完成 {completed} / 需关注 {needs_attention} / 跳过 {skipped} / 失败 {failed} / 未完成 {rest}。".format(
                label=JOB_STATUS_LABEL.get(str(final_job.get("status")), str(final_job.get("status"))),
                rest=counts["pending"] + counts["cancelled"] + counts["running"],
                **counts,
            )
        )
        if self._report_path:
            self._log(f"JSON 报告已写入：{self._report_path}")
        if counts["cancelled"] or counts["pending"]:
            self._log("未完成项已安全保存，可点击“继续任务”。")
        self._refresh_restore_available()
        self._refresh_overall()
        self._refresh_controls()

    def _on_no_inputs(self, payload: object) -> None:
        self._worker_error = "未发现 .ncm 文件"
        # Keep the user's queued inputs so they can add a folder or retry.
        self._log("未发现可处理的 .ncm 文件。请确认文件夹中包含 .ncm（递归扫描），或换一个输入。")
        ignored = payload.get("ignored") if isinstance(payload, dict) else None
        if isinstance(ignored, list):
            for entry in ignored[:3]:
                if isinstance(entry, dict):
                    self._log(f"忽略：{Path(str(entry.get('path') or '')).name} · {_shorten(entry.get('reason') or '', 60)}")
        self._refresh_overall()

    def _on_worker_failed(self, message: str) -> None:
        secret = self._cookie_from(self._collect_settings_safe())
        safe = redact(_shorten(message, 360), secret)
        self._worker_error = f"任务异常：{safe}"
        self._log(f"任务异常：{safe}")
        self.job_status_label.setText(_shorten(self._worker_error, 90))
        self._refresh_controls()

    def _on_worker_thread_finished(self) -> None:
        worker = self.sender()
        if isinstance(worker, JobWorker) and worker is self._worker:
            self._worker = None
            worker.deleteLater()
        self._refresh_restore_available()
        if self._worker_error and self._job is None:
            self.job_status_label.setText(_shorten(self._worker_error, 90))
        self._refresh_overall()
        self._refresh_controls()
        if self._close_when_done:
            self._close_when_done = False
            QTimer.singleShot(0, self.close)


# ---------------------------------------------------------------------------
# Application entry point
# ---------------------------------------------------------------------------


def launch_gui(initial_inputs: Iterable[str] | None = None) -> int:
    """Start the Qt event loop.  Imports stay here so CLI use never needs Qt."""
    app = QApplication.instance()
    owns_app = app is None
    if app is None:
        app = QApplication(sys.argv[:1])
        app.setApplicationName(APP_NAME_EN)
        app.setApplicationDisplayName(APP_NAME)
        app.setOrganizationName("NCM Studio")
        app.setStyle("Fusion")
    if isinstance(app, QApplication):
        app.setStyleSheet(STYLESHEET)
    window = NCMStudioWindow(initial_inputs=list(initial_inputs or []))
    if isinstance(app, QApplication) and app.primaryScreen() is not None:
        available = app.primaryScreen().availableGeometry()
        width = min(1340, max(1080, available.width() - 40))
        height = min(850, max(680, available.height() - 56))
        window.resize(width, height)
    else:
        window.resize(1340, 850)
    window.show()
    if owns_app:
        return int(app.exec())
    return 0


__all__ = ["JobWorker", "NCMStudioWindow", "launch_gui"]
