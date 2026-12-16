"""Virtual Windows dialog: redirected-profile app copies, Windows Sandbox and Follow Host."""

from __future__ import annotations

import subprocess
import time
from pathlib import Path

from PySide6.QtCore import QObject, QPoint, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QMouseEvent, QPainter, QPen
from PySide6.QtWidgets import QFileDialog, QHBoxLayout, QLabel, QLineEdit, QVBoxLayout, QWidget

from macrocorder.core.virtual_windows import SLOT_COUNT, SandboxResult
from macrocorder.core.win32_input import find_process_windows
from macrocorder.ui.themes import ThemePalette, build_stylesheet
from macrocorder.ui.widgets import (
    IOSCard,
    IOSPillButton,
    IOSSegmentedControl,
    IOSSettingRow,
    IOSToggleSwitch,
    TrafficLightDot,
)
from macrocorder.ui.window_drag import ScreenChangeSizeGuard, start_system_move

PROFILE_HINT = (
    "Starts the app with its AppData and Temp folders redirected to the chosen slot. Best effort: many apps "
    "also use the registry or other folders and still share your settings and login. An app that looks for a "
    "running copy through files in those folders won't see the other one. Other checks are not touched: if the "
    "app allows only one copy, that is reported here."
)
SANDBOX_READY_TEXT = "WindowsSandbox.exe is ready. Opens a separate Windows with Macrocorder as follower."
SANDBOX_MISSING_TEXT = (
    "Windows Sandbox is not enabled, and Windows 11 Home does not officially include it. The button writes the "
    ".wsb file plus an unofficial enabler script that you can choose to run."
)
FOLLOW_HINT = "Mirror the Macrocorder that shares this macros folder"
FOLLOW_OFF_TEXT = "Off: this Macrocorder is the host. Turn it on only in the second one, never in both."
FOLLOW_ON_TEXT = "On: plays the host's macro on the target window picked here. Record / play hotkeys are ignored."


class NewWindowWatcher(QObject):
    """Waits without blocking until a just started process shows a window, exits or times out."""

    found = Signal(object)  # hwnd
    failed = Signal(str)  # user-facing reason

    POLL_MS = 250
    TIMEOUT_SEC = 20.0
    STABLE_POLLS = 4  # skips most splash screens, which are gone again within a second

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._proc: subprocess.Popen | None = None
        self._deadline = 0.0
        self._candidate: int | None = None
        self._seen = 0
        self._timer = QTimer(self)
        self._timer.setInterval(self.POLL_MS)
        self._timer.timeout.connect(self.poll)

    @property
    def is_active(self) -> bool:
        return self._timer.isActive()

    def start(self, proc: subprocess.Popen) -> None:
        self._proc = proc
        self._candidate, self._seen = None, 0
        self._deadline = time.monotonic() + self.TIMEOUT_SEC
        self._timer.start()

    def stop(self) -> None:
        self._timer.stop()

    def poll(self) -> None:
        if self._proc is None:
            return
        windows = find_process_windows(self._proc.pid)
        if windows:
            if self._candidate not in windows:
                self._candidate, self._seen = windows[0], 0
            self._seen += 1
            if self._seen >= self.STABLE_POLLS:
                self.stop()
                self.found.emit(self._candidate)
            return
        self._candidate = None
        if self._proc.poll() is not None:
            self.stop()
            self.failed.emit(
                "The app closed again without keeping a window open. It probably allows only one copy, or "
                "handed over to another process. If a new window did open, add it with + Follower."
            )
        elif time.monotonic() >= self._deadline:
            self.stop()
            self.failed.emit(
                f"No new window appeared within {self.TIMEOUT_SEC:.0f} seconds. The app may allow only one copy. "
                "If it opens later, add it with + Follower."
            )


class VirtualWindowDialog(QWidget):
    """View only: the main window carries out the requests and reports back through setters."""

    launch_requested = Signal(str, int)  # exe path, slot
    sandbox_requested = Signal()
    open_folder_requested = Signal()
    follow_host_toggled = Signal(bool)

    WINDOW_RADIUS = 20
    WIDTH = 540
    TEXT_WIDTH = WIDTH - 2 * (16 + 16)  # window and card margins

    def __init__(self, theme: ThemePalette, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Virtual Windows")
        self.setWindowFlags(Qt.WindowType.Dialog | Qt.WindowType.FramelessWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setFixedWidth(self.WIDTH)
        self._size_guard = ScreenChangeSizeGuard(self)
        self._theme = theme
        self._drag_offset: QPoint | None = None
        self._auto_path = ""
        self._locked = False
        self._busy = False
        self._wrapped: list[QLabel] = []

        outer = QVBoxLayout(self)
        outer.setContentsMargins(16, 12, 16, 16)
        outer.setSpacing(10)

        bar = QHBoxLayout()
        bar.setSpacing(10)
        self.close_dot = TrafficLightDot("#FF5F57", "×", "Close")
        self.close_dot.clicked.connect(self.close)
        title = QLabel("Virtual Windows")
        title.setObjectName("TitleText")
        bar.addWidget(self.close_dot)
        bar.addWidget(title)
        bar.addStretch(1)
        outer.addLayout(bar)

        outer.addWidget(self._build_profile_card())
        outer.addWidget(self._build_sandbox_card())
        outer.addWidget(self._build_follow_card())
        self.apply_theme(theme)

    # --- Construction -------------------------------------------------------
    @staticmethod
    def _card(header: str = "") -> tuple[IOSCard, QVBoxLayout]:
        card = IOSCard()
        lay = QVBoxLayout(card)
        lay.setContentsMargins(16, 12, 16, 12)
        lay.setSpacing(8)
        if header:
            lbl = QLabel(header)
            lbl.setObjectName("SectionHeader")
            lay.addWidget(lbl)
        return card, lay

    def _text(self, text: str = "", name: str = "MutedText") -> QLabel:
        lbl = QLabel(text)
        lbl.setObjectName(name)
        lbl.setWordWrap(True)
        lbl.setTextFormat(Qt.TextFormat.PlainText)
        self._wrapped.append(lbl)
        return lbl

    def _build_profile_card(self) -> IOSCard:
        self.profile_card, lay = self._card("ISOLATED PROFILE APP WINDOW")
        lay.addWidget(self._text(PROFILE_HINT))

        path_row = QHBoxLayout()
        path_row.setSpacing(8)
        self.exe_input = QLineEdit()
        self.exe_input.setPlaceholderText("Path of the app's .exe")
        self.exe_input.setFixedHeight(34)
        self.browse_btn = IOSPillButton("Browse .exe…", height=34, radius=10)
        self.browse_btn.clicked.connect(self._browse)
        path_row.addWidget(self.exe_input, 1)
        path_row.addWidget(self.browse_btn)
        lay.addLayout(path_row)

        launch_row = QHBoxLayout()
        launch_row.setSpacing(8)
        self.slot_segment = IOSSegmentedControl([f"Slot {i + 1}" for i in range(SLOT_COUNT)], height=34)
        self.launch_btn = IOSPillButton("Launch && Auto-Follow", variant="blurple", height=34, radius=10)
        self.launch_btn.clicked.connect(self._request_launch)
        launch_row.addWidget(self.slot_segment, 1)
        launch_row.addWidget(self.launch_btn)
        lay.addLayout(launch_row)

        self.launch_status = self._text("Pick the main window first; the new window will follow it.", "SubtitleText")
        lay.addWidget(self.launch_status)
        return self.profile_card

    def _build_sandbox_card(self) -> IOSCard:
        self.sandbox_card, lay = self._card("WINDOWS SANDBOX")
        self.sandbox_status = self._text(name="SubtitleText")
        self.sandbox_status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        lay.addWidget(self.sandbox_status)
        row = QHBoxLayout()
        row.setSpacing(8)
        self.sandbox_btn = IOSPillButton("Launch Virtual Windows (.wsb)", variant="blurple", height=34, radius=10)
        self.sandbox_btn.clicked.connect(lambda: self.sandbox_requested.emit())
        self.folder_btn = IOSPillButton("Open Folder", height=34, radius=10)
        self.folder_btn.clicked.connect(lambda: self.open_folder_requested.emit())
        self.folder_btn.setVisible(False)
        row.addWidget(self.sandbox_btn, 1)
        row.addWidget(self.folder_btn)
        lay.addLayout(row)
        return self.sandbox_card

    def _build_follow_card(self) -> IOSCard:
        self.follow_card, lay = self._card()
        self.sw_follow_host = IOSToggleSwitch(checked=False, accent="blurple")
        self.sw_follow_host.toggled.connect(self._on_follow_toggled)
        row = IOSSettingRow("Follow Host Macrocorder", FOLLOW_HINT, self.sw_follow_host)
        row.layout().setContentsMargins(0, 0, 0, 0)
        self.follow_status = self._text(FOLLOW_OFF_TEXT)
        lay.addWidget(row)
        lay.addWidget(self.follow_status)
        return self.follow_card

    # --- User actions -------------------------------------------------------
    def _browse(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Pick an app", self.exe_input.text().strip(), "Programs (*.exe)")
        if path:
            self.exe_input.setText(str(Path(path)))

    def _request_launch(self) -> None:
        self.launch_requested.emit(self.exe_input.text().strip().strip('"'), self.slot_segment.currentIndex() + 1)

    def _on_follow_toggled(self, on: bool) -> None:
        self._sync_follow_text()
        self.follow_host_toggled.emit(on)

    def _sync_follow_text(self) -> None:
        self.follow_status.setText(FOLLOW_ON_TEXT if self.sw_follow_host.isChecked() else FOLLOW_OFF_TEXT)
        self.fit_height()

    # --- State from the main window -----------------------------------------
    def set_auto_exe_path(self, path: str | None) -> None:
        """Fill in the target window's app, unless the user chose another one."""
        if path and self.exe_input.text() in ("", self._auto_path):
            self._auto_path = path
            self.exe_input.setText(path)
            self.exe_input.setCursorPosition(0)

    def set_launch_status(self, text: str, busy: bool = False) -> None:
        self.launch_status.setText(text)
        self._busy = busy
        self._sync_enabled()
        self.fit_height()

    def set_locked(self, locked: bool) -> None:
        """Playback has fixed windows, so nothing may be launched until it stops."""
        self._locked = locked
        self._sync_enabled()

    def _sync_enabled(self) -> None:
        self.launch_btn.setEnabled(not self._locked and not self._busy)
        self.sandbox_btn.setEnabled(not self._locked)

    def set_follow_host(self, on: bool) -> None:
        """Show the state without reporting it back as a user action."""
        self.sw_follow_host.blockSignals(True)
        self.sw_follow_host.setChecked(on, animate=False)
        self.sw_follow_host.blockSignals(False)
        self._sync_follow_text()

    def set_sandbox_available(self, available: bool) -> None:
        self.show_sandbox_text(SANDBOX_READY_TEXT if available else SANDBOX_MISSING_TEXT)

    def show_sandbox_result(self, result: SandboxResult) -> None:
        if result.launched:
            text = (
                "Windows Sandbox is starting. Inside it, open your app and choose Pick Window in Macrocorder; "
                "then play here. Everything in the sandbox is lost when you close it."
            )
        elif result.enabler_path is not None:
            text = (
                f"Files written to {result.enabler_path.parent}\n"
                f"To enable the sandbox (unofficial on Home, at your own risk): right-click "
                f"{result.enabler_path.name}, choose Run as administrator, type YES, then restart the PC."
            )
        else:
            text = "Windows Sandbox was not started."
        if result.app_problem:
            text += f"\n{result.app_problem}"
        self.folder_btn.setVisible(result.enabler_path is not None)
        self.show_sandbox_text(text)

    def show_sandbox_text(self, text: str) -> None:
        self.sandbox_status.setText(text)
        self.fit_height()

    def fit_height(self) -> None:
        """Match the height to the wrapped texts (nested layouts don't pass it up on their own)."""
        for lbl in self._wrapped:
            lbl.ensurePolished()
            lbl.setMinimumHeight(0)  # heightForWidth() never goes below it, so the label could only grow
            lbl.setFixedHeight(lbl.heightForWidth(self.TEXT_WIDTH))
        for card in (self.profile_card, self.sandbox_card, self.follow_card):
            card.layout().activate()
        self.layout().invalidate()
        self.setFixedHeight(self.layout().sizeHint().height())

    # --- Look ---------------------------------------------------------------
    def apply_theme(self, theme: ThemePalette) -> None:
        self._theme = theme
        self.setStyleSheet(build_stylesheet(theme))
        for widget in (
            self.profile_card,
            self.sandbox_card,
            self.follow_card,
            self.browse_btn,
            self.launch_btn,
            self.sandbox_btn,
            self.folder_btn,
            self.slot_segment,
            self.sw_follow_host,
        ):
            widget.apply_theme(theme)
        self.update()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.fit_height()
        self._size_guard.attach()

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setBrush(QColor(self._theme.window_bg))
        p.setPen(QPen(QColor(self._theme.border), 1.25))
        rect = QRectF(self.rect()).adjusted(1.0, 1.0, -1.0, -1.0)
        p.drawRoundedRect(rect, self.WINDOW_RADIUS, self.WINDOW_RADIUS)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton and event.position().y() <= 40:
            if start_system_move(self):
                self._drag_offset = None
                event.accept()
                return
            self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._drag_offset is not None and event.buttons() & Qt.MouseButton.LeftButton:
            self.move(event.globalPosition().toPoint() - self._drag_offset)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        self._drag_offset = None
        super().mouseReleaseEvent(event)
