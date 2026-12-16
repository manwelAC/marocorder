"""Virtual Windows dialog: Windows Sandbox with a preloaded app, and Follow Host."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QPoint, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QMouseEvent, QPainter, QPen
from PySide6.QtWidgets import QFileDialog, QHBoxLayout, QLabel, QLineEdit, QVBoxLayout, QWidget

from macrocorder.core.virtual_windows import SandboxResult
from macrocorder.ui.themes import ThemePalette, build_stylesheet
from macrocorder.ui.widgets import (
    IOSCard,
    IOSPillButton,
    IOSSettingRow,
    IOSToggleSwitch,
    TrafficLightDot,
)
from macrocorder.ui.window_drag import ScreenChangeSizeGuard, start_system_move

SANDBOX_HINT = (
    "Boots an isolated Windows VM with Macrocorder in follower mode. The app chosen below is copied into the "
    "VM's %LOCALAPPDATA% and started there. The VM only sees a copy of its folder without log and lock "
    "files. Growtopia's save.dat is left out too, so that account stays untouched. Other apps may keep a login in "
    "their folder, which is then copied."
)
SANDBOX_READY_TEXT = "WindowsSandbox.exe is ready."
SANDBOX_MISSING_TEXT = (
    "Windows Sandbox is not enabled, and Windows 11 Home does not officially include it. The button writes the "
    ".wsb file plus an unofficial enabler script that you can choose to run."
)
FOLLOW_HINT = "Mirror the Macrocorder that shares this macros folder"
FOLLOW_OFF_TEXT = "Off: this Macrocorder is the host. Turn it on only in the second one, never in both."
FOLLOW_ON_TEXT = "On: plays the host's macro on the target window picked here. Record / play hotkeys are ignored."


class VirtualWindowDialog(QWidget):
    """View only: the main window carries out the requests and reports back through setters."""

    sandbox_requested = Signal(str)  # exe path of the app to preload, or empty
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
        self._user_path = False  # the user typed or browsed (or cleared) the path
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

    def _build_sandbox_card(self) -> IOSCard:
        self.sandbox_card, lay = self._card("WINDOWS SANDBOX (.WSB)")
        lay.addWidget(self._text(SANDBOX_HINT))

        exe_label = QLabel("App to Preload in Sandbox (optional .exe)")
        exe_label.setObjectName("RowTitle")
        lay.addWidget(exe_label)
        path_row = QHBoxLayout()
        path_row.setSpacing(8)
        self.exe_input = QLineEdit()
        self.exe_input.setPlaceholderText("Empty: start only Macrocorder")
        self.exe_input.setFixedHeight(34)
        self.exe_input.textEdited.connect(self._on_path_edited)
        self.browse_btn = IOSPillButton("Browse .exe…", height=34, radius=10)
        self.browse_btn.clicked.connect(self._browse)
        path_row.addWidget(self.exe_input, 1)
        path_row.addWidget(self.browse_btn)
        lay.addLayout(path_row)

        self.sandbox_status = self._text(name="SubtitleText")
        self.sandbox_status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        lay.addWidget(self.sandbox_status)
        row = QHBoxLayout()
        row.setSpacing(8)
        self.sandbox_btn = IOSPillButton("Launch Virtual Windows (.wsb)", variant="blurple", height=34, radius=10)
        self.sandbox_btn.clicked.connect(self._request_sandbox)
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
            self._user_path = True
            self.exe_input.setText(str(Path(path)))

    def _on_path_edited(self, _text: str) -> None:
        self._user_path = True

    def _request_sandbox(self) -> None:
        self.sandbox_requested.emit(self.exe_input.text().strip().strip('"').strip())

    def _on_follow_toggled(self, on: bool) -> None:
        self._sync_follow_text()
        self.follow_host_toggled.emit(on)

    def _sync_follow_text(self) -> None:
        self.follow_status.setText(FOLLOW_ON_TEXT if self.sw_follow_host.isChecked() else FOLLOW_OFF_TEXT)
        self.fit_height()

    # --- State from the main window -----------------------------------------
    def set_auto_exe_path(self, path: str | None) -> None:
        """Fill in the target window's app, unless the user chose another one (or none)."""
        if path and not self._user_path and self.exe_input.text() in ("", self._auto_path):
            self._auto_path = path
            self.exe_input.setText(path)
            self.exe_input.setCursorPosition(0)

    def set_locked(self, locked: bool) -> None:
        """Playback has fixed windows, so nothing may be launched until it stops."""
        self._locked = locked
        self._sync_enabled()

    def _sync_enabled(self) -> None:
        self.sandbox_btn.setEnabled(not self._locked and not self._busy)

    def show_sandbox_busy(self, text: str) -> None:
        """A launch is being prepared; show_sandbox_result() or show_sandbox_error() ends that."""
        self._busy = True
        self._sync_enabled()
        self.show_sandbox_text(text)

    def show_sandbox_error(self, text: str) -> None:
        self._busy = False
        self._sync_enabled()
        self.show_sandbox_text(text)

    def set_follow_host(self, on: bool) -> None:
        """Show the state without reporting it back as a user action."""
        self.sw_follow_host.blockSignals(True)
        self.sw_follow_host.setChecked(on, animate=False)
        self.sw_follow_host.blockSignals(False)
        self._sync_follow_text()

    def set_sandbox_available(self, available: bool) -> None:
        self.show_sandbox_text(SANDBOX_READY_TEXT if available else SANDBOX_MISSING_TEXT)

    def show_sandbox_result(self, result: SandboxResult, preload_name: str = "") -> None:
        self._busy = False
        self._sync_enabled()
        if result.launched:
            steps = (
                f"It first copies {preload_name}, then opens it, and Macrocorder in there targets its window; "
                "then play here."
                if preload_name
                else "Inside it, open your app and choose Pick Window in Macrocorder; then play here."
            )
            text = f"Windows Sandbox is starting. {steps} Everything in the sandbox is lost when you close it."
        elif result.enabler_path is not None:
            text = (
                f"Files written to {result.enabler_path.parent}\n"
                f"To enable the sandbox (unofficial on Home, at your own risk): right-click "
                f"{result.enabler_path.name}, choose Run as administrator, type YES, then restart the PC."
            )
        else:
            text = "Windows Sandbox was not started."
        if result.app_problem:
            text = f"{result.app_problem}\n{text}"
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
        for card in (self.sandbox_card, self.follow_card):
            card.layout().activate()
        self.layout().invalidate()
        self.setFixedHeight(self.layout().sizeHint().height())

    # --- Look ---------------------------------------------------------------
    def apply_theme(self, theme: ThemePalette) -> None:
        self._theme = theme
        self.setStyleSheet(build_stylesheet(theme))
        for widget in (
            self.sandbox_card,
            self.follow_card,
            self.browse_btn,
            self.sandbox_btn,
            self.folder_btn,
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
