"""Main frameless iOS-styled Discord-themed desktop window for Macrocorder."""

from __future__ import annotations

import os
import threading
import time
from dataclasses import replace
from pathlib import Path

from PySide6.QtCore import QObject, QPoint, QRectF, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QGuiApplication, QMouseEvent, QPainter, QPen
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QMenu,
    QProgressBar,
    QSizePolicy,
    QSlider,
    QSpinBox,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from macrocorder.core.hotkeys import GlobalHotkeyManager
from macrocorder.core.models import (
    EventType,
    LoopMode,
    MacroEvent,
    MacroRecording,
    PlaybackConfig,
    PlaybackMode,
    RecordConfig,
    targets_to_recording,
)
from macrocorder.core.player import (
    STOP_TARGET_CLOSED,
    STOP_TARGET_MINIMIZED,
    MacroPlayer,
    PlaybackProgress,
)
from macrocorder.core.recorder import MacroRecorder
from macrocorder.core.settings import AppSettings, SettingsStore
from macrocorder.core.storage import MacroStorage
from macrocorder.core.virtual_windows import (
    SYNC_DIR_NAME,
    SYNC_FINISH_GRACE_MS,
    SYNC_HEARTBEAT_MS,
    SYNC_POLL_MS,
    SandboxResult,
    SandboxSyncBridge,
    SyncCommand,
    app_data_root,
    default_preload_exe,
    is_windows_sandbox_available,
    launch_windows_sandbox_wsb,
    to_follower_recording,
)
from macrocorder.core.win32_input import (
    find_window_at_point_excluding,
    get_client_rect_screen,
    get_foreground_window,
    get_root_window_at_point,
    get_window_exe_path,
    get_window_process_id,
    get_window_title,
    is_point_in_rect,
    is_window_minimized,
    is_window_valid,
    list_app_windows,
    normalize_to_rect,
    warning_beep,
)
from macrocorder.ui import icons
from macrocorder.ui.floating_hud import FloatingHUD
from macrocorder.ui.ghost_shield import GhostShieldController
from macrocorder.ui.notice_popup import NoticePopup
from macrocorder.ui.settings_panel import SettingsPanel
from macrocorder.ui.target_overlay import TargetOverlayController
from macrocorder.ui.targets_panel import TargetsPanel
from macrocorder.ui.themes import THEME_ORDER, THEMES, ThemePalette, build_menu_stylesheet, build_stylesheet
from macrocorder.ui.timeline import LibraryPanel, TimelinePanel
from macrocorder.ui.virtual_window_dialog import VirtualWindowDialog
from macrocorder.ui.window_drag import ScreenChangeSizeGuard, start_system_move
from macrocorder.ui.window_picker import WindowPickerOverlay
from macrocorder.ui.widgets import (
    IOSCard,
    IOSPillButton,
    IOSSegmentedControl,
    IOSSettingRow,
    PulsingStatusBadge,
    TrafficLightDot,
)
from macrocorder.ui.widgets import IOSToggleSwitch


SPEED_PRESETS = [0.5, 1.0, 1.5, 2.0, 4.0]
SPEED_PRESET_LABELS = ["0.5×", "1×", "1.5×", "2×", "4×"]

PLAYBACK_MODES = [PlaybackMode.STANDARD, PlaybackMode.BACKGROUND, PlaybackMode.SNAP_BACK]
PLAYBACK_MODE_LABELS = ["Standard", "Ghost BG", "Snap-Back"]
PLAYBACK_MODE_BADGES = ["OS SendInput Cursor", "Background PostMessage", "Instant Snap-Back"]
PLAYBACK_MODE_HEADERS = ["STANDARD CURSOR MODE", "TARGET WINDOW", "SNAP-BACK CURSOR MODE"]
MODE_WELL_HEIGHT = 53  # header line + hint or button row; the same in every mode
NO_TARGET_TEXT = "No window selected"
STORE_APP_HOST_EXE = "applicationframehost.exe"  # owns the windows of many different Store apps
HOTKEYS_OFF_TEXT = "Hotkeys are off while Follow Host is on — turn it off in Virtual Win"
HOTKEYS_OFF_TOAST_SEC = 3.5  # holding a key repeats it: at most one toast per toast duration
PLAYBACK_MODE_HINTS = [
    "Real cursor replays the macro",
    "Posts clicks to the picked window · cursor stays free",
    "Clicks, then snaps your cursor back to where it was",
]
# Longer explanations shown as tooltips (the inline hint row only has room for one line)
PLAYBACK_MODE_TOOLTIPS = [
    "Standard: the real mouse cursor and keyboard replay the macro exactly as recorded.",
    "Ghost BG: posts mouse/keyboard messages straight to the picked window; your cursor and "
    "focus stay free.\n"
    "• Clicks inside the target follow it when it moves and scale when it is resized.\n"
    "• Follower windows mirror the macro at the same relative positions.\n"
    "• Windows must stay open and not minimized; a shield blocks your own mouse\n"
    "  clicks on them (but not your keyboard).\n"
    "• Modifier shortcuts (Ctrl+C, Shift+click, ...) usually don't work in the background.\n"
    "• Many games and DirectInput / raw-input apps ignore background input entirely.",
    "Snap-Back: each click moves the real cursor, clicks, then snaps the cursor back to where it "
    "was at the press.\n"
    "• Clicks activate the target window, so keystrokes that follow go to that window.\n"
    "• Drags are replayed while the button is held.",
]

AUTO_TARGET_POLL_MS = 500
AUTO_TARGET_TIMEOUT_SEC = 60.0
AUTO_TARGET_MIN_SIZE = (200, 150)  # client area in pixels; smaller ones are splash or helper windows
AUTO_TARGET_SETTLE_SEC = 5.0  # a launcher may come first: a larger window still replaces it for this long


def _truncate(text: str, limit: int = 30) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _format_clock(seconds: float) -> str:
    mins = int(seconds // 60)
    rem = seconds % 60.0
    return f"{mins:02d}:{rem:04.1f}"


class EngineSignals(QObject):
    """Thread-safe Qt signal bridge for background recorder, player, and hotkey threads."""

    event_captured = Signal(object, int, int)  # event, index, recording session
    record_state_changed = Signal(bool)
    play_state_changed = Signal(bool)
    play_progress = Signal(object)
    play_finished = Signal(bool)
    play_target_lost = Signal(str)  # STOP_TARGET_* reason when Ghost BG aborts by itself
    play_inactive_targets = Signal(object)  # HWNDs currently skipped while Ghost BG keeps playing
    sandbox_progress = Signal(str)
    sandbox_finished = Signal(object, str)  # SandboxResult or error text, name of the preloaded app
    hotkey_toggle_record = Signal()
    hotkey_toggle_play = Signal()
    hotkey_emergency_stop = Signal()


class MacrocorderWindow(QWidget):
    """iOS-inspired Discord-themed desktop window for recording & executing Windows macros."""

    WINDOW_RADIUS = 22

    def __init__(
        self,
        macros_dir: Path,
        enable_global_hotkeys: bool = True,
        settings_path: Path | None = None,
        follower_sync: bool = False,
        sync_dir: Path | None = None,
        auto_target_exe: str | None = None,
    ) -> None:
        super().__init__()
        self.setWindowTitle("Macrocorder")
        self.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.Window)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.resize(900, 750)
        self.setMinimumSize(870, 730)
        self.setMaximumSize(960, 820)
        self._size_guard = ScreenChangeSizeGuard(self)
        # An explicit position: Qt's default one is scaled for the monitor the cursor is on, so the
        # window opened 1.25x too big when that monitor had 125% scaling and the primary 100%
        area = QGuiApplication.primaryScreen().availableGeometry()
        self.move(
            area.x() + max(0, (area.width() - self.width()) // 2),
            area.y() + max(0, (area.height() - self.height()) // 2),
        )

        self._hydrating = True
        self._settings_store = SettingsStore(settings_path)
        self._settings: AppSettings = self._settings_store.load()

        theme_key = self._settings.theme if self._settings.theme in THEMES else "dark"
        self._theme: ThemePalette = THEMES[theme_key]
        self._drag_offset: QPoint | None = None
        self._always_on_top = self._settings.always_on_top
        self._current_recording = MacroRecording(name="Quick Macro")
        self._live_event_count = 0
        # Captured events reach the UI through a queue, so each carries the session it belongs to
        self._record_session = 0  # number of the latest recording
        self._live_session: int | None = None  # ... while it is running
        self._live_handled_count = 0  # events of it the UI has taken over
        self._speed = self._settings.speed
        try:
            self._loop_mode = LoopMode(self._settings.loop_mode)
        except ValueError:
            self._loop_mode = LoopMode.ONCE
        try:
            self._playback_mode = PlaybackMode(self._settings.playback_mode)
        except ValueError:
            self._playback_mode = PlaybackMode.STANDARD
        # Ghost BG target window (HWNDs are per-session, so never persisted)
        self._target_hwnd: int | None = None
        self._target_title = ""
        self._target_exe = ""  # program of the last target the user chose, see _window_exe_name()
        self._target_unconfirmed = False  # auto-picked: needs one more press before anything is clicked
        self._follower_hwnds: list[int] = []  # extra windows mirroring the target
        self._follower_titles: dict[int, str] = {}
        self._playing_targets: tuple[int, ...] = ()  # windows of the current Ghost BG playback
        self._inactive_targets: tuple[int, ...] = ()  # ... of which closed / minimized
        self._window_picker: WindowPickerOverlay | None = None
        self._picking_follower = False
        self._ghost_shield = GhostShieldController(self)

        self._storage = MacroStorage(macros_dir)

        # Virtual windows: Windows Sandbox launched from the dialog, and host -> follower sync
        self._virtual_dialog: VirtualWindowDialog | None = None
        self._sandbox_thread: threading.Thread | None = None  # prepares a launch
        self._sandbox_cancel = threading.Event()
        self._follower_sync = follower_sync  # --follower-sync: starts with Follow Host on
        self._follow_host = False  # for this session only, never saved
        self._hotkeys_off_toast_at = float("-inf")
        self._following_run = False  # the current playback was started by the host
        self._playing_config: PlaybackConfig | None = None
        self._sync_bridge = SandboxSyncBridge(sync_dir or self._storage.directory / SYNC_DIR_NAME)
        self._sync_timer = QTimer(self)
        self._sync_timer.setInterval(SYNC_POLL_MS)
        self._sync_timer.timeout.connect(self._on_sync_tick)
        self._sync_heartbeat_timer = QTimer(self)  # runs while this host plays
        self._sync_heartbeat_timer.setInterval(SYNC_HEARTBEAT_MS)
        self._sync_heartbeat_timer.timeout.connect(self._sync_bridge.heartbeat)
        self._sync_finish_timer = QTimer(self)
        self._sync_finish_timer.setSingleShot(True)
        self._sync_finish_timer.setInterval(SYNC_FINISH_GRACE_MS)
        self._sync_finish_timer.timeout.connect(lambda: self._publish_host_stop(completed=True))
        # --auto-target-exe: waits for the first window of that program
        self._auto_target_exe = (auto_target_exe or "").strip()
        self._auto_target_seen: set[int] = set()  # matching windows at the previous poll
        self._auto_target_hwnd: int | None = None  # picked, but may still be replaced
        self._auto_target_area = 0
        self._auto_target_deadline = 0.0
        self._auto_target_timer = QTimer(self)
        self._auto_target_timer.setInterval(AUTO_TARGET_POLL_MS)
        self._auto_target_timer.timeout.connect(self._poll_auto_target)
        self._signals = EngineSignals(self)

        # Floating iOS Dynamic Island HUD
        self._hud = FloatingHUD()
        self._hud.stop_requested.connect(self._on_emergency_stop)
        self._hud.expand_requested.connect(self._restore_from_hud)
        self._notice_popup: NoticePopup | None = None

        # Multi-target on-screen draggable numbered pins (1 -> 2 -> 3 ...)
        self._event_to_target_idx: list[int] = []
        self._target_overlay = TargetOverlayController(self._theme, self)
        self._target_overlay.targets_changed.connect(self._on_targets_changed)
        self._target_overlay.target_selected.connect(self._on_overlay_target_selected)
        self._target_overlay.play_toggle_requested.connect(self.toggle_play)
        self._target_overlay.show_app_requested.connect(self._restore_from_hud)

        # Core engine instances
        self._recorder = MacroRecorder(
            on_event=self._bg_on_event,
            on_state_change=lambda active: self._signals.record_state_changed.emit(active),
            exclude_point_check=self._is_point_on_app_ui,
        )
        self._recorder.set_reserved_hotkeys(self._active_hotkey_list())

        self._player = MacroPlayer(
            on_progress=lambda prog: self._signals.play_progress.emit(prog),
            on_state_change=lambda active: self._signals.play_state_changed.emit(active),
            on_finished=self._bg_on_play_finished,
            on_inactive_targets=lambda hwnds: self._signals.play_inactive_targets.emit(hwnds),
        )

        self._hotkeys: GlobalHotkeyManager | None = None
        if enable_global_hotkeys:
            self._hotkeys = GlobalHotkeyManager(
                on_toggle_record=self._signals.hotkey_toggle_record.emit,
                on_toggle_play=self._signals.hotkey_toggle_play.emit,
                on_emergency_stop=self._signals.hotkey_emergency_stop.emit,
                record_hotkey=self._settings.hotkey_record,
                play_hotkey=self._settings.hotkey_play,
                emergency_stop_hotkey=self._settings.hotkey_emergency_stop,
            )

        # Connect thread-safe signals
        self._signals.event_captured.connect(self._ui_on_event_captured)
        self._signals.record_state_changed.connect(self._ui_on_record_state)
        self._signals.play_state_changed.connect(self._ui_on_play_state)
        self._signals.play_progress.connect(self._ui_on_play_progress)
        self._signals.play_finished.connect(self._ui_on_play_finished)
        self._signals.play_target_lost.connect(self._ui_on_play_target_lost)
        self._signals.play_inactive_targets.connect(self._ui_on_play_inactive_targets)
        self._signals.sandbox_progress.connect(self._ui_on_sandbox_progress)
        self._signals.sandbox_finished.connect(self._ui_on_sandbox_finished)
        self._signals.hotkey_toggle_record.connect(self._on_hotkey_record)
        self._signals.hotkey_toggle_play.connect(self._on_hotkey_play)
        self._signals.hotkey_emergency_stop.connect(self._on_emergency_stop)

        # Elapsed timer for smooth live recording clock
        self._clock_timer = QTimer(self)
        self._clock_timer.setInterval(60)
        self._clock_timer.timeout.connect(self._update_recording_clock)

        self._build_ui()
        self._apply_loaded_settings_to_ui()
        self._hydrating = False

        self.apply_theme(self._theme)
        self._refresh_library()
        self._refresh_metrics()
        self._update_hotkey_labels()
        self._update_transport_ui()

        if self._hotkeys is not None:
            self._hotkeys.start()
        if self._auto_target_exe:
            self._auto_target_deadline = time.monotonic() + AUTO_TARGET_TIMEOUT_SEC
            self._auto_target_timer.start()

    # ------------------------------------------------------------------
    # UI Construction
    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(16, 10, 16, 10)
        outer.setSpacing(10)

        # 1. Custom iOS / macOS Title Header
        outer.addWidget(self._build_titlebar())

        # 2. Main 2-column content area
        content = QHBoxLayout()
        content.setSpacing(14)

        left_col = QVBoxLayout()
        left_col.setSpacing(10)
        left_col.addWidget(self._build_transport_card())
        left_col.addWidget(self._build_speed_loop_card())
        # Last card absorbs the spare height so both columns end on the same line
        left_col.addWidget(self._build_options_card(), 1)

        right_col = QVBoxLayout()
        right_col.setSpacing(10)

        self.right_tabs = IOSSegmentedControl(["Timeline", "Targets", "Library", "Settings"], selected_index=0, height=34)
        self.right_tabs.currentIndexChanged.connect(self._on_right_tab_changed)
        right_col.addWidget(self.right_tabs)

        self.right_stack = QStackedWidget()
        self.timeline_panel = TimelinePanel()
        self.timeline_panel.save_requested.connect(self._save_current_macro)
        self.timeline_panel.clear_requested.connect(self._clear_current_macro)
        self.timeline_panel.trim_moves_requested.connect(self._trim_mouse_moves)
        self.timeline_panel.delete_event_requested.connect(self._delete_single_event)

        self.targets_panel = TargetsPanel()
        self.targets_panel.add_target_requested.connect(self._target_overlay.add_default_target)
        self.targets_panel.remove_last_requested.connect(self._target_overlay.remove_last_target)
        self.targets_panel.clear_targets_requested.connect(self._clear_all_targets)
        self.targets_panel.remove_index_requested.connect(self._target_overlay.remove_target)
        self.targets_panel.reorder_requested.connect(self._reorder_target)
        self.targets_panel.select_requested.connect(self._target_overlay.select_target)
        self.targets_panel.show_pins_toggled.connect(self._target_overlay.set_pins_visible)
        self.targets_panel.show_lines_toggled.connect(self._target_overlay.set_show_lines)
        self.targets_panel.floating_bar_requested.connect(self._target_overlay.show_floating_bar)
        self.targets_panel.defaults_changed.connect(self._target_overlay.set_defaults)
        self.targets_panel.apply_delay_all_requested.connect(self._target_overlay.apply_delay_to_all)
        self.targets_panel.save_layout_requested.connect(self._save_targets_layout)

        self.library_panel = LibraryPanel()
        self.library_panel.load_requested.connect(self._load_macro_file)
        self.library_panel.delete_requested.connect(self._delete_macro_file)

        self.settings_panel = SettingsPanel(self._settings_store.path)
        self.settings_panel.hotkey_changed.connect(self._on_hotkey_rebound)
        self.settings_panel.capture_state_changed.connect(self._on_hotkey_capture_state)
        self.settings_panel.reset_hotkeys_requested.connect(self._reset_hotkeys_to_default)
        self.settings_panel.reset_all_requested.connect(self._reset_all_settings)
        self.sw_mouse_move = self.settings_panel.sw_mouse_move
        self.sw_clicks_scroll = self.settings_panel.sw_clicks_scroll
        self.sw_keyboard = self.settings_panel.sw_keyboard
        self.sw_dynamic_island = self.settings_panel.sw_dynamic_island
        for sw in (self.sw_mouse_move, self.sw_clicks_scroll, self.sw_keyboard, self.sw_dynamic_island):
            sw.toggled.connect(self._on_option_toggled)

        self.right_stack.addWidget(self.timeline_panel)
        self.right_stack.addWidget(self.targets_panel)
        self.right_stack.addWidget(self.library_panel)
        self.right_stack.addWidget(self.settings_panel)
        right_col.addWidget(self.right_stack, 1)

        content.addLayout(left_col, 53)
        content.addLayout(right_col, 47)
        outer.addLayout(content, 1)

        # 3. Bottom Hotkey Hint Strip
        outer.addWidget(self._build_footer())

    def _build_titlebar(self) -> QWidget:
        bar = QWidget()
        bar.setFixedHeight(34)
        layout = QHBoxLayout(bar)
        layout.setContentsMargins(4, 0, 4, 0)
        layout.setSpacing(10)

        # Traffic lights (iOS/macOS aesthetic)
        dots = QHBoxLayout()
        dots.setSpacing(7)
        self.close_dot = TrafficLightDot("#ED6A5E", "×", "Close Macrocorder")
        self.close_dot.clicked.connect(self.close)
        self.min_dot = TrafficLightDot("#F4BF4F", "–", "Minimize")
        self.min_dot.clicked.connect(self.showMinimized)
        self.pin_dot = TrafficLightDot("#61C554", "⇕", "Toggle Always on Top")
        self.pin_dot.clicked.connect(self._toggle_always_on_top)
        dots.addWidget(self.close_dot)
        dots.addWidget(self.min_dot)
        dots.addWidget(self.pin_dot)
        layout.addLayout(dots)

        layout.addSpacing(4)

        logo = QLabel()
        logo.setPixmap(icons.app_logo_pixmap(24))
        layout.addWidget(logo)

        title_col = QHBoxLayout()
        title_col.setSpacing(6)
        title = QLabel("Macrocorder")
        title.setObjectName("TitleText")
        self.pin_badge = QLabel("PINNED")
        self.pin_badge.setVisible(False)
        self.pin_badge.setStyleSheet(
            "background: rgba(88,101,242,0.22); color: #99A3FF; border-radius: 6px; padding: 2px 6px; font-size: 9px; font-weight: 700;"
        )
        title_col.addWidget(title)
        title_col.addWidget(self.pin_badge)
        layout.addLayout(title_col)

        layout.addStretch(1)

        # Live Discord Theme Switcher (iOS segmented pill)
        self.theme_segment = IOSSegmentedControl(
            [THEMES[k].label for k in THEME_ORDER],
            selected_index=0,
            height=28,
        )
        self.theme_segment.setFixedWidth(220)
        self.theme_segment.currentIndexChanged.connect(self._on_theme_changed)
        layout.addWidget(self.theme_segment)

        return bar

    def _build_transport_card(self) -> IOSCard:
        card = IOSCard()
        self.transport_card = card
        layout = QVBoxLayout(card)
        layout.setContentsMargins(18, 10, 18, 10)
        layout.setSpacing(10)

        # Top row: Status pill + Timer clock
        top = QHBoxLayout()
        self.status_badge = PulsingStatusBadge()
        self.timer_label = QLabel("00:00.0")
        self.timer_label.setObjectName("TimerLabel")
        self.timer_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        top.addWidget(self.status_badge, 0, Qt.AlignmentFlag.AlignVCenter)
        top.addStretch(1)
        top.addWidget(self.timer_label)
        layout.addLayout(top)

        # Quick stat chips
        stats_row = QHBoxLayout()
        stats_row.setSpacing(8)
        self.stat_clicks = self._make_stat_chip("0", "Clicks")
        self.stat_keys = self._make_stat_chip("0", "Key Taps")
        self.stat_moves = self._make_stat_chip("0", "Moves")
        stats_row.addWidget(self.stat_clicks[0], 1)
        stats_row.addWidget(self.stat_keys[0], 1)
        stats_row.addWidget(self.stat_moves[0], 1)
        layout.addLayout(stats_row)

        # Hero Action Buttons: Record/Stop + Play/Stop
        btn_row = QHBoxLayout()
        btn_row.setSpacing(10)

        self.record_btn = IOSPillButton(" Record · F6", variant="red", height=44, radius=14)
        self.record_btn.clicked.connect(self.toggle_record)

        self.play_btn = IOSPillButton(" Play · F7", variant="blurple", height=44, radius=14)
        self.play_btn.clicked.connect(self.toggle_play)

        btn_row.addWidget(self.record_btn, 1)
        btn_row.addWidget(self.play_btn, 1)
        layout.addLayout(btn_row)

        # Sleek playback progress bar
        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 1000)
        self.progress_bar.setValue(0)
        self.progress_bar.setTextVisible(False)
        self.progress_bar.setFixedHeight(5)
        layout.addWidget(self.progress_bar)

        return card

    def _make_stat_chip(self, value: str, label: str) -> tuple[QFrame, QLabel]:
        box = QFrame()
        box.setObjectName("StatChip")
        lay = QHBoxLayout(box)
        lay.setContentsMargins(10, 6, 10, 6)
        lay.setSpacing(6)
        val_lbl = QLabel(value)
        val_lbl.setObjectName("MetricValue")
        cap_lbl = QLabel(label)
        cap_lbl.setObjectName("MutedText")
        lay.addWidget(val_lbl)
        lay.addStretch(1)
        lay.addWidget(cap_lbl)
        return box, val_lbl

    def _build_speed_loop_card(self) -> IOSCard:
        card = IOSCard()
        self.speed_loop_card = card
        layout = QVBoxLayout(card)
        layout.setContentsMargins(18, 10, 18, 10)
        layout.setSpacing(10)

        # Speed section
        spd_hdr = QHBoxLayout()
        spd_title = QLabel("PLAYBACK SPEED")
        spd_title.setObjectName("SectionHeader")
        self.speed_value_lbl = QLabel("1.0×")
        self.speed_value_lbl.setStyleSheet(
            "color: #5865F2; font-size: 13px; font-weight: 700;"
        )
        self.speed_value_lbl.setFixedWidth(40)
        self.speed_value_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

        # Fine slider (2..100 => 0.2x..10.0x) shares the header line to save height
        min_lbl = QLabel("0.2×")
        min_lbl.setObjectName("MutedText")
        self.speed_slider = QSlider(Qt.Orientation.Horizontal)
        self.speed_slider.setRange(2, 100)
        self.speed_slider.setValue(10)
        self.speed_slider.valueChanged.connect(self._on_speed_slider_changed)
        max_lbl = QLabel("10×")
        max_lbl.setObjectName("MutedText")
        spd_hdr.setSpacing(8)
        spd_hdr.addWidget(spd_title)
        spd_hdr.addSpacing(8)
        spd_hdr.addWidget(min_lbl)
        spd_hdr.addWidget(self.speed_slider, 1)
        spd_hdr.addWidget(max_lbl)
        spd_hdr.addWidget(self.speed_value_lbl)
        layout.addLayout(spd_hdr)

        self.speed_segment = IOSSegmentedControl(SPEED_PRESET_LABELS, selected_index=1, height=34)
        self.speed_segment.currentIndexChanged.connect(self._on_speed_preset_changed)
        layout.addWidget(self.speed_segment)

        # Divider
        self.sl_divider = QFrame()
        self.sl_divider.setFixedHeight(1)
        layout.addWidget(self.sl_divider)

        # Loop section
        loop_hdr = QHBoxLayout()
        loop_title = QLabel("LOOPING")
        loop_title.setObjectName("SectionHeader")
        self.loop_summary_lbl = QLabel("Single run")
        self.loop_summary_lbl.setObjectName("MutedText")
        loop_hdr.addWidget(loop_title)
        loop_hdr.addStretch(1)
        loop_hdr.addWidget(self.loop_summary_lbl)

        # Repeat count + inter-loop delay controls: replace the summary text on the header line,
        # whose height is reserved so changing the loop mode never resizes the card
        loop_hdr.addStrut(26)
        self.loop_extra_widget = QWidget()
        self.loop_extra_widget.setFixedHeight(26)
        extra_lay = QHBoxLayout(self.loop_extra_widget)
        extra_lay.setContentsMargins(0, 0, 0, 0)
        extra_lay.setSpacing(10)

        self.count_wrap = QWidget()
        cw_lay = QHBoxLayout(self.count_wrap)
        cw_lay.setContentsMargins(0, 0, 0, 0)
        cw_lay.setSpacing(6)
        cnt_lbl = QLabel("Loops")
        cnt_lbl.setObjectName("SubtitleText")
        self.loop_count_spin = QSpinBox()
        self.loop_count_spin.setRange(2, 9999)
        self.loop_count_spin.setValue(5)
        self.loop_count_spin.setFixedSize(76, 26)
        self.loop_count_spin.valueChanged.connect(self._update_loop_summary)
        cw_lay.addWidget(cnt_lbl)
        cw_lay.addWidget(self.loop_count_spin)

        delay_lbl = QLabel("Gap")
        delay_lbl.setObjectName("SubtitleText")
        self.loop_delay_spin = QSpinBox()
        self.loop_delay_spin.setRange(0, 30000)
        self.loop_delay_spin.setSingleStep(50)
        self.loop_delay_spin.setValue(250)
        self.loop_delay_spin.setSuffix(" ms")
        self.loop_delay_spin.setFixedSize(92, 26)
        self.loop_delay_spin.valueChanged.connect(self._update_loop_summary)

        extra_lay.addWidget(self.count_wrap)
        extra_lay.addWidget(delay_lbl)
        extra_lay.addWidget(self.loop_delay_spin)
        self.loop_extra_widget.setVisible(False)
        loop_hdr.addWidget(self.loop_extra_widget)
        layout.addLayout(loop_hdr)

        self.loop_segment = IOSSegmentedControl(["Once", "Repeat", "∞ Infinite"], selected_index=0, height=34)
        self.loop_segment.currentIndexChanged.connect(self._on_loop_mode_changed)
        layout.addWidget(self.loop_segment)

        return card

    def _build_options_card(self) -> IOSCard:
        card = IOSCard()
        self.options_card = card
        layout = QVBoxLayout(card)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(12)

        # --- Multitasking playback mode ---
        mode_hdr = QHBoxLayout()
        mode_title = QLabel("PLAYBACK MODE")
        mode_title.setObjectName("SectionHeader")
        self.mode_badge_lbl = QLabel(PLAYBACK_MODE_BADGES[0])
        self.mode_badge_lbl.setFixedHeight(20)
        mode_hdr.addWidget(mode_title)
        mode_hdr.addStretch(1)
        mode_hdr.addWidget(self.mode_badge_lbl)
        layout.addLayout(mode_hdr)

        self.mode_segment = IOSSegmentedControl(PLAYBACK_MODE_LABELS, selected_index=0, height=34)
        self.mode_segment.currentIndexChanged.connect(self._on_playback_mode_changed)
        layout.addWidget(self.mode_segment)

        # Inset well: mode hint (Standard / Snap-Back) or Ghost BG target window picker.
        # The well has a fixed height, so switching modes never resizes the card.
        self.mode_well = QFrame()
        self.mode_well.setObjectName("SettingsGroup")
        self.mode_well.setFixedHeight(MODE_WELL_HEIGHT)
        well_lay = QVBoxLayout(self.mode_well)
        well_lay.setContentsMargins(12, 4, 12, 4)
        well_lay.setSpacing(4)
        well_col = QVBoxLayout()
        well_col.setContentsMargins(0, 0, 0, 0)
        well_col.setSpacing(2)
        self.target_hdr_lbl = QLabel(PLAYBACK_MODE_HEADERS[0])
        self.target_hdr_lbl.setObjectName("SectionHeader")
        self.target_window_lbl = QLabel(NO_TARGET_TEXT)
        self.mode_hint_lbl = QLabel(PLAYBACK_MODE_HINTS[0])
        for lbl in (self.target_window_lbl, self.mode_hint_lbl):
            lbl.setObjectName("SubtitleText")
            lbl.setFixedHeight(17)
            lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        target_row = QHBoxLayout()
        target_row.setSpacing(10)
        target_row.addWidget(self.target_hdr_lbl)
        target_row.addWidget(self.target_window_lbl, 1)
        well_col.addLayout(target_row)
        well_col.addWidget(self.mode_hint_lbl)
        self.target_window_lbl.setVisible(False)
        self.pick_window_btn = IOSPillButton("Pick Window", variant="neutral", height=24, radius=8)
        self.pick_window_btn.clicked.connect(self._start_window_pick)
        self.add_follower_btn = IOSPillButton("+ Follower", variant="neutral", height=24, radius=8)
        self.add_follower_btn.setToolTip(
            "Add another window that mirrors the macro\nRight-click to remove followers"
        )
        self.add_follower_btn.clicked.connect(self._start_follower_pick)
        self.add_follower_btn.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.add_follower_btn.customContextMenuRequested.connect(
            lambda pos: self._build_follower_menu().popup(self.add_follower_btn.mapToGlobal(pos))
        )
        self.virtual_win_btn = IOSPillButton("Virtual Win", variant="neutral", height=24, radius=8)
        self.virtual_win_btn.setToolTip("Run an app in Windows Sandbox, or follow another Macrocorder")
        self.virtual_win_btn.clicked.connect(self._open_virtual_windows)
        self._target_btns = (self.pick_window_btn, self.add_follower_btn, self.virtual_win_btn)
        well_lay.addStretch(1)
        well_lay.addLayout(well_col)
        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        for btn in self._target_btns:
            btn.setVisible(False)
            btn_row.addWidget(btn, 1)
        well_lay.addLayout(btn_row)
        well_lay.addStretch(1)
        layout.addWidget(self.mode_well)

        self.opt_divider = QFrame()
        self.opt_divider.setFixedHeight(1)
        layout.addWidget(self.opt_divider)

        # --- Humanizer jitter: toggle + delay (late only) + click offset (symmetric) ---
        self.sw_jitter = IOSToggleSwitch(checked=False, accent="blurple")
        self.sw_jitter.toggled.connect(self._on_jitter_toggled)
        jitter_row = IOSSettingRow("Humanizer Jitter", "Vary delay and click offset per loop", self.sw_jitter)
        jitter_row.layout().setContentsMargins(0, 0, 0, 0)
        jitter_row.setMinimumHeight(36)
        layout.addWidget(jitter_row)

        self.jitter_ms_spin = QSpinBox()
        self.jitter_ms_spin.setRange(0, 1000)
        self.jitter_ms_spin.setValue(25)
        self.jitter_ms_spin.setPrefix("+")
        self.jitter_ms_spin.setSuffix(" ms")
        self.jitter_ms_spin.setFixedSize(86, 26)
        self.jitter_ms_spin.setToolTip(
            "Random extra delay (+0..N ms, never earlier) before each click / key press and "
            "between loops. Releases keep the recorded hold time; delays don't accumulate."
        )
        self.jitter_ms_spin.valueChanged.connect(self._on_jitter_value_changed)
        self.jitter_px_spin = QSpinBox()
        self.jitter_px_spin.setRange(0, 50)
        self.jitter_px_spin.setValue(3)
        self.jitter_px_spin.setPrefix("±")
        self.jitter_px_spin.setSuffix(" px")
        self.jitter_px_spin.setFixedSize(76, 26)
        self.jitter_px_spin.setToolTip("Random click offset per click (down + up share the same offset)")
        self.jitter_px_spin.valueChanged.connect(self._on_jitter_value_changed)

        self.jitter_ms_box = self._make_jitter_box("Timing Delay", self.jitter_ms_spin)
        self.jitter_px_box = self._make_jitter_box("Click Radius", self.jitter_px_spin)
        jitter_boxes = QHBoxLayout()
        jitter_boxes.setSpacing(10)
        jitter_boxes.addWidget(self.jitter_ms_box, 1)
        jitter_boxes.addWidget(self.jitter_px_box, 1)
        layout.addLayout(jitter_boxes)
        layout.addStretch(1)

        return card

    def _make_jitter_box(self, label: str, spin: QSpinBox) -> QFrame:
        box = QFrame()
        box.setObjectName("SettingsGroup")
        # Ignored width + equal stretch keeps the two boxes at exactly 50/50
        box.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        lay = QHBoxLayout(box)
        lay.setContentsMargins(12, 8, 12, 8)
        lay.setSpacing(6)
        lbl = QLabel(label)
        lbl.setObjectName("SubtitleText")
        lay.addWidget(lbl)
        lay.addStretch(1)
        lay.addWidget(spin)
        return box

    def _build_footer(self) -> QWidget:
        footer = QWidget()
        footer.setFixedHeight(22)
        layout = QHBoxLayout(footer)
        layout.setContentsMargins(6, 0, 6, 0)
        layout.setSpacing(12)

        self.hotkey_hint = QLabel("F6 Record / Stop   ·   F7 Play / Stop   ·   ESC Emergency Kill Switch")
        self.hotkey_hint.setObjectName("MutedText")

        self.toast_label = QLabel("")
        self.toast_label.setObjectName("MutedText")
        self.toast_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

        layout.addWidget(self.hotkey_hint)
        layout.addStretch(1)
        layout.addWidget(self.toast_label)
        return footer

    # ------------------------------------------------------------------
    # Theming
    # ------------------------------------------------------------------
    def apply_theme(self, theme: ThemePalette) -> None:
        self._theme = theme
        self.setStyleSheet(build_stylesheet(theme))

        for card in (self.transport_card, self.speed_loop_card, self.options_card):
            card.apply_theme(theme)

        self.timeline_panel.apply_theme(theme)
        self.targets_panel.apply_theme(theme)
        self.library_panel.apply_theme(theme)
        self.settings_panel.apply_theme(theme)
        self._hud.apply_theme(theme)
        if self._notice_popup is not None:
            self._notice_popup.apply_theme(theme)
        self._target_overlay.apply_theme(theme)

        for seg in (self.theme_segment, self.speed_segment, self.loop_segment, self.right_tabs, self.mode_segment):
            seg.apply_theme(theme)

        self.sw_jitter.apply_theme(theme)
        self.mode_badge_lbl.setStyleSheet(
            f"background-color: rgba(88, 101, 242, 0.16); color: {'#99A3FF' if theme.is_dark else theme.blurple}; "
            f"border-radius: 10px; padding: 2px 9px; font-size: 11px; font-weight: 600;"
        )
        for well, radius in ((self.mode_well, 12), (self.jitter_ms_box, 11), (self.jitter_px_box, 11)):
            well.setStyleSheet(
                f"QFrame#SettingsGroup {{ background-color: {theme.well_bg}; "
                f"border: 1px solid {theme.border_subtle}; border-radius: {radius}px; }}"
                f"QSpinBox {{ background-color: {theme.card_bg}; border-radius: 8px; padding: 2px 6px; }}"
                f"QSpinBox:disabled {{ color: {theme.text_muted}; }}"
            )
        for btn in self._target_btns:
            btn.apply_theme(theme)
            # The buttons sit on a well, so lift them off the identical neutral background
            btn.setStyleSheet(
                btn.styleSheet()
                + f"QPushButton {{ background-color: {theme.card_bg}; border: 1px solid {theme.border}; "
                f"font-size: 12px; padding: 0px 10px; }}"
            )
        self.opt_divider.setStyleSheet(f"background-color: {theme.border_subtle};")
        if self._window_picker is not None:
            self._window_picker.apply_theme(theme)
        if self._virtual_dialog is not None:
            self._virtual_dialog.apply_theme(theme)

        self.record_btn.apply_theme(theme)
        self.play_btn.apply_theme(theme)
        self.speed_value_lbl.setStyleSheet(
            f"color: {theme.blurple}; font-size: 13px; font-weight: 700;"
        )
        self.sl_divider.setStyleSheet(f"background-color: {theme.border_subtle};")

        chip_style = f"QFrame#StatChip {{ background-color: {theme.well_bg}; border-radius: 10px; border: 1px solid {theme.border_subtle}; }}"
        for chip, _ in (self.stat_clicks, self.stat_keys, self.stat_moves):
            chip.setStyleSheet(chip_style)

        self._update_transport_ui()
        self.update()

    def _on_theme_changed(self, index: int) -> None:
        if 0 <= index < len(THEME_ORDER):
            theme_key = THEME_ORDER[index]
            self.apply_theme(THEMES[theme_key])
            self._settings.theme = theme_key
            self._persist_settings()

    # ------------------------------------------------------------------
    # Persistent Settings & Custom Hotkeys
    # ------------------------------------------------------------------
    def _active_hotkey_list(self) -> list[str]:
        return [
            self._settings.hotkey_record,
            self._settings.hotkey_play,
            self._settings.hotkey_emergency_stop,
        ]

    def _apply_loaded_settings_to_ui(self) -> None:
        s = self._settings
        theme_idx = THEME_ORDER.index(s.theme) if s.theme in THEME_ORDER else 0
        self.theme_segment.setCurrentIndex(theme_idx, animate=False, emit_signal=False)

        self._always_on_top = s.always_on_top
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, self._always_on_top)
        self.pin_badge.setVisible(self._always_on_top)

        self._speed = s.speed
        self.speed_slider.blockSignals(True)
        self.speed_slider.setValue(int(round(self._speed * 10)))
        self.speed_slider.blockSignals(False)
        self.speed_value_lbl.setText(f"{self._speed:.1f}×")
        if self._speed in SPEED_PRESETS:
            self.speed_segment.setCurrentIndex(SPEED_PRESETS.index(self._speed), animate=False, emit_signal=False)

        modes = [LoopMode.ONCE, LoopMode.COUNT, LoopMode.INFINITE]
        loop_idx = modes.index(self._loop_mode) if self._loop_mode in modes else 0
        self.loop_segment.setCurrentIndex(loop_idx, animate=False, emit_signal=False)
        self.loop_count_spin.blockSignals(True)
        self.loop_count_spin.setValue(s.loop_count)
        self.loop_count_spin.blockSignals(False)
        self.loop_delay_spin.blockSignals(True)
        self.loop_delay_spin.setValue(s.loop_delay_ms)
        self.loop_delay_spin.blockSignals(False)
        self.loop_summary_lbl.setVisible(self._loop_mode == LoopMode.ONCE)
        self.loop_extra_widget.setVisible(self._loop_mode != LoopMode.ONCE)
        self.count_wrap.setVisible(self._loop_mode == LoopMode.COUNT)
        self._update_loop_summary()

        self.sw_mouse_move.setChecked(s.record_mouse_move, animate=False)
        self.sw_clicks_scroll.setChecked(s.record_clicks_scroll, animate=False)
        self.sw_keyboard.setChecked(s.record_keyboard, animate=False)
        self.sw_dynamic_island.setChecked(s.dynamic_island_hud, animate=False)

        try:
            self._playback_mode = PlaybackMode(s.playback_mode)
        except ValueError:
            self._playback_mode = PlaybackMode.STANDARD
        self.mode_segment.setCurrentIndex(PLAYBACK_MODES.index(self._playback_mode), animate=False, emit_signal=False)
        self._sync_playback_mode_ui()
        self.jitter_ms_spin.blockSignals(True)
        self.jitter_ms_spin.setValue(s.jitter_time_ms)
        self.jitter_ms_spin.blockSignals(False)
        self.jitter_px_spin.blockSignals(True)
        self.jitter_px_spin.setValue(s.jitter_pos_px)
        self.jitter_px_spin.blockSignals(False)
        self.sw_jitter.setChecked(s.jitter_enabled, animate=False)
        self._sync_jitter_ui()

        self.settings_panel.sync_from_settings(s)
        self._set_follow_host(self._follower_sync)  # not s.follow_host: it would silently turn hotkeys off

    def _persist_settings(self) -> None:
        if self._hydrating:
            return
        self._settings.record_mouse_move = self.sw_mouse_move.isChecked()
        self._settings.record_clicks_scroll = self.sw_clicks_scroll.isChecked()
        self._settings.record_keyboard = self.sw_keyboard.isChecked()
        self._settings.dynamic_island_hud = self.sw_dynamic_island.isChecked()
        self._settings.always_on_top = self._always_on_top
        self._settings.speed = self._speed
        self._settings.loop_mode = self._loop_mode.value
        self._settings.loop_count = self.loop_count_spin.value()
        self._settings.loop_delay_ms = self.loop_delay_spin.value()
        self._settings.playback_mode = self._playback_mode.value
        self._settings.jitter_enabled = self.sw_jitter.isChecked()
        self._settings.jitter_time_ms = self.jitter_ms_spin.value()
        self._settings.jitter_pos_px = self.jitter_px_spin.value()
        try:
            self._settings_store.save(self._settings)
        except Exception as exc:
            self._show_toast(f"Settings save failed: {exc}")

    def _sync_hotkeys_to_engine(self) -> None:
        if self._hotkeys is not None:
            self._hotkeys.update_bindings(
                record=self._settings.hotkey_record,
                play=self._settings.hotkey_play,
                emergency_stop=self._settings.hotkey_emergency_stop,
            )
        self._recorder.set_reserved_hotkeys(self._active_hotkey_list())
        self._update_hotkey_labels()
        self._update_transport_ui()

    def _update_hotkey_labels(self) -> None:
        rec = self._settings.hotkey_record
        play = self._settings.hotkey_play
        stop = self._settings.hotkey_emergency_stop
        self.hotkey_hint.setText(
            f"{rec} Record / Stop   ·   {play} Play / Stop   ·   {stop} Emergency Kill Switch"
        )
        self.timeline_panel.set_record_hotkey(rec)

    def _on_hotkey_capture_state(self, active: bool) -> None:
        if self._hotkeys is not None:
            self._hotkeys.set_suspended(active)

    def _on_hotkey_rebound(self, action_key: str, new_binding: str) -> None:
        if action_key == "record":
            self._settings.hotkey_record = new_binding
        elif action_key == "play":
            self._settings.hotkey_play = new_binding
        elif action_key == "emergency_stop":
            self._settings.hotkey_emergency_stop = new_binding
        else:
            return
        self._sync_hotkeys_to_engine()
        self._persist_settings()
        self._show_toast(f"Saved hotkey: {new_binding}")

    def _reset_hotkeys_to_default(self) -> None:
        self._settings.reset_hotkeys()
        self.settings_panel.sync_from_settings(self._settings)
        self.settings_panel.show_info("Restored default hotkeys (F6 / F7 / Esc) and saved.")
        self._sync_hotkeys_to_engine()
        self._persist_settings()
        self._show_toast("Hotkeys reset to default")

    def _reset_all_settings(self) -> None:
        self._hydrating = True
        self._settings = AppSettings()
        self._loop_mode = LoopMode.ONCE
        self._playback_mode = PlaybackMode.STANDARD
        self._apply_loaded_settings_to_ui()
        self._hydrating = False

        self.apply_theme(THEMES[self._settings.theme])
        self._sync_hotkeys_to_engine()
        self._persist_settings()
        self.settings_panel.show_info("All settings restored to factory defaults.")
        self._show_toast("All settings reset")

    def _on_option_toggled(self, _checked: bool) -> None:
        self._persist_settings()

    # ------------------------------------------------------------------
    # Multitasking Playback Mode, Target Window Picker & Humanizer Jitter
    # ------------------------------------------------------------------
    def _on_playback_mode_changed(self, idx: int) -> None:
        if 0 <= idx < len(PLAYBACK_MODES):
            self._playback_mode = PLAYBACK_MODES[idx]
            self._sync_playback_mode_ui()
            self._persist_settings()
            if self._playback_mode == PlaybackMode.BACKGROUND and not is_window_valid(self._target_hwnd):
                self._show_toast("Ghost BG: pick a target window")

    def _sync_playback_mode_ui(self) -> None:
        idx = PLAYBACK_MODES.index(self._playback_mode)
        is_ghost = self._playback_mode == PlaybackMode.BACKGROUND
        self.mode_hint_lbl.setText(PLAYBACK_MODE_HINTS[idx])
        self.mode_hint_lbl.setToolTip(PLAYBACK_MODE_TOOLTIPS[idx])
        # Hide before showing so both lines are never laid out together
        hidden, shown = (
            (self.mode_hint_lbl, self.target_window_lbl) if is_ghost else (self.target_window_lbl, self.mode_hint_lbl)
        )
        hidden.setVisible(False)
        shown.setVisible(True)
        for btn in self._target_btns:
            btn.setVisible(is_ghost)
        self.mode_badge_lbl.setText(PLAYBACK_MODE_BADGES[idx])
        self.target_hdr_lbl.setText(PLAYBACK_MODE_HEADERS[idx])
        self.mode_well.setToolTip(PLAYBACK_MODE_TOOLTIPS[idx])
        self.mode_segment.setToolTip(PLAYBACK_MODE_TOOLTIPS[idx])
        self._update_target_window_label()

    def _update_target_window_label(self) -> None:
        self._follower_hwnds = [h for h in self._follower_hwnds if is_window_valid(h)]
        if self._target_hwnd and is_window_valid(self._target_hwnd):
            title = self._target_title or f"HWND 0x{self._target_hwnd:X}"
            tooltip = f"{title}\nHWND 0x{self._target_hwnd:X}"
            count = len(self._follower_hwnds)
            if count:
                # Shorter title, so the follower count always stays readable
                text = f"{_truncate(title, 12)} (+{count} follower{'s' if count > 1 else ''})"
                for hwnd in self._follower_hwnds:
                    tooltip += f"\n+ {self._follower_title(hwnd)}\nHWND 0x{hwnd:X}"
            else:
                text = _truncate(title)
            self.target_window_lbl.setText(text)
            self.target_window_lbl.setToolTip(tooltip)
        else:
            self.target_window_lbl.setText(NO_TARGET_TEXT)
            self.target_window_lbl.setToolTip("")

    def _follower_title(self, hwnd: int) -> str:
        return self._follower_titles.get(hwnd) or f"HWND 0x{hwnd:X}"

    def _build_follower_menu(self) -> QMenu:
        menu = QMenu(self.add_follower_btn)
        menu.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        menu.setStyleSheet(build_menu_stylesheet(self._theme))
        for hwnd in self._follower_hwnds:
            action = menu.addAction(f"Remove {_truncate(self._follower_title(hwnd)).replace('&', '&&')}")
            action.triggered.connect(lambda _checked=False, h=hwnd: self._remove_follower(h))
        if self._follower_hwnds:
            menu.addSeparator()
        clear = menu.addAction("Clear followers")
        clear.setEnabled(bool(self._follower_hwnds))
        clear.triggered.connect(self._clear_followers)
        return menu

    def _targets_locked(self) -> bool:
        """True (with a toast) during playback: its windows are fixed until it stops.

        The buttons are disabled then, but a menu or picker may already have been open.
        """
        if self._player.is_playing:
            self._show_toast("Stop playback to change target windows")
            return True
        return False

    def _remove_follower(self, hwnd: int) -> None:
        if self._targets_locked():
            return
        if hwnd in self._follower_hwnds:
            self._follower_hwnds.remove(hwnd)
            self._update_target_window_label()
            self._show_toast(f"Removed follower: {_truncate(self._follower_title(hwnd), 36)}")

    def _clear_followers(self) -> None:
        if self._targets_locked():
            return
        self._follower_hwnds = []
        self._update_target_window_label()
        self._show_toast("Cleared followers")

    def _own_window_handles(self) -> set[int]:
        handles = {int(self.winId())}
        if self._hud.testAttribute(Qt.WidgetAttribute.WA_WState_Created):
            handles.add(int(self._hud.winId()))
        return handles

    def _is_own_window(self, hwnd: int) -> bool:
        """True for any window owned by this Macrocorder process (main window, HUD, overlays...)."""
        if hwnd in self._own_window_handles():
            return True
        return get_window_process_id(hwnd) == os.getpid()

    def _start_window_pick(self) -> None:
        self._open_window_picker(follower=False)

    def _start_follower_pick(self) -> None:
        if not is_window_valid(self._target_hwnd):
            self._show_toast("Pick the main window first")
            return
        self._open_window_picker(follower=True)

    def _open_window_picker(self, follower: bool) -> None:
        if self._targets_locked():
            return
        if self._window_picker is not None and self._window_picker.isVisible():
            self._window_picker.cancel()
            return
        if self._window_picker is None:
            self._window_picker = WindowPickerOverlay(
                self._theme, is_own_window=self._is_own_window
            )
            self._window_picker.picked.connect(self._on_window_picked)
            self._window_picker.cancelled.connect(lambda: self._show_toast("Window pick cancelled"))
        self._picking_follower = follower
        self._window_picker.start()

    def _on_window_picked(self, hwnd: int, title: str) -> None:
        if self._targets_locked():
            return
        title = title or get_window_title(hwnd)
        self._auto_target_timer.stop()  # the user's own choice wins
        if self._picking_follower:
            self._add_follower(hwnd, title)
            return
        self._set_target(hwnd, title)

    @staticmethod
    def _window_exe_name(hwnd: int) -> str:
        """Lower-case .exe name that tells programs apart, or "" when it is unknown."""
        name = os.path.basename(get_window_exe_path(hwnd) or "").lower()
        return "" if name == STORE_APP_HOST_EXE else name

    def _remember_target_exe(self) -> None:
        self._target_unconfirmed = False
        self._target_exe = self._window_exe_name(self._target_hwnd)
        self._current_recording.target_exe = self._target_exe

    def _set_target(self, hwnd: int, title: str, confirmed: bool = True) -> None:
        if hwnd != self._target_hwnd:
            self._follower_hwnds = []
        self._target_hwnd = hwnd
        self._target_title = title
        if confirmed:
            self._remember_target_exe()
        else:
            self._target_unconfirmed = True
        self._update_target_window_label()
        self._target_overlay.align_to_window(hwnd)
        if self._virtual_dialog is not None:
            self._virtual_dialog.set_auto_exe_path(get_window_exe_path(hwnd))
        self._recompile_pins()
        self._show_toast(f"Ghost target: {_truncate(self._target_title or 'untitled window', 36)}")

    def _recompile_pins(self) -> None:
        """Pins placed before the target was chosen were relative to the old window (or to none)."""
        rec = self._current_recording
        if rec.targets and self._target_overlay.targets and len(rec.events) == len(self._event_to_target_idx):
            self._on_targets_changed()

    def _poll_auto_target(self) -> None:
        """Pick the window of --auto-target-exe once it was there at two polls in a row.

        A larger window of the same process may replace it for a few seconds. When it closes
        within that time (an updater that restarts the program, for example), the search goes on.
        """
        now = time.monotonic()
        if self._player.is_playing:
            self._auto_target_seen = set()
            return  # target windows are fixed until it stops
        if self._auto_target_hwnd is not None:
            if not is_window_valid(self._auto_target_hwnd):
                self._auto_target_hwnd, self._auto_target_area = None, 0
                self._auto_target_deadline = now + AUTO_TARGET_TIMEOUT_SEC
            elif now >= self._auto_target_deadline:
                self._auto_target_timer.stop()
                return
        areas = {hwnd: area for hwnd in list_app_windows() if (area := self._auto_target_match(hwnd))}
        stable = [hwnd for hwnd in areas if hwnd in self._auto_target_seen]
        self._auto_target_seen = set(areas)
        if self._auto_target_hwnd is not None:
            self._auto_target_area = areas.get(self._auto_target_hwnd, self._auto_target_area)
            pid = get_window_process_id(self._auto_target_hwnd)
            stable = [h for h in stable if areas[h] > self._auto_target_area and get_window_process_id(h) == pid]
        if stable:
            best = max(stable, key=areas.__getitem__)
            if self._auto_target_hwnd is None:
                self._auto_target_deadline = now + AUTO_TARGET_SETTLE_SEC
            self._auto_target_hwnd, self._auto_target_area = best, areas[best]
            self._set_target(best, get_window_title(best))
        elif self._auto_target_hwnd is None and now >= self._auto_target_deadline:
            self._auto_target_timer.stop()
            self._show_toast(f"No {_truncate(self._auto_target_exe)} window found: use Pick Window")

    def _auto_target_match(self, hwnd: int) -> int:
        """Client area of a window that --auto-target-exe may pick, otherwise 0."""
        exe = get_window_exe_path(hwnd)
        if exe is None or os.path.basename(exe).lower() != self._auto_target_exe.lower() or self._is_own_window(hwnd):
            return 0
        rect = get_client_rect_screen(hwnd)  # None when minimized
        if rect is None or rect[2] < AUTO_TARGET_MIN_SIZE[0] or rect[3] < AUTO_TARGET_MIN_SIZE[1]:
            return 0
        return rect[2] * rect[3] if get_window_title(hwnd).strip() else 0

    def _add_follower(self, hwnd: int, title: str) -> None:
        if hwnd == self._target_hwnd or hwnd in self._follower_hwnds:
            self._show_toast("Window already added")
            return
        self._follower_hwnds.append(hwnd)
        self._follower_titles[hwnd] = title
        self._update_target_window_label()
        self._show_toast(f"Added follower: {_truncate(title or 'untitled window', 36)}")

    # ------------------------------------------------------------------
    # Virtual Windows: Windows Sandbox, Follow Host
    # ------------------------------------------------------------------
    def _open_virtual_windows(self) -> None:
        if self._targets_locked():
            return
        if self._virtual_dialog is None:
            dialog = VirtualWindowDialog(self._theme, self)
            dialog.sandbox_requested.connect(self._launch_sandbox)
            dialog.open_folder_requested.connect(
                lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(app_data_root())))
            )
            dialog.follow_host_toggled.connect(self._set_follow_host)
            dialog.set_follow_host(self._follow_host)
            dialog.set_sandbox_available(is_windows_sandbox_available())
            self._virtual_dialog = dialog
        dialog = self._virtual_dialog
        target_exe = get_window_exe_path(self._target_hwnd) if is_window_valid(self._target_hwnd) else None
        dialog.set_auto_exe_path(target_exe or str(default_preload_exe() or ""))
        if not dialog.isVisible():
            dialog.fit_height()
            dialog.move(self.frameGeometry().center() - dialog.rect().center())  # before show(): see __init__
            dialog.show()
        dialog.raise_()
        dialog.activateWindow()

    def _launch_sandbox(self, preload_exe_path: str) -> None:
        dialog = self._virtual_dialog
        if dialog is None or self._sandbox_thread is not None or self._targets_locked():
            return
        name = Path(preload_exe_path).name if preload_exe_path else ""
        dialog.show_sandbox_busy(f"Preparing {name or 'Macrocorder'} for the sandbox…")
        self._sandbox_thread = threading.Thread(
            target=self._bg_launch_sandbox, args=(preload_exe_path, name), name="SandboxLaunch", daemon=True
        )
        self._sandbox_thread.start()

    def _bg_launch_sandbox(self, preload_exe_path: str, name: str) -> None:
        """Worker thread: copying an app can take minutes the first time."""
        last_report = 0.0

        def report(done: int, total: int) -> None:
            nonlocal last_report
            now = time.monotonic()
            if now - last_report >= 0.2 and not self._sandbox_cancel.is_set():
                last_report = now
                mb = 1024 * 1024
                self._signals.sandbox_progress.emit(
                    f"Copying {name} for the sandbox: {done // mb} of {max(1, total // mb)} MB…"
                )

        outcome: SandboxResult | str
        try:
            outcome = launch_windows_sandbox_wsb(
                self._sync_bridge.path.parent,
                preload_exe=preload_exe_path,
                on_progress=report,
                cancel=self._sandbox_cancel,
            )
        except Exception as exc:  # anything else would leave the dialog waiting forever
            outcome = f"Could not prepare Windows Sandbox: {exc}"
        if not self._sandbox_cancel.is_set():
            self._signals.sandbox_finished.emit(outcome, name)

    def _ui_on_sandbox_progress(self, text: str) -> None:
        if self._virtual_dialog is not None and self._sandbox_thread is not None:
            self._virtual_dialog.show_sandbox_busy(text)

    def _ui_on_sandbox_finished(self, outcome: SandboxResult | str, name: str) -> None:
        self._sandbox_thread = None
        if self._virtual_dialog is None:
            return
        if isinstance(outcome, SandboxResult):
            self._virtual_dialog.show_sandbox_result(outcome, name)
        else:
            self._virtual_dialog.show_sandbox_error(outcome)

    def _set_follow_host(self, on: bool) -> None:
        if on != self._follow_host:
            self._follow_host = on
            if on:
                self._sync_bridge.prime()
                # Host macros always go to the window picked here, so show the picker buttons
                self.mode_segment.setCurrentIndex(PLAYBACK_MODES.index(PlaybackMode.BACKGROUND), animate=False)
                self._show_toast("Following host: pick the target window here")
            else:
                if self._following_run:
                    self._player.stop()
                self._show_toast("Stopped following the host")
        if self._virtual_dialog is not None:
            self._virtual_dialog.set_follow_host(on)
        self._update_sync_timer()

    def _update_sync_timer(self) -> None:
        if not self._follow_host and not self._sync_bridge.has_pending_write:
            self._sync_timer.stop()
        elif not self._sync_timer.isActive():
            self._sync_timer.start()

    def _on_sync_tick(self) -> None:
        self._sync_bridge.flush_pending()
        command = self._sync_bridge.poll() if self._follow_host else None
        if command is not None:
            if command.is_play:
                self._play_from_host(command)
            elif self._following_run and self._player.is_playing:
                self._player.stop()
                self._ghost_shield.stop()
                self._show_toast("Host stopped responding" if command.host_lost else "Host stopped playback")
        self._update_sync_timer()

    def _play_from_host(self, command: SyncCommand) -> None:
        """Replay the host's macro on the window(s) picked in this instance."""
        if self._recorder.is_recording:
            self._show_toast("Host started playing: ignored while recording")
            return
        if self._player.is_playing:
            if not self._following_run:
                self._show_toast("Host started playing: ignored during own playback")
                return
            self._player.stop()
        if not is_window_valid(self._target_hwnd) or self._target_unconfirmed:
            # A follower never guesses: no auto-pick, and nothing goes to an unconfirmed one
            self._show_toast("Host started playing: no target picked — click Pick Window")
            return
        if not self._ghost_target_ready():
            return
        recording, skipped = to_follower_recording(command.recording)
        if skipped and all(ev.event_type == EventType.MOUSE_MOVE for ev in recording.events):
            self._show_toast("Host macro has no clicks inside its target window")
            return
        cfg = replace(
            command.config,
            playback_mode=PlaybackMode.BACKGROUND,
            target_hwnd=self._target_hwnd,
            follower_hwnds=tuple(self._follower_hwnds),
        )
        if self._start_playback(recording, cfg, from_host=True):
            note = f" · {skipped} outside its target skipped" if skipped else ""
            self._show_toast(f"Playing with host{note}")

    def _publish_host_start(self, recording: MacroRecording, cfg: PlaybackConfig) -> None:
        self._sync_finish_timer.stop()
        if self._follow_host:
            return  # a follower never acts as host
        try:
            self._sync_bridge.publish_start(recording, cfg)
            self._sync_heartbeat_timer.start()
        except OSError:
            self._show_toast("Could not inform followers (sync folder not writable)")

    def _publish_host_stop(self, completed: bool = False) -> None:
        self._sync_finish_timer.stop()
        self._sync_heartbeat_timer.stop()
        self._sync_bridge.publish_stop(completed)
        self._update_sync_timer()

    def _on_hotkey_record(self) -> None:
        if self._hotkey_allowed(self._recorder.is_recording):
            self.toggle_record()

    def _on_hotkey_play(self) -> None:
        if self._hotkey_allowed(self._player.is_playing and not self._following_run):
            self.toggle_play()

    def _hotkey_allowed(self, stops_own_action: bool) -> bool:
        """Hotkeys are global: on the same PC they are meant for the host, not for a follower."""
        if not self._follow_host or stops_own_action:
            return True
        now = time.monotonic()
        if now - self._hotkeys_off_toast_at >= HOTKEYS_OFF_TOAST_SEC:
            self._hotkeys_off_toast_at = now
            self._alert(HOTKEYS_OFF_TEXT)
        return False

    # --- Window-relative coordinates ---------------------------------------
    def _target_relative(self, x: int, y: int) -> tuple[float | None, float | None]:
        """(rel_x, rel_y) of a screen point in the Ghost target, or (None, None).

        Points outside the client area stay absolute: clamping them to its edge would turn
        e.g. a title-bar or other-window click into a click on the wrong spot. Nothing is
        relative to an auto-picked window until the user confirmed it.
        """
        rect = None if self._target_unconfirmed else get_client_rect_screen(self._target_hwnd)
        if rect is None or not is_point_in_rect(rect, x, y):
            return (None, None)
        return normalize_to_rect(rect, x, y) or (None, None)

    def _with_relative_coords(self, recording: MacroRecording) -> MacroRecording:
        """Copy of `recording` whose screen-only events also carry target-relative coordinates."""
        # Once: recordings can be very long
        rect = None if self._target_unconfirmed else get_client_rect_screen(self._target_hwnd)
        if rect is None:
            return recording
        events = []
        for ev in recording.events:
            if ev.rel_x is None and ev.x is not None and ev.y is not None and is_point_in_rect(rect, ev.x, ev.y):
                u, v = normalize_to_rect(rect, ev.x, ev.y)
                ev = replace(ev, rel_x=u, rel_y=v)
            events.append(ev)
        return replace(recording, events=events)

    def _compile_targets(self, name: str) -> MacroRecording:
        """Build the click sequence from the pins, adding target-relative coordinates."""
        targets = []
        for tgt in self._target_overlay.targets:
            if tgt.rel_x is None:
                rel_x, rel_y = self._target_relative(tgt.x, tgt.y)
                tgt = replace(tgt, rel_x=rel_x, rel_y=rel_y)
            targets.append(tgt)
        recording = targets_to_recording(targets, name=name)
        # Pins may have moved over an unconfirmed window, which is not the remembered program
        recording.target_exe = "" if self._target_unconfirmed else self._target_exe
        return recording

    def _on_jitter_toggled(self, _checked: bool) -> None:
        self._sync_jitter_ui()
        self._persist_settings()

    def _on_jitter_value_changed(self, _value: int) -> None:
        self._persist_settings()

    def _sync_jitter_ui(self) -> None:
        enabled = self.sw_jitter.isChecked()
        self.jitter_ms_spin.setEnabled(enabled)
        self.jitter_px_spin.setEnabled(enabled)

    # ------------------------------------------------------------------
    # Transport Actions (Record / Stop / Play / Emergency Stop)
    # ------------------------------------------------------------------
    def toggle_record(self) -> None:
        if self._player.is_playing:
            self._player.stop()
            self._publish_host_stop()

        if self._recorder.is_recording:
            rec = self._recorder.stop(name=self.timeline_panel.name_input.text().strip() or "Quick Macro")
            # `rec` is complete: events still queued for the UI are in it and get dropped on arrival
            self._live_session = None
            for event in rec.events[self._live_handled_count :]:
                if event.rel_x is None:
                    self._add_relative_coords(event)
            if is_window_valid(self._target_hwnd) and not self._target_unconfirmed:
                rec.target_exe = self._target_exe
            self._current_recording = rec
            self.timeline_panel.set_recording(rec)
            self._refresh_metrics()
            self._show_toast(f"Recorded {len(rec.events)} actions ({rec.duration:.2f}s)")
        else:
            self._live_event_count = 0
            self._live_handled_count = 0
            self._record_session += 1
            self._live_session = self._record_session
            self._current_recording = MacroRecording(
                name=self.timeline_panel.name_input.text().strip() or "Quick Macro"
            )
            self.timeline_panel.set_recording(self._current_recording)
            cfg = RecordConfig(
                record_mouse_move=self.sw_mouse_move.isChecked(),
                record_mouse_clicks=self.sw_clicks_scroll.isChecked(),
                record_mouse_scroll=self.sw_clicks_scroll.isChecked(),
                record_keyboard=self.sw_keyboard.isChecked(),
            )
            self._recorder.start(cfg)

    def toggle_play(self) -> None:
        if self._recorder.is_recording:
            self.toggle_record()

        if self._player.is_playing:
            self._player.stop()
            self._ghost_shield.stop()
            self._publish_host_stop()
            return

        if not self._current_recording.events:
            self._show_toast("Record or load a macro first")
            return

        is_ghost = self._playback_mode == PlaybackMode.BACKGROUND
        if is_ghost and not self._ghost_target_ready():
            return

        has_targets = bool(self._target_overlay.targets)
        cfg = PlaybackConfig(
            speed=self._speed,
            loop_mode=self._loop_mode,
            loop_count=self.loop_count_spin.value(),
            loop_delay_ms=self.loop_delay_spin.value(),
            start_delay_ms=30 if has_targets else 0,
            playback_mode=self._playback_mode,
            target_hwnd=self._target_hwnd if is_ghost else None,
            follower_hwnds=tuple(self._follower_hwnds) if is_ghost else (),
            jitter_time_ms=self.jitter_ms_spin.value() if self.sw_jitter.isChecked() else 0,
            jitter_pos_px=self.jitter_px_spin.value() if self.sw_jitter.isChecked() else 0,
        )
        # Followers need target-relative positions, whatever mode this host plays in
        relative = self._with_relative_coords(self._current_recording)
        self._publish_host_start(relative, cfg)
        if not self._start_playback(relative if is_ghost else self._current_recording, cfg):
            self._publish_host_stop()

    def _ghost_target_ready(self) -> bool:
        """True when the Ghost BG window can be played on; otherwise tells the user why not.

        Without a usable target, the window under Target Pin #1 becomes the target. It can be the
        wrong one, so playing on it right away needs the program that was targeted before;
        otherwise the user has to see which window it is and press play once more.
        """
        if is_window_valid(self._target_hwnd):
            if self._target_unconfirmed:
                self._remember_target_exe()  # this is that second press
                self._recompile_pins()
        elif self._target_window_under_first_pin():
            if self._target_unconfirmed:
                title = _truncate(self._target_title or "untitled window", 36)
                self._alert(f"Ghost target: {title} — press Play again to start")
                return False
        else:
            had_target = self._target_hwnd is not None
            self._target_hwnd = None
            self._target_unconfirmed = False
            self._follower_hwnds = []
            self._update_target_window_label()
            self._alert(
                "Ghost BG target window was closed — pick it again"
                if had_target
                else "Ghost BG needs a target window — click Pick Window"
            )
            return False
        if is_window_minimized(self._target_hwnd):
            self._alert("Ghost BG target is minimized — restore it, then play")
            return False
        self._update_target_window_label()  # drops followers closed in the meantime
        return True

    def _target_window_under_first_pin(self) -> bool:
        """Select the window that pin #1 points at, looking through Macrocorder's own windows."""
        targets = self._target_overlay.targets
        if not targets:
            return False
        hwnd = find_window_at_point_excluding(targets[0].x, targets[0].y, self._is_own_window)
        if hwnd is None:
            return False
        same_program = bool(self._target_exe) and self._window_exe_name(hwnd) == self._target_exe
        self._set_target(hwnd, get_window_title(hwnd), confirmed=same_program)
        return True

    def _start_playback(self, recording: MacroRecording, cfg: PlaybackConfig, from_host: bool = False) -> bool:
        if self._window_picker is not None:
            self._window_picker.cancel()  # no-op unless it is open
        # Make target pins click-through BEFORE starting playback so target #1 never intercepts click #1
        has_targets = bool(self._target_overlay.targets)
        if has_targets:
            self._target_overlay.set_playback_mode(True)
        self._playing_config = cfg
        self._playing_targets = cfg.all_target_hwnds()
        self._inactive_targets = ()
        self._following_run = from_host
        self.progress_bar.setValue(0)
        started = self._player.play(recording, cfg)
        if not started:
            self._following_run = False
            if has_targets:
                self._target_overlay.set_playback_mode(False)
        return started

    def _on_emergency_stop(self) -> None:
        if self._recorder.is_recording:
            self.toggle_record()
        if self._player.is_playing:
            self._player.stop()
            self._show_toast("Playback stopped")
        self._ghost_shield.stop()
        self._publish_host_stop()  # also after a natural finish: followers may still be playing

    # ------------------------------------------------------------------
    # Background -> Main Thread Handlers
    # ------------------------------------------------------------------
    def _is_point_on_app_ui(self, x: int, y: int) -> bool:
        """Ignore clicks inside Macrocorder's own window or floating HUD while recording."""
        pt = QPoint(x, y)
        if self.isVisible() and self.frameGeometry().contains(pt):
            return True
        if self._hud.isVisible() and self._hud.frameGeometry().contains(pt):
            return True
        dialog = self._virtual_dialog
        if dialog is not None and dialog.isVisible() and dialog.frameGeometry().contains(pt):
            return True
        if self._target_overlay.is_point_on_overlay(x, y):
            return True
        return False

    def _bg_on_event(self, event: MacroEvent) -> None:
        # Runs on the pynput listener thread; for mouse events even inside the low-level hook
        # callback. Time spent here delays input system-wide, so only hand the event over.
        session = self._live_session
        if session is None:
            return  # recording just stopped; the recorder's result already has this event
        self._live_event_count += 1
        self._signals.event_captured.emit(event, self._live_event_count - 1, session)

    def _add_relative_coords(self, event: MacroEvent) -> None:
        """Fill a just captured event's target-relative position (shared with the recorder's list).

        Only when the target itself is under the pointer: another window covering it was the
        one being recorded, and that position means nothing relative to the target.
        """
        if self._target_hwnd and event.x is not None and event.y is not None:
            rel_x, rel_y = self._target_relative(event.x, event.y)
            if rel_x is not None and get_root_window_at_point(event.x, event.y) == self._target_hwnd:
                event.rel_x, event.rel_y = rel_x, rel_y

    def _ui_on_event_captured(self, event: MacroEvent, idx: int, session: int) -> None:
        if session != self._live_session:
            return  # queued before its recording stopped, which already contains it
        self._live_handled_count += 1
        self._add_relative_coords(event)
        self._current_recording.events.append(event)
        self.timeline_panel.append_live_event(event, idx)
        self._refresh_metrics()

    def _ui_on_record_state(self, active: bool) -> None:
        if active:
            self._clock_timer.start()
            if self.sw_dynamic_island.isChecked():
                self._hide_for_hud()
                self._hud.show_recording("00:00.0", 0)
        else:
            self._clock_timer.stop()
            self._hud.dismiss()
            if not self.isVisible():
                self.show()
                self.raise_()
        self._update_transport_ui()

    def _hide_for_hud(self) -> None:
        if self._virtual_dialog is not None:
            self._virtual_dialog.hide()
        self.hide()

    def _ui_on_play_state(self, active: bool) -> None:
        self._target_overlay.set_playback_mode(active)
        if active:
            if self._playing_targets and self._settings.ghost_shield:
                self._ghost_shield.start(self._playing_targets)
            if self.sw_dynamic_island.isChecked():
                self._hide_for_hud()
                loop_txt = self._format_loop_label(1)
                self._hud.show_playing(loop_txt, self._playing_detail())
        else:
            if not self._player.is_playing:  # this queued signal may arrive after a quick restart
                self._ghost_shield.stop()
            self._hud.dismiss()
            if not self.isVisible():
                self.show()
                self.raise_()
        self._update_transport_ui()

    def _playing_detail(self) -> str:
        """Speed, plus how many Ghost BG windows are being driven when there are followers."""
        total = len(self._playing_targets)
        windows = f" · {total - len(self._inactive_targets)}/{total} win" if total > 1 else ""
        speed = self._playing_config.speed if self._playing_config is not None else self._speed
        return f"{speed:.1f}×{windows}"

    def _ui_on_play_progress(self, prog: PlaybackProgress) -> None:
        self.progress_bar.setValue(int(prog.progress_ratio * 1000))
        loop_txt = self._format_loop_label(prog.loop_index)
        self.status_badge.set_status(
            f"PLAYING · {loop_txt}" + (f" · {self._playing_detail()}" if self._inactive_targets else ""),
            self._theme.green,
            self._theme.well_bg,
            self._theme.green,
            pulsing=True,
        )
        if self._hud.isVisible():
            self._hud.show_playing(loop_txt, self._playing_detail())
        if self._following_run:
            return  # the timeline and pins here show this instance's own macro, not the host's
        self.timeline_panel.highlight_event_index(prog.event_index)
        if 0 <= prog.event_index < len(self._event_to_target_idx):
            self._target_overlay.highlight_active_target(self._event_to_target_idx[prog.event_index])

    def _bg_on_play_finished(self, completed_normally: bool) -> None:
        """Playback thread: forward the finish (and any Ghost BG abort reason) to the UI thread."""
        self._signals.play_finished.emit(completed_normally)
        reason = self._player.stop_reason
        if reason is not None:
            self._signals.play_target_lost.emit(reason)

    def _ui_on_play_target_lost(self, reason: str) -> None:
        several = len(self._playing_targets) > 1
        if reason == STOP_TARGET_CLOSED:
            self._target_hwnd = None
            self._target_title = ""
            self._follower_hwnds = []
            self._update_target_window_label()
            what = "all target windows were closed — pick them again" if several else "target window was closed — pick it again"
            self._show_toast(f"Ghost BG stopped: {what}")
        elif reason == STOP_TARGET_MINIMIZED:
            what = "no target window is open and restored" if several else "target window was minimized"
            self._show_toast(f"Ghost BG stopped: {what}")

    def _ui_on_play_inactive_targets(self, hwnds: tuple[int, ...]) -> None:
        """Some (never all) Ghost BG windows were closed / minimized, or came back."""
        self._inactive_targets = hwnds
        self._ghost_shield.sync()
        self._update_target_window_label()
        if not hwnds:
            self._show_toast("Ghost BG: all windows active again")
            return
        active = len(self._playing_targets) - len(hwnds)
        self._show_toast(
            f"Ghost BG: {len(hwnds)} window{'s' if len(hwnds) > 1 else ''} closed or minimized — "
            f"still playing on {active}"
        )

    def _ui_on_play_finished(self, completed_normally: bool) -> None:
        if completed_normally:
            self.progress_bar.setValue(1000)
            skipped = len(self._inactive_targets)
            self._show_toast(
                "Macro playback complete"
                + (f" · {skipped} of {len(self._playing_targets)} windows closed or minimized" if skipped else "")
            )
        else:
            self.progress_bar.setValue(0)
        if not self._player.is_playing:  # otherwise this signal is about the previous playback
            self._following_run = False
            if self._sync_bridge.is_host_playing:
                if completed_normally:
                    self._sync_finish_timer.start()
                else:
                    self._publish_host_stop()
        self._update_transport_ui()

    def _update_recording_clock(self) -> None:
        elapsed = self._recorder.elapsed_seconds
        txt = _format_clock(elapsed)
        self.timer_label.setText(txt)
        if self._hud.isVisible():
            self._hud.show_recording(txt, self._live_event_count)

    # ------------------------------------------------------------------
    # Speed, Loop & Timeline Controls
    # ------------------------------------------------------------------
    def _on_speed_preset_changed(self, idx: int) -> None:
        if 0 <= idx < len(SPEED_PRESETS):
            self._speed = SPEED_PRESETS[idx]
            self.speed_slider.blockSignals(True)
            self.speed_slider.setValue(int(round(self._speed * 10)))
            self.speed_slider.blockSignals(False)
            self.speed_value_lbl.setText(f"{self._speed:.1f}×")
            self._persist_settings()

    def _on_speed_slider_changed(self, value: int) -> None:
        self._speed = round(value / 10.0, 1)
        self.speed_value_lbl.setText(f"{self._speed:.1f}×")
        if self._speed in SPEED_PRESETS:
            preset_idx = SPEED_PRESETS.index(self._speed)
            self.speed_segment.setCurrentIndex(preset_idx, animate=True, emit_signal=False)
        self._persist_settings()

    def _on_loop_mode_changed(self, idx: int) -> None:
        modes = [LoopMode.ONCE, LoopMode.COUNT, LoopMode.INFINITE]
        self._loop_mode = modes[idx]
        self.loop_summary_lbl.setVisible(self._loop_mode == LoopMode.ONCE)
        self.loop_extra_widget.setVisible(self._loop_mode != LoopMode.ONCE)
        self.count_wrap.setVisible(self._loop_mode == LoopMode.COUNT)
        self._update_loop_summary()
        self._persist_settings()

    def _update_loop_summary(self) -> None:
        if self._loop_mode == LoopMode.ONCE:
            self.loop_summary_lbl.setText("Single run")
        elif self._loop_mode == LoopMode.COUNT:
            self.loop_summary_lbl.setText(f"{self.loop_count_spin.value()}× · {self.loop_delay_spin.value()}ms gap")
        else:
            self.loop_summary_lbl.setText(f"Continuous · {self.loop_delay_spin.value()}ms gap")
        self._persist_settings()

    def _format_loop_label(self, loop_index: int) -> str:
        cfg = self._playing_config
        loop_mode = cfg.loop_mode if cfg is not None else self._loop_mode
        if loop_mode == LoopMode.ONCE:
            return "1/1"
        if loop_mode == LoopMode.COUNT:
            return f"{loop_index}/{cfg.loop_count if cfg is not None else self.loop_count_spin.value()}"
        return f"#{loop_index} ∞"

    def _on_right_tab_changed(self, idx: int) -> None:
        if idx != 3:
            self.settings_panel.cancel_active_capture()
        self.right_stack.setCurrentIndex(idx)
        if idx == 2:
            self._refresh_library()

    # ------------------------------------------------------------------
    # Multi-Target Sequential Clicker Sync
    # ------------------------------------------------------------------
    def _on_targets_changed(self) -> None:
        targets = self._target_overlay.targets
        self.targets_panel.set_targets(targets)

        if targets:
            name = self.targets_panel.name_input.text().strip() or "Multi-Target Sequence"
            self._current_recording = self._compile_targets(name)
            mapping: list[int] = []
            for t_idx, tgt in enumerate(targets):
                mapping.extend([t_idx] * (max(1, min(3, int(tgt.clicks))) * 2))
            self._event_to_target_idx = mapping
        else:
            self._event_to_target_idx = []
            if self._current_recording.targets:
                self._current_recording = MacroRecording(name="Untitled Macro")

        self.timeline_panel.set_recording(self._current_recording)
        self._refresh_metrics()
        self._update_transport_ui()

    def _on_overlay_target_selected(self, index: int) -> None:
        self.targets_panel.select_row(index)

    def _reorder_target(self, index: int, delta: int) -> None:
        new_idx = self._target_overlay.move_target_order(index, delta)
        self.targets_panel.select_row(new_idx)

    def _clear_all_targets(self) -> None:
        if self._player.is_playing:
            return
        self._target_overlay.clear_targets()
        self._show_toast("Cleared all targets")

    def _save_targets_layout(self, name: str) -> None:
        targets = self._target_overlay.targets
        if not targets:
            self._show_toast("Add at least one target first")
            return
        rec = self._compile_targets(name)
        self._current_recording = rec
        path = self._storage.save(rec)
        self._refresh_library()
        self._show_toast(f"Saved '{path.stem}' ({len(targets)} targets)")

    def _save_current_macro(self, name: str) -> None:
        if not self._current_recording.events:
            self._show_toast("Nothing to save yet")
            return
        self._current_recording.name = name
        path = self._storage.save(self._current_recording)
        self._refresh_library()
        self._show_toast(f"Saved '{path.stem}'")

    def _clear_current_macro(self) -> None:
        if self._recorder.is_recording or self._player.is_playing:
            return
        self._current_recording = MacroRecording(name="Untitled Macro")
        self.timeline_panel.set_recording(self._current_recording)
        self.progress_bar.setValue(0)
        self.timer_label.setText("00:00.0")
        self._refresh_metrics()
        self._update_transport_ui()
        self._show_toast("Cleared timeline")

    def _trim_mouse_moves(self) -> None:
        removed = self._current_recording.strip_mouse_moves()
        self.timeline_panel.set_recording(self._current_recording)
        self._refresh_metrics()
        self._show_toast(f"Removed {removed} move events")

    def _delete_single_event(self, event_index: int) -> None:
        if self._current_recording.remove_event(event_index):
            self.timeline_panel.set_recording(self._current_recording)
            self._refresh_metrics()
            self._update_transport_ui()

    def _load_macro_file(self, path: Path) -> None:
        try:
            rec = self._storage.load(path)
            if not is_window_valid(self._target_hwnd) or self._target_unconfirmed:
                self._target_exe = rec.target_exe.lower()  # before the pins are compiled
            self._current_recording = rec
            if rec.targets:
                self.targets_panel.name_input.setText(rec.name)
                self._target_overlay.load_targets(rec.targets, self._target_hwnd)
                self.right_tabs.setCurrentIndex(1, animate=True, emit_signal=True)
                self._show_toast(f"Loaded '{rec.name}' ({len(rec.targets)} targets)")
            else:
                self._event_to_target_idx = []
                self.timeline_panel.set_recording(rec)
                self.timer_label.setText(_format_clock(rec.duration))
                self._refresh_metrics()
                self._update_transport_ui()
                self.right_tabs.setCurrentIndex(0, animate=True, emit_signal=True)
                self._show_toast(f"Loaded '{rec.name}'")
        except Exception as exc:
            self._show_toast(f"Load failed: {exc}")

    def _delete_macro_file(self, path: Path) -> None:
        if self._storage.delete(path):
            self._refresh_library()
            self._show_toast("Deleted macro")

    def _refresh_library(self) -> None:
        self.library_panel.set_macros(self._storage.list_macros())

    def _refresh_metrics(self) -> None:
        counts = self._current_recording.event_counts()
        self.stat_clicks[1].setText(str(counts["clicks"] // 2 or counts["clicks"]))
        self.stat_keys[1].setText(str(counts["keys"] // 2 or counts["keys"]))
        self.stat_moves[1].setText(str(counts["moves"]))
        if not self._recorder.is_recording:
            self.timer_label.setText(_format_clock(self._current_recording.duration))

    def _update_transport_ui(self) -> None:
        rec = self._recorder.is_recording
        play = self._player.is_playing
        has_events = len(self._current_recording.events) > 0
        rec_hk = self._settings.hotkey_record
        play_hk = self._settings.hotkey_play
        for btn in self._target_btns:
            btn.setEnabled(not play)
        if self._virtual_dialog is not None:
            self._virtual_dialog.set_locked(play)

        if rec:
            self.record_btn.setText(f" Stop · {rec_hk}")
            self.record_btn.setIcon(icons.icon_stop("#FFFFFF", 15))
            self.record_btn.set_variant("red")
            self.play_btn.setEnabled(False)
            self.status_badge.set_status(
                "RECORDING",
                self._theme.red,
                self._theme.well_bg,
                self._theme.red,
                pulsing=True,
            )
        elif play:
            self.record_btn.setText(f" Record · {rec_hk}")
            self.record_btn.setIcon(icons.icon_record("#FFFFFF", 15))
            self.record_btn.setEnabled(False)
            self.play_btn.setText(f" Stop · {play_hk}")
            self.play_btn.setIcon(icons.icon_stop("#FFFFFF", 15))
            self.play_btn.set_variant("green")
            self.play_btn.setEnabled(True)
            self.status_badge.set_status(
                "PLAYING",
                self._theme.green,
                self._theme.well_bg,
                self._theme.green,
                pulsing=True,
            )
        else:
            self.record_btn.setEnabled(True)
            self.record_btn.setText(f" Record · {rec_hk}")
            self.record_btn.setIcon(icons.icon_record("#FFFFFF", 15))
            self.record_btn.set_variant("red")

            self.play_btn.setEnabled(has_events)
            self.play_btn.setText(f" Play · {play_hk}")
            self.play_btn.setIcon(icons.icon_play("#FFFFFF", 15))
            self.play_btn.set_variant("blurple")

            self.status_badge.set_status(
                "READY" if has_events else "IDLE",
                self._theme.blurple if has_events else self._theme.text_muted,
                self._theme.well_bg,
                self._theme.text_secondary,
                pulsing=False,
            )

    def _show_toast(self, message: str) -> None:
        self.toast_label.setText(message)
        QTimer.singleShot(3500, lambda: self.toast_label.setText("") if self.toast_label.text() == message else None)

    def _alert(self, message: str) -> None:
        """Toast for something the user must notice even when the main window is out of sight.

        A window that is open but covered by the game still counts as visible for Qt, so what
        matters is whether the user is working in Macrocorder.
        """
        self._show_toast(message)
        warning_beep()
        if self._hud.isVisible():
            self._hud.show_notice(message)
            return
        foreground = get_foreground_window()
        in_app = foreground is not None and self._is_own_window(foreground)
        if not in_app or not self.isVisible() or self.isMinimized():
            if self._notice_popup is None:
                self._notice_popup = NoticePopup(self._theme)
            self._notice_popup.show_text(message)

    def _toggle_always_on_top(self) -> None:
        self._always_on_top = not self._always_on_top
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, self._always_on_top)
        self.pin_badge.setVisible(self._always_on_top)
        self._persist_settings()
        self.show()

    def _restore_from_hud(self) -> None:
        self.show()
        self.raise_()
        self.activateWindow()

    # ------------------------------------------------------------------
    # Frameless Window Painting & Dragging
    # ------------------------------------------------------------------
    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(1.0, 1.0, self.width() - 2.0, self.height() - 2.0)

        p.setBrush(QColor(self._theme.window_bg))
        p.setPen(QPen(QColor(self._theme.border), 1.25))
        p.drawRoundedRect(rect, self.WINDOW_RADIUS, self.WINDOW_RADIUS)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._size_guard.attach()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton and event.position().y() <= 54:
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

    def closeEvent(self, event) -> None:
        if self._recorder.is_recording:
            self._recorder.stop()
        if self._player.is_playing:
            self._player.stop()
            self._publish_host_stop()
        elif self._sync_finish_timer.isActive():
            self._publish_host_stop(completed=True)
        self._sync_timer.stop()
        self._auto_target_timer.stop()
        self._sandbox_cancel.set()  # no sandbox may open after Macrocorder was closed
        if self._sandbox_thread is not None:
            self._sandbox_thread.join(timeout=2.0)
        if self._virtual_dialog is not None:
            self._virtual_dialog.close()
        if self._hotkeys is not None:
            self._hotkeys.stop()
        self._ghost_shield.stop()
        self._hud.dismiss()
        if self._notice_popup is not None:
            self._notice_popup.hide()
            self._notice_popup.deleteLater()
        self._target_overlay.dismiss_all()
        if self._window_picker is not None:
            self._window_picker.hide()
            self._window_picker.deleteLater()
        super().closeEvent(event)
