"""Layout and wiring tests for the main window (offscreen Qt, no global hotkeys)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from pynput import keyboard  # noqa: E402
from PySide6.QtCore import QEvent, Qt  # noqa: E402
from PySide6.QtGui import QKeyEvent  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from macrocorder.core import hotkeys as hotkeys_mod  # noqa: E402
from macrocorder.core.hotkeys import GlobalHotkeyManager, pynput_key_to_token, vk_to_key_token  # noqa: E402
from macrocorder.core.settings import SettingsStore  # noqa: E402
from macrocorder.ui import main_window as mw  # noqa: E402
from macrocorder.ui.settings_panel import qt_key_event_to_hotkey  # noqa: E402


@pytest.fixture(scope="module")
def app() -> QApplication:
    return QApplication.instance() or QApplication([])


@pytest.fixture
def window(app: QApplication, tmp_path: Path):
    win = mw.MacrocorderWindow(tmp_path / "macros", enable_global_hotkeys=False, settings_path=tmp_path / "settings.json")
    win.show()
    app.processEvents()
    yield win
    win.close()
    win.deleteLater()
    app.processEvents()


SWITCH_SETTINGS = {
    "sw_mouse_move": "record_mouse_move",
    "sw_clicks_scroll": "record_clicks_scroll",
    "sw_keyboard": "record_keyboard",
    "sw_dynamic_island": "dynamic_island_hud",
}


@pytest.mark.parametrize("switch_name, setting", SWITCH_SETTINGS.items())
def test_capture_switches_live_in_settings_panel_and_persist(window, tmp_path: Path, switch_name: str, setting: str) -> None:
    switch = getattr(window, switch_name)
    assert switch is getattr(window.settings_panel, switch_name)
    assert window.settings_panel.capture_group.isAncestorOf(switch)

    switch.setChecked(False, animate=False)
    saved = SettingsStore(tmp_path / "settings.json").load()
    assert {name: getattr(saved, name) for name in SWITCH_SETTINGS.values()} == {
        name: name != setting for name in SWITCH_SETTINGS.values()
    }

    window._reset_all_settings()
    assert switch.isChecked()


def test_mode_card_updates_without_height_jump(app: QApplication, window) -> None:
    heights = set()
    for idx in (0, 1, 2, 0):
        window.mode_segment.setCurrentIndex(idx, animate=False)
        app.processEvents()
        is_ghost = mw.PLAYBACK_MODES[idx] == mw.PlaybackMode.BACKGROUND
        assert window.mode_badge_lbl.text() == mw.PLAYBACK_MODE_BADGES[idx]
        assert window.target_hdr_lbl.text() == mw.PLAYBACK_MODE_HEADERS[idx]
        assert window.pick_window_btn.isVisible() == is_ghost
        assert window.target_window_lbl.isVisible() == is_ghost
        assert window.mode_hint_lbl.isVisible() != is_ghost
        if is_ghost:
            assert window.target_window_lbl.text() == mw.NO_TARGET_TEXT
        else:
            assert window.mode_hint_lbl.text() == mw.PLAYBACK_MODE_HINTS[idx]
        heights.add((window.options_card.height(), window.options_card.minimumSizeHint().height(), window.mode_well.height()))
    assert len(heights) == 1


@pytest.mark.parametrize("size", [(900, 750), (870, 730)])
def test_columns_flush_and_content_fits(app: QApplication, window, size: tuple[int, int]) -> None:
    # pytest temp paths are much longer than the real profile path and would wrap to extra lines
    window.settings_panel.path_label.setText(r"C:\Users\username\AppData\Roaming\Macrocorder\settings.json")
    window.resize(*size)
    for loop_idx in range(3):
        window.loop_segment.setCurrentIndex(loop_idx, animate=False)
        for mode_idx in range(3):
            window.mode_segment.setCurrentIndex(mode_idx, animate=False)
            app.processEvents()
            # The layout must not force a bigger window (1px tolerance: fractional display scaling)
            assert window.width() == pytest.approx(size[0], abs=1)
            assert window.height() == pytest.approx(size[1], abs=1)
            assert window.layout().minimumSize().height() <= 730
            for card in (window.transport_card, window.speed_loop_card, window.options_card):
                assert card.height() >= card.minimumSizeHint().height()
            assert window.right_stack.height() >= window.settings_panel.minimumSizeHint().height()
            left = window.options_card.mapTo(window, window.options_card.rect().bottomLeft()).y()
            right = window.right_stack.mapTo(window, window.right_stack.rect().bottomLeft()).y()
            assert left == right
    assert window.jitter_ms_box.height() == window.jitter_px_box.height()
    assert abs(window.jitter_ms_box.width() - window.jitter_px_box.width()) <= 1


def test_jitter_values_persist(window, tmp_path: Path) -> None:
    window.sw_jitter.setChecked(True, animate=False)
    window.jitter_ms_spin.setValue(1000)
    window.jitter_px_spin.setValue(50)
    saved = SettingsStore(tmp_path / "settings.json").load()
    assert (saved.jitter_enabled, saved.jitter_time_ms, saved.jitter_pos_px) == (True, 1000, 50)


# ---------------------------------------------------------------------------
# Hotkey capture (Qt) and the global listener (pynput) agree on every key
# ---------------------------------------------------------------------------
def _qt_key(key: int, vk: int, text: str = "", mods=Qt.KeyboardModifier.NoModifier) -> QKeyEvent:
    return QKeyEvent(QEvent.Type.KeyPress, key, mods, 0, vk, 0, text)


OEM_TOKENS = {
    0xC0: "`", 0xDF: "`", 0xBA: ";", 0xBB: "=", 0xBC: ",", 0xBD: "-", 0xBE: ".", 0xBF: "/",
    0xDB: "[", 0xDC: "\\", 0xDD: "]", 0xDE: "'",
}  # fmt: skip


@pytest.mark.parametrize("vk, token", [*OEM_TOKENS.items(), *((0x60 + i, str(i)) for i in range(10))])
def test_captured_key_matches_the_global_listener(vk: int, token: str) -> None:
    assert vk_to_key_token(vk) == token
    assert pynput_key_to_token(keyboard.KeyCode(vk=vk)) == token
    # Neither the layout's character nor Shift's may change the token
    for key, text in ((0, ""), (int(Qt.Key.Key_AsciiTilde), "~"), (int(Qt.Key.Key_unknown), "x")):
        assert qt_key_event_to_hotkey(_qt_key(key, vk, text)) == token
    captured = qt_key_event_to_hotkey(_qt_key(0, vk, "~", Qt.KeyboardModifier.ShiftModifier))
    assert captured == f"Shift+{token}"

    fired = []
    manager = GlobalHotkeyManager(lambda: None, lambda: fired.append(1), lambda: None, play_hotkey=captured)
    manager._handle_press(keyboard.Key.shift)
    manager._handle_press(keyboard.KeyCode(vk=vk))
    assert fired == [1]


def test_vk_tokens_of_letters_function_keys_and_fallbacks() -> None:
    assert [vk_to_key_token(v) for v in (0x30, 0x39, 0x41, 0x5A, 0x70, 0x87)] == ["0", "9", "A", "Z", "F1", "F24"]
    assert vk_to_key_token(None) is vk_to_key_token(0) is vk_to_key_token(0xE2) is None
    # Saved hotkeys on keys without a fixed token still match by character
    assert pynput_key_to_token(keyboard.KeyCode(vk=0x6E, char=".")) == "."
    assert pynput_key_to_token(keyboard.KeyCode(vk=0x6A, char="*")) == "*"
    assert qt_key_event_to_hotkey(_qt_key(int(Qt.Key.Key_Asterisk), 0x6A, "*")) == "*"
    # Events without a native key code, and modifiers alone
    assert qt_key_event_to_hotkey(_qt_key(int(Qt.Key.Key_R), 0)) == "R"
    assert qt_key_event_to_hotkey(_qt_key(int(Qt.Key.Key_Shift), 0xA0)) is None
    assert qt_key_event_to_hotkey(_qt_key(int(Qt.Key.Key_Escape), 0x1B)) == "Esc"


@pytest.mark.parametrize(
    "key, vk, text",
    [
        (int(Qt.Key.Key_unknown), 0, ""),
        (int(Qt.Key.Key_unknown), 0, "x"),
        (0, 0, "é"),
        (int(Qt.Key.Key_Dead_Acute), 0, "´"),
        (int(Qt.Key.Key_Dead_Circumflex), 0xE2, "^"),
        (int(Qt.Key.Key_Kanji), 0x19, ""),
        (int(Qt.Key.Key_unknown), 0xE5, "あ"),  # VK_PROCESSKEY: an IME handles the key
        (int(Qt.Key.Key_unknown), 0xE7, "é"),  # VK_PACKET: a character without a key
    ],
)
def test_unmapped_keys_are_not_captured(app, window, key: int, vk: int, text: str) -> None:
    event = _qt_key(key, vk, text, Qt.KeyboardModifier.ShiftModifier)
    assert qt_key_event_to_hotkey(event) is None
    button = window.settings_panel.play_btn
    before = button.binding()
    button._start_capture()
    button.keyPressEvent(event)
    assert button.is_capturing() and button.binding() == before  # still waits for a usable key
    button.cancel_capture()


def test_hotkey_tooltip_mentions_the_numpad(window) -> None:
    for button in window.settings_panel._buttons.values():
        assert "numpad" in button.toolTip()


def test_holding_a_hotkey_is_one_press(monkeypatch) -> None:
    clock = [100.0]
    monkeypatch.setattr(hotkeys_mod.time, "perf_counter", lambda: clock[0])
    fired: list[str] = []
    manager = GlobalHotkeyManager(
        lambda: fired.append("record"), lambda: fired.append("play"), lambda: fired.append("stop"), play_hotkey="`"
    )
    key = keyboard.KeyCode(vk=0xC0)
    for step in (0.0, 0.5, 0.3, 0.3, 0.3):  # initial delay, then repeats slower than the debounce
        clock[0] += step
        manager._handle_press(key)
    assert fired == ["play"]
    manager._handle_release(key)
    clock[0] += 0.3
    manager._handle_press(key)
    assert fired == ["play"] * 2
    clock[0] += 5.0  # the release was missed, e.g. on the lock screen
    manager._handle_press(key)
    assert fired == ["play"] * 3
    for _ in range(2):  # the kill switch is never held back
        clock[0] += 0.3
        manager._handle_press(keyboard.Key.esc)
    assert fired[3:] == ["stop"] * 2
