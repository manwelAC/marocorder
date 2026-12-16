"""iOS x Discord Settings panel with persistent click-to-rebind global hotkeys."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QFocusEvent, QKeyEvent
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from macrocorder.core.hotkeys import MODIFIER_ORDER, canonicalize_hotkey, vk_to_key_token
from macrocorder.core.settings import (
    DEFAULT_PLAY_HOTKEY,
    DEFAULT_RECORD_HOTKEY,
    DEFAULT_STOP_HOTKEY,
    AppSettings,
)
from macrocorder.ui.themes import ThemePalette
from macrocorder.ui.widgets import IOSCard, IOSPillButton, IOSSettingRow, IOSToggleSwitch


_QT_KEY_TO_TOKEN: dict[int, str] = {
    int(Qt.Key.Key_Escape): "Esc",
    int(Qt.Key.Key_Space): "Space",
    int(Qt.Key.Key_Tab): "Tab",
    int(Qt.Key.Key_Return): "Enter",
    int(Qt.Key.Key_Enter): "Enter",
    int(Qt.Key.Key_Backspace): "Backspace",
    int(Qt.Key.Key_Insert): "Insert",
    int(Qt.Key.Key_Delete): "Delete",
    int(Qt.Key.Key_Home): "Home",
    int(Qt.Key.Key_End): "End",
    int(Qt.Key.Key_PageUp): "PageUp",
    int(Qt.Key.Key_PageDown): "PageDown",
    int(Qt.Key.Key_Pause): "Pause",
    int(Qt.Key.Key_Up): "Up",
    int(Qt.Key.Key_Down): "Down",
    int(Qt.Key.Key_Left): "Left",
    int(Qt.Key.Key_Right): "Right",
    int(Qt.Key.Key_CapsLock): "CapsLock",
    int(Qt.Key.Key_NumLock): "NumLock",
    int(Qt.Key.Key_ScrollLock): "ScrollLock",
    int(Qt.Key.Key_Print): "PrintScreen",
    **{int(Qt.Key.Key_F1) + i: f"F{i + 1}" for i in range(24)},
}

HOTKEY_TOOLTIP = (
    "Click, then press a key or combo.\nA digit hotkey also fires from the numpad.\n"
    "Messages about a refused hotkey can't show over an exclusive-fullscreen game: use borderless or windowed."
)

_QT_MODIFIER_KEYS = {
    int(Qt.Key.Key_Control),
    int(Qt.Key.Key_Shift),
    int(Qt.Key.Key_Alt),
    int(Qt.Key.Key_AltGr),
    int(Qt.Key.Key_Meta),
}


def qt_key_event_to_hotkey(event: QKeyEvent) -> str | None:
    """Convert a Qt QKeyEvent into a canonical hotkey string (e.g., 'F8', 'Ctrl+Shift+R')."""
    qt_key = int(event.key())
    if qt_key in _QT_MODIFIER_KEYS:
        return None

    mods: list[str] = []
    qt_mods = event.modifiers()
    if qt_mods & Qt.KeyboardModifier.ControlModifier:
        mods.append("Ctrl")
    if qt_mods & Qt.KeyboardModifier.ShiftModifier:
        mods.append("Shift")
    if qt_mods & Qt.KeyboardModifier.AltModifier:
        mods.append("Alt")

    # Same virtual-key mapping as the global listener. Never event.text(): that gives "~" for
    # Shift+`, and for dead keys or an IME a character that the listener doesn't see.
    key_token: str | None = _QT_KEY_TO_TOKEN.get(qt_key) or vk_to_key_token(event.nativeVirtualKey())
    if key_token is None:
        if int(Qt.Key.Key_A) <= qt_key <= int(Qt.Key.Key_Z):
            key_token = chr(qt_key)
        elif int(Qt.Key.Key_0) <= qt_key <= int(Qt.Key.Key_9):
            key_token = chr(qt_key)

    if key_token is None:
        return None

    ordered = [m for m in MODIFIER_ORDER if m in mods]
    return canonicalize_hotkey("+".join([*ordered, key_token]))


class HotkeyRecorderButton(QPushButton):
    """Discord-style interactive keycap button that captures a new hotkey when clicked."""

    binding_captured = Signal(str)
    capture_changed = Signal(bool)

    def __init__(self, binding: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._binding = binding
        self._capturing = False
        self._theme: ThemePalette | None = None

        self.setFixedHeight(32)
        self.setMinimumWidth(112)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.clicked.connect(self._toggle_capture)
        self._refresh_text()

    def binding(self) -> str:
        return self._binding

    def set_binding(self, binding: str) -> None:
        self._binding = binding
        self._stop_capture()
        self._refresh_text()

    def is_capturing(self) -> bool:
        return self._capturing

    def cancel_capture(self) -> None:
        self._stop_capture()

    def apply_theme(self, theme: ThemePalette) -> None:
        self._theme = theme
        self._update_style()

    def _toggle_capture(self) -> None:
        if self._capturing:
            self._stop_capture()
        else:
            self._start_capture()

    def _start_capture(self) -> None:
        self._capturing = True
        self.setFocus(Qt.FocusReason.MouseFocusReason)
        self._refresh_text()
        self._update_style()
        self.capture_changed.emit(True)

    def _stop_capture(self) -> None:
        was_capturing = self._capturing
        self._capturing = False
        self._refresh_text()
        self._update_style()
        if was_capturing:
            self.capture_changed.emit(False)

    def _refresh_text(self) -> None:
        self.setText("Press key..." if self._capturing else self._binding)

    def _update_style(self) -> None:
        if self._theme is None:
            return
        t = self._theme
        if self._capturing:
            self.setStyleSheet(
                f"""
                QPushButton {{
                    background-color: {t.blurple};
                    color: #FFFFFF;
                    border: 1.5px solid #FFFFFF;
                    border-radius: 10px;
                    padding: 0 12px;
                    font-family: "Cascadia Mono", "Consolas", monospace;
                    font-size: 12px;
                    font-weight: 700;
                }}
                """
            )
        else:
            self.setStyleSheet(
                f"""
                QPushButton {{
                    background-color: {t.well_bg};
                    color: {t.text_primary};
                    border: 1px solid {t.border};
                    border-radius: 10px;
                    padding: 0 12px;
                    font-family: "Cascadia Mono", "Consolas", monospace;
                    font-size: 12px;
                    font-weight: 700;
                }}
                QPushButton:hover {{
                    background-color: {t.elevated_bg};
                    border: 1px solid {t.blurple};
                }}
                """
            )

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if not self._capturing:
            super().keyPressEvent(event)
            return

        event.accept()
        spec = qt_key_event_to_hotkey(event)
        if spec is None:
            return

        self._stop_capture()
        self.binding_captured.emit(spec)

    def focusOutEvent(self, event: QFocusEvent) -> None:
        if self._capturing:
            self._stop_capture()
        super().focusOutEvent(event)


class SettingsPanel(IOSCard):
    """Dedicated iOS-styled Discord Settings view for persistent hotkeys and defaults."""

    hotkey_changed = Signal(str, str)  # (action_key, new_binding)
    capture_state_changed = Signal(bool)
    reset_hotkeys_requested = Signal()
    reset_all_requested = Signal()

    def __init__(self, settings_path: Path, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._theme: ThemePalette | None = None
        self._settings_path = settings_path

        root = QVBoxLayout(self)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(10)

        # Header
        hdr = QHBoxLayout()
        title = QLabel("GLOBAL HOTKEYS")
        title.setObjectName("SectionHeader")
        self.saved_pill = QLabel("AUTO-SAVED")
        self.saved_pill.setFixedHeight(20)
        hdr.addWidget(title)
        hdr.addStretch(1)
        hdr.addWidget(self.saved_pill)
        root.addLayout(hdr)

        # Grouped keybind container
        self.hotkey_group = QFrame()
        self.hotkey_group.setObjectName("SettingsGroup")
        hg_lay = QVBoxLayout(self.hotkey_group)
        hg_lay.setContentsMargins(12, 8, 12, 8)
        hg_lay.setSpacing(7)

        self.rec_btn = HotkeyRecorderButton(DEFAULT_RECORD_HOTKEY)
        self.play_btn = HotkeyRecorderButton(DEFAULT_PLAY_HOTKEY)
        self.stop_btn = HotkeyRecorderButton(DEFAULT_STOP_HOTKEY)

        self._buttons = {
            "record": self.rec_btn,
            "play": self.play_btn,
            "emergency_stop": self.stop_btn,
        }

        self._div1 = QFrame()
        self._div1.setFixedHeight(1)
        self._div2 = QFrame()
        self._div2.setFixedHeight(1)

        hg_lay.addWidget(self._make_hotkey_row("Record / Stop", "Start or finish capturing actions", self.rec_btn))
        hg_lay.addWidget(self._div1)
        hg_lay.addWidget(self._make_hotkey_row("Play / Stop", "Execute or halt current macro", self.play_btn))
        hg_lay.addWidget(self._div2)
        hg_lay.addWidget(self._make_hotkey_row("Emergency Kill Switch", "Immediately stop & release keys", self.stop_btn))
        root.addWidget(self.hotkey_group)

        for action_key, btn in self._buttons.items():
            btn.setToolTip(HOTKEY_TOOLTIP)
            btn.binding_captured.connect(lambda spec, k=action_key: self._on_binding_captured(k, spec))
            btn.capture_changed.connect(lambda active, k=action_key: self._on_capture_changed(k, active))

        # Validation / helper feedback line
        self.feedback_label = QLabel(
            "Click any keybind pill and press a key or combo (e.g. F8, Ctrl+Shift+R). "
            "Your bindings stay remembered across restarts until changed or reset."
        )
        self.feedback_label.setWordWrap(True)
        self.feedback_label.setObjectName("MutedText")
        root.addWidget(self.feedback_label)

        # Capture & HUD toggles (MacrocorderWindow aliases the switches and persists them)
        capture_title = QLabel("CAPTURE & HUD")
        capture_title.setObjectName("SectionHeader")
        root.addWidget(capture_title)

        self.sw_mouse_move = IOSToggleSwitch(checked=True, accent="green")
        self.sw_clicks_scroll = IOSToggleSwitch(checked=True, accent="green")
        self.sw_keyboard = IOSToggleSwitch(checked=True, accent="green")
        self.sw_dynamic_island = IOSToggleSwitch(checked=True, accent="blurple")
        self._switches = (
            self.sw_mouse_move,
            self.sw_clicks_scroll,
            self.sw_keyboard,
            self.sw_dynamic_island,
        )

        self.capture_group = QFrame()
        self.capture_group.setObjectName("SettingsGroup")
        cg_lay = QVBoxLayout(self.capture_group)
        cg_lay.setContentsMargins(10, 4, 10, 4)
        cg_lay.setSpacing(0)
        self._capture_dividers: list[QFrame] = []
        for title_text, hint, switch in (
            ("Mouse Movement", "Smooth 60Hz cursor path tracking", self.sw_mouse_move),
            ("Mouse Clicks & Scroll", "Left, right, middle buttons & wheel", self.sw_clicks_scroll),
            ("Keyboard Taps", "Full key press/release with Win32 VKs", self.sw_keyboard),
            ("Dynamic Island HUD", "Collapse to floating mini-pill while active", self.sw_dynamic_island),
        ):
            if cg_lay.count():
                divider = QFrame()
                divider.setFixedHeight(1)
                self._capture_dividers.append(divider)
                cg_lay.addWidget(divider)
            cg_lay.addWidget(IOSSettingRow(title_text, hint, switch))
        root.addWidget(self.capture_group)

        # Storage info card
        self.storage_box = QFrame()
        self.storage_box.setObjectName("SettingsGroup")
        sb_lay = QVBoxLayout(self.storage_box)
        sb_lay.setContentsMargins(12, 8, 12, 8)
        sb_lay.setSpacing(4)

        sb_title = QLabel("PERSISTENT PROFILE")
        sb_title.setObjectName("SectionHeader")
        self.path_label = QLabel(str(self._settings_path))
        self.path_label.setWordWrap(True)
        self.path_label.setObjectName("MutedText")
        self.path_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        sb_lay.addWidget(sb_title)
        sb_lay.addWidget(self.path_label)
        root.addWidget(self.storage_box)

        root.addStretch(1)

        # Reset buttons row
        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        self.reset_hotkeys_btn = IOSPillButton("Reset Hotkeys", variant="neutral", height=34, radius=10)
        self.reset_hotkeys_btn.setToolTip("Restore F6 / F7 / Esc defaults")
        self.reset_hotkeys_btn.clicked.connect(self.reset_hotkeys_requested.emit)

        self.reset_all_btn = IOSPillButton("Reset All", variant="ghost", height=34, radius=10)
        self.reset_all_btn.setToolTip("Restore all hotkeys, theme, speed, and capture toggles to default")
        self.reset_all_btn.clicked.connect(self.reset_all_requested.emit)

        btn_row.addWidget(self.reset_hotkeys_btn, 1)
        btn_row.addWidget(self.reset_all_btn)
        root.addLayout(btn_row)

    def _make_hotkey_row(self, title: str, hint: str, control: QWidget) -> QWidget:
        row = QWidget()
        lay = QHBoxLayout(row)
        lay.setContentsMargins(0, 2, 0, 2)
        lay.setSpacing(10)

        col = QVBoxLayout()
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(1)
        t_lbl = QLabel(title)
        t_lbl.setObjectName("RowTitle")
        t_lbl.setMinimumHeight(18)
        h_lbl = QLabel(hint)
        h_lbl.setObjectName("RowHint")
        h_lbl.setMinimumHeight(16)
        col.addWidget(t_lbl)
        col.addWidget(h_lbl)

        lay.addLayout(col, 1)
        lay.addWidget(control, 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        return row

    def apply_theme(self, theme: ThemePalette) -> None:
        super().apply_theme(theme)
        self._theme = theme

        group_css = (
            f"QFrame#SettingsGroup {{ background-color: {theme.well_bg}; "
            f"border: 1px solid {theme.border_subtle}; border-radius: 12px; }}"
        )
        self.hotkey_group.setStyleSheet(group_css)
        self.capture_group.setStyleSheet(group_css)
        self.storage_box.setStyleSheet(group_css)
        for divider in (self._div1, self._div2, *self._capture_dividers):
            divider.setStyleSheet(f"background-color: {theme.border};")
        for switch in self._switches:
            switch.apply_theme(theme)

        self.saved_pill.setStyleSheet(
            f"background-color: rgba(35, 165, 90, 0.18); color: {theme.green}; "
            f"border-radius: 8px; padding: 2px 8px; font-size: 9px; font-weight: 700;"
        )

        for btn in self._buttons.values():
            btn.apply_theme(theme)
        self.reset_hotkeys_btn.apply_theme(theme)
        self.reset_all_btn.apply_theme(theme)

    def sync_from_settings(self, settings: AppSettings) -> None:
        self.rec_btn.set_binding(settings.hotkey_record)
        self.play_btn.set_binding(settings.hotkey_play)
        self.stop_btn.set_binding(settings.hotkey_emergency_stop)

    def cancel_active_capture(self) -> None:
        for btn in self._buttons.values():
            if btn.is_capturing():
                btn.cancel_capture()

    def show_warning(self, message: str) -> None:
        color = self._theme.amber if self._theme else "#F0B232"
        self.feedback_label.setStyleSheet(f"color: {color}; font-size: 11px; font-weight: 600;")
        self.feedback_label.setText(message)

    def show_info(self, message: str) -> None:
        self.feedback_label.setStyleSheet("")
        self.feedback_label.setObjectName("MutedText")
        self.feedback_label.setText(message)

    def _on_capture_changed(self, active_key: str, active: bool) -> None:
        if active:
            for k, btn in self._buttons.items():
                if k != active_key and btn.is_capturing():
                    btn.cancel_capture()
            self.show_info("Listening for key press... Click the pill again or click away to cancel.")
        any_active = any(b.is_capturing() for b in self._buttons.values())
        self.capture_state_changed.emit(any_active)

    def _on_binding_captured(self, action_key: str, new_spec: str) -> None:
        # Prevent two actions from claiming the exact same binding
        for other_key, btn in self._buttons.items():
            if other_key != action_key and btn.binding().lower() == new_spec.lower():
                self.show_warning(f"'{new_spec}' is already assigned to another action. Pick a different key.")
                return

        self._buttons[action_key].set_binding(new_spec)
        self.show_info(f"Bound to '{new_spec}' and saved automatically.")
        self.hotkey_changed.emit(action_key, new_spec)
