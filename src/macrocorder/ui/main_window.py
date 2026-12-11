"""Main frameless iOS-styled Discord-themed desktop window for Macrocorder."""

from __future__ import annotations

import os
from pathlib import Path

from PySide6.QtCore import QObject, QPoint, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QMouseEvent, QPainter, QPen
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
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
from macrocorder.core.win32_input import (
    get_window_process_id,
    get_window_title,
    is_window_minimized,
    is_window_valid,
)
from macrocorder.ui import icons
from macrocorder.ui.floating_hud import FloatingHUD
from macrocorder.ui.settings_panel import SettingsPanel
from macrocorder.ui.target_overlay import TargetOverlayController
from macrocorder.ui.targets_panel import TargetsPanel
from macrocorder.ui.themes import THEME_ORDER, THEMES, ThemePalette, build_stylesheet
from macrocorder.ui.timeline import LibraryPanel, TimelinePanel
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
    "• Clicks use the recorded screen positions, so don't move or resize the target window.\n"
    "• The target must stay open and not minimized.\n"
    "• Modifier shortcuts (Ctrl+C, Shift+click, ...) usually don't work in the background.\n"
    "• Many games and DirectInput / raw-input apps ignore background input entirely.",
    "Snap-Back: each click moves the real cursor, clicks, then snaps the cursor back to where it "
    "was at the press.\n"
    "• Clicks activate the target window, so keystrokes that follow go to that window.\n"
    "• Drags are replayed while the button is held.",
]


def _truncate(text: str, limit: int = 30) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _format_clock(seconds: float) -> str:
    mins = int(seconds // 60)
    rem = seconds % 60.0
    return f"{mins:02d}:{rem:04.1f}"


class EngineSignals(QObject):
    """Thread-safe Qt signal bridge for background recorder, player, and hotkey threads."""

    event_captured = Signal(object, int)
    record_state_changed = Signal(bool)
    play_state_changed = Signal(bool)
    play_progress = Signal(object)
    play_finished = Signal(bool)
    play_target_lost = Signal(str)  # STOP_TARGET_* reason when Ghost BG aborts by itself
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
    ) -> None:
        super().__init__()
        self.setWindowTitle("Macrocorder")
        self.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.Window)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.resize(880, 750)
        self.setMinimumSize(870, 730)

        self._hydrating = True
        self._settings_store = SettingsStore(settings_path)
        self._settings: AppSettings = self._settings_store.load()

        theme_key = self._settings.theme if self._settings.theme in THEMES else "dark"
        self._theme: ThemePalette = THEMES[theme_key]
        self._drag_offset: QPoint | None = None
        self._always_on_top = self._settings.always_on_top
        self._current_recording = MacroRecording(name="Quick Macro")
        self._live_event_count = 0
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
        self._window_picker: WindowPickerOverlay | None = None

        self._storage = MacroStorage(macros_dir)
        self._signals = EngineSignals(self)

        # Floating iOS Dynamic Island HUD
        self._hud = FloatingHUD()
        self._hud.stop_requested.connect(self._on_emergency_stop)
        self._hud.expand_requested.connect(self._restore_from_hud)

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
        self._signals.hotkey_toggle_record.connect(self.toggle_record)
        self._signals.hotkey_toggle_play.connect(self.toggle_play)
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

    # ------------------------------------------------------------------
    # UI Construction
    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(16, 14, 16, 14)
        outer.setSpacing(12)

        # 1. Custom iOS / macOS Title Header
        outer.addWidget(self._build_titlebar())

        # 2. Main 2-column content area
        content = QHBoxLayout()
        content.setSpacing(14)

        left_col = QVBoxLayout()
        left_col.setSpacing(12)
        left_col.addWidget(self._build_transport_card())
        left_col.addWidget(self._build_speed_loop_card())
        left_col.addWidget(self._build_options_card())
        left_col.addStretch(1)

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
        bar.setFixedHeight(36)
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
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(12)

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
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(10)

        # Speed section
        spd_hdr = QHBoxLayout()
        spd_title = QLabel("PLAYBACK SPEED")
        spd_title.setObjectName("SectionHeader")
        self.speed_value_lbl = QLabel("1.0×")
        self.speed_value_lbl.setStyleSheet(
            "color: #5865F2; font-size: 13px; font-weight: 700;"
        )
        spd_hdr.addWidget(spd_title)
        spd_hdr.addStretch(1)
        spd_hdr.addWidget(self.speed_value_lbl)
        layout.addLayout(spd_hdr)

        self.speed_segment = IOSSegmentedControl(SPEED_PRESET_LABELS, selected_index=1, height=32)
        self.speed_segment.currentIndexChanged.connect(self._on_speed_preset_changed)
        layout.addWidget(self.speed_segment)

        # Fine slider (2..100 => 0.2x..10.0x)
        slider_row = QHBoxLayout()
        slider_row.setSpacing(8)
        min_lbl = QLabel("0.2×")
        min_lbl.setObjectName("MutedText")
        self.speed_slider = QSlider(Qt.Orientation.Horizontal)
        self.speed_slider.setRange(2, 100)
        self.speed_slider.setValue(10)
        self.speed_slider.valueChanged.connect(self._on_speed_slider_changed)
        max_lbl = QLabel("10×")
        max_lbl.setObjectName("MutedText")
        slider_row.addWidget(min_lbl)
        slider_row.addWidget(self.speed_slider, 1)
        slider_row.addWidget(max_lbl)
        layout.addLayout(slider_row)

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
        layout.addLayout(loop_hdr)

        self.loop_segment = IOSSegmentedControl(["Once", "Repeat", "∞ Infinite"], selected_index=0, height=32)
        self.loop_segment.currentIndexChanged.connect(self._on_loop_mode_changed)
        layout.addWidget(self.loop_segment)

        # Repeat count + inter-loop delay controls
        self.loop_extra_widget = QWidget()
        self.loop_extra_widget.setFixedHeight(36)
        extra_lay = QHBoxLayout(self.loop_extra_widget)
        extra_lay.setContentsMargins(0, 4, 0, 2)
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
        self.loop_count_spin.setFixedSize(82, 30)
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
        self.loop_delay_spin.setFixedSize(98, 30)
        self.loop_delay_spin.valueChanged.connect(self._update_loop_summary)

        extra_lay.addWidget(self.count_wrap)
        extra_lay.addStretch(1)
        extra_lay.addWidget(delay_lbl)
        extra_lay.addWidget(self.loop_delay_spin)
        self.loop_extra_widget.setVisible(False)
        layout.addWidget(self.loop_extra_widget)

        return card

    def _build_options_card(self) -> IOSCard:
        card = IOSCard()
        self.options_card = card
        layout = QVBoxLayout(card)
        layout.setContentsMargins(16, 12, 16, 12)
        layout.setSpacing(6)

        hdr = QLabel("CAPTURE & BEHAVIOR")
        hdr.setObjectName("SectionHeader")
        layout.addWidget(hdr)

        self.sw_mouse_move = IOSToggleSwitch(checked=True, accent="green")
        self.sw_clicks_scroll = IOSToggleSwitch(checked=True, accent="green")
        self.sw_keyboard = IOSToggleSwitch(checked=True, accent="green")
        self.sw_dynamic_island = IOSToggleSwitch(checked=True, accent="blurple")

        self.sw_mouse_move.toggled.connect(self._on_option_toggled)
        self.sw_clicks_scroll.toggled.connect(self._on_option_toggled)
        self.sw_keyboard.toggled.connect(self._on_option_toggled)
        self.sw_dynamic_island.toggled.connect(self._on_option_toggled)

        # Compact 2x2 grid (hints live in tooltips) to leave room for the playback-mode section
        grid = QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(2)
        compact_rows = [
            ("Mouse Moves", "Smooth 60Hz cursor path tracking", self.sw_mouse_move),
            ("Clicks & Wheel", "Left, right, middle buttons & wheel", self.sw_clicks_scroll),
            ("Keyboard", "Full key press/release with Win32 VKs", self.sw_keyboard),
            ("Island HUD", "Collapse to floating mini-pill while active", self.sw_dynamic_island),
        ]
        for i, (title, hint, switch) in enumerate(compact_rows):
            row = IOSSettingRow(title, "", switch)
            row.setToolTip(hint)
            grid.addWidget(row, i // 2, i % 2)
        layout.addLayout(grid)

        # --- Multitasking playback mode ---
        self.opt_divider = QFrame()
        self.opt_divider.setFixedHeight(1)
        layout.addSpacing(2)
        layout.addWidget(self.opt_divider)
        layout.addSpacing(2)

        mode_row = QHBoxLayout()
        mode_row.setSpacing(10)
        mode_title = QLabel("PLAYBACK MODE")
        mode_title.setObjectName("SectionHeader")
        self.mode_segment = IOSSegmentedControl(PLAYBACK_MODE_LABELS, selected_index=0, height=30)
        self.mode_segment.currentIndexChanged.connect(self._on_playback_mode_changed)
        mode_row.addWidget(mode_title)
        mode_row.addWidget(self.mode_segment, 1)
        layout.addLayout(mode_row)

        # Shared row: mode hint (Standard / Snap-Back) or Ghost BG target window picker
        mode_info = QWidget()
        mode_info.setFixedHeight(30)
        mi_lay = QHBoxLayout(mode_info)
        mi_lay.setContentsMargins(2, 0, 2, 0)
        mi_lay.setSpacing(8)
        self.mode_hint_lbl = QLabel(PLAYBACK_MODE_HINTS[0])
        self.mode_hint_lbl.setObjectName("RowHint")
        self.mode_hint_lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.target_window_row = QWidget()
        tw_lay = QHBoxLayout(self.target_window_row)
        tw_lay.setContentsMargins(0, 0, 0, 0)
        tw_lay.setSpacing(8)
        tw_cap = QLabel("Target")
        tw_cap.setObjectName("RowTitle")
        self.target_window_lbl = QLabel("No window picked")
        self.target_window_lbl.setObjectName("MutedText")
        self.target_window_lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.pick_window_btn = IOSPillButton("Pick Window", variant="neutral", height=26, radius=13)
        self.pick_window_btn.clicked.connect(self._start_window_pick)
        tw_lay.addWidget(tw_cap)
        tw_lay.addWidget(self.target_window_lbl, 1)
        tw_lay.addWidget(self.pick_window_btn)
        self.target_window_row.setVisible(False)
        mi_lay.addWidget(self.mode_hint_lbl, 1)
        mi_lay.addWidget(self.target_window_row, 1)
        layout.addWidget(mode_info)

        # Humanizer jitter row: toggle + +ms (delay only) + ±px (symmetric)
        jitter_row = QHBoxLayout()
        jitter_row.setContentsMargins(2, 2, 2, 0)
        jitter_row.setSpacing(8)
        jitter_title = QLabel("Humanizer Jitter")
        jitter_title.setObjectName("RowTitle")
        self.jitter_ms_spin = QSpinBox()
        self.jitter_ms_spin.setRange(0, 1000)
        self.jitter_ms_spin.setValue(25)
        self.jitter_ms_spin.setPrefix("+")
        self.jitter_ms_spin.setSuffix(" ms")
        self.jitter_ms_spin.setFixedSize(80, 28)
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
        self.jitter_px_spin.setFixedSize(68, 28)
        self.jitter_px_spin.setToolTip("Random click offset per click (down + up share the same offset)")
        self.jitter_px_spin.valueChanged.connect(self._on_jitter_value_changed)
        self.sw_jitter = IOSToggleSwitch(checked=False, accent="blurple")
        self.sw_jitter.toggled.connect(self._on_jitter_toggled)
        jitter_row.addWidget(jitter_title)
        jitter_row.addStretch(1)
        jitter_row.addWidget(self.jitter_ms_spin)
        jitter_row.addWidget(self.jitter_px_spin)
        jitter_row.addWidget(self.sw_jitter)
        layout.addLayout(jitter_row)

        return card

    def _build_footer(self) -> QWidget:
        footer = QWidget()
        footer.setFixedHeight(26)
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
        self._target_overlay.apply_theme(theme)

        for seg in (self.theme_segment, self.speed_segment, self.loop_segment, self.right_tabs, self.mode_segment):
            seg.apply_theme(theme)

        for sw in (self.sw_mouse_move, self.sw_clicks_scroll, self.sw_keyboard, self.sw_dynamic_island, self.sw_jitter):
            sw.apply_theme(theme)

        self.pick_window_btn.apply_theme(theme)
        self.opt_divider.setStyleSheet(f"background-color: {theme.border_subtle};")
        if self._window_picker is not None:
            self._window_picker.apply_theme(theme)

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
        self.mode_hint_lbl.setVisible(not is_ghost)
        self.target_window_row.setVisible(is_ghost)
        self.target_window_row.setToolTip(PLAYBACK_MODE_TOOLTIPS[idx])
        self.mode_segment.setToolTip(PLAYBACK_MODE_TOOLTIPS[idx])
        self._update_target_window_label()

    def _update_target_window_label(self) -> None:
        if self._target_hwnd and is_window_valid(self._target_hwnd):
            title = self._target_title or f"HWND 0x{self._target_hwnd:X}"
            self.target_window_lbl.setText(_truncate(title))
            self.target_window_lbl.setToolTip(f"{title}\nHWND 0x{self._target_hwnd:X}")
        else:
            self.target_window_lbl.setText("No window picked")
            self.target_window_lbl.setToolTip("")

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
        if self._window_picker is not None and self._window_picker.isVisible():
            self._window_picker.cancel()
            return
        if self._window_picker is None:
            self._window_picker = WindowPickerOverlay(
                self._theme, is_own_window=self._is_own_window
            )
            self._window_picker.picked.connect(self._on_window_picked)
            self._window_picker.cancelled.connect(lambda: self._show_toast("Window pick cancelled"))
        self._window_picker.start()

    def _on_window_picked(self, hwnd: int, title: str) -> None:
        self._target_hwnd = hwnd
        self._target_title = title or get_window_title(hwnd)
        self._update_target_window_label()
        self._show_toast(f"Ghost target: {_truncate(self._target_title or 'untitled window', 36)}")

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

        if self._recorder.is_recording:
            rec = self._recorder.stop(name=self.timeline_panel.name_input.text().strip() or "Quick Macro")
            self._current_recording = rec
            self.timeline_panel.set_recording(rec)
            self._refresh_metrics()
            self._show_toast(f"Recorded {len(rec.events)} actions ({rec.duration:.2f}s)")
        else:
            self._live_event_count = 0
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
            return

        if not self._current_recording.events:
            self._show_toast("Record or load a macro first")
            return

        if self._playback_mode == PlaybackMode.BACKGROUND:
            if not is_window_valid(self._target_hwnd):
                had_target = self._target_hwnd is not None
                self._target_hwnd = None
                self._update_target_window_label()
                self._show_toast(
                    "Ghost BG target window was closed — pick it again"
                    if had_target
                    else "Ghost BG needs a target window — click Pick Window"
                )
                return
            if is_window_minimized(self._target_hwnd):
                self._show_toast("Ghost BG target is minimized — restore it, then play")
                return

        # Make target pins click-through BEFORE starting playback so target #1 never intercepts click #1
        has_targets = bool(self._target_overlay.targets)
        if has_targets:
            self._target_overlay.set_playback_mode(True)

        cfg = PlaybackConfig(
            speed=self._speed,
            loop_mode=self._loop_mode,
            loop_count=self.loop_count_spin.value(),
            loop_delay_ms=self.loop_delay_spin.value(),
            start_delay_ms=30 if has_targets else 0,
            playback_mode=self._playback_mode,
            target_hwnd=self._target_hwnd if self._playback_mode == PlaybackMode.BACKGROUND else None,
            jitter_time_ms=self.jitter_ms_spin.value() if self.sw_jitter.isChecked() else 0,
            jitter_pos_px=self.jitter_px_spin.value() if self.sw_jitter.isChecked() else 0,
        )
        self.progress_bar.setValue(0)
        if not self._player.play(self._current_recording, cfg) and has_targets:
            self._target_overlay.set_playback_mode(False)

    def _on_emergency_stop(self) -> None:
        if self._recorder.is_recording:
            self.toggle_record()
        if self._player.is_playing:
            self._player.stop()
            self._show_toast("Playback stopped")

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
        if self._target_overlay.is_point_on_overlay(x, y):
            return True
        return False

    def _bg_on_event(self, event: MacroEvent) -> None:
        self._live_event_count += 1
        self._signals.event_captured.emit(event, self._live_event_count - 1)

    def _ui_on_event_captured(self, event: MacroEvent, idx: int) -> None:
        self._current_recording.events.append(event)
        self.timeline_panel.append_live_event(event, idx)
        self._refresh_metrics()

    def _ui_on_record_state(self, active: bool) -> None:
        if active:
            self._clock_timer.start()
            if self.sw_dynamic_island.isChecked():
                self.hide()
                self._hud.show_recording("00:00.0", 0)
        else:
            self._clock_timer.stop()
            self._hud.dismiss()
            if not self.isVisible():
                self.show()
                self.raise_()
        self._update_transport_ui()

    def _ui_on_play_state(self, active: bool) -> None:
        self._target_overlay.set_playback_mode(active)
        if active:
            if self.sw_dynamic_island.isChecked():
                self.hide()
                loop_txt = self._format_loop_label(1)
                self._hud.show_playing(loop_txt, f"{self._speed:.1f}×")
        else:
            self._hud.dismiss()
            if not self.isVisible():
                self.show()
                self.raise_()
        self._update_transport_ui()

    def _ui_on_play_progress(self, prog: PlaybackProgress) -> None:
        self.progress_bar.setValue(int(prog.progress_ratio * 1000))
        loop_txt = self._format_loop_label(prog.loop_index)
        self.status_badge.set_status(
            f"PLAYING · {loop_txt}",
            self._theme.green,
            self._theme.well_bg,
            self._theme.green,
            pulsing=True,
        )
        if self._hud.isVisible():
            self._hud.show_playing(loop_txt, f"{self._speed:.1f}×")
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
        if reason == STOP_TARGET_CLOSED:
            self._target_hwnd = None
            self._target_title = ""
            self._update_target_window_label()
            self._show_toast("Ghost BG stopped: target window was closed — pick it again")
        elif reason == STOP_TARGET_MINIMIZED:
            self._show_toast("Ghost BG stopped: target window was minimized")

    def _ui_on_play_finished(self, completed_normally: bool) -> None:
        if completed_normally:
            self.progress_bar.setValue(1000)
            self._show_toast("Macro playback complete")
        else:
            self.progress_bar.setValue(0)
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
        if self._loop_mode == LoopMode.ONCE:
            return "1/1"
        if self._loop_mode == LoopMode.COUNT:
            return f"{loop_index}/{self.loop_count_spin.value()}"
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
            self._current_recording = targets_to_recording(targets, name=name)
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
        rec = targets_to_recording(targets, name=name)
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
            self._current_recording = rec
            if rec.targets:
                self.targets_panel.name_input.setText(rec.name)
                self._target_overlay.load_targets(rec.targets)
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

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton and event.position().y() <= 54:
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
        if self._hotkeys is not None:
            self._hotkeys.stop()
        self._hud.dismiss()
        self._target_overlay.dismiss_all()
        if self._window_picker is not None:
            self._window_picker.hide()
            self._window_picker.deleteLater()
        super().closeEvent(event)
