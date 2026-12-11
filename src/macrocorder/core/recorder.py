"""Global mouse and keyboard recorder built on pynput with smart filtering."""

from __future__ import annotations

import math
import threading
import time
from typing import Callable

from pynput import keyboard, mouse

from macrocorder.core.hotkeys import MODIFIER_ORDER, HotkeyBinding, parse_hotkey, pynput_key_to_token
from macrocorder.core.models import EventType, MacroEvent, MacroRecording, RecordConfig

DEFAULT_RESERVED_HOTKEYS = ("F6", "F7", "Esc")


def _button_to_name(button: mouse.Button) -> str:
    name = getattr(button, "name", None)
    if name:
        return str(name).lower()
    raw = str(button).lower()
    if "." in raw:
        return raw.rsplit(".", 1)[-1]
    return "left"


def _extract_key_info(key: keyboard.Key | keyboard.KeyCode | None) -> tuple[str, int | None, str | None]:
    """Return (display_name, win32_vk, printable_char) from a pynput key object."""
    if key is None:
        return ("unknown", None, None)

    if isinstance(key, keyboard.Key):
        name = key.name or str(key)
        vk = getattr(getattr(key, "value", None), "vk", None)
        return (name, int(vk) if vk is not None else None, None)

    # keyboard.KeyCode
    vk = getattr(key, "vk", None)
    char = getattr(key, "char", None)

    if char and char.isprintable() and not char.isspace():
        name = char.upper() if len(char) == 1 and char.isalpha() else char
    elif vk is not None:
        if 0x30 <= vk <= 0x39 or 0x41 <= vk <= 0x5A:
            name = chr(vk)
        else:
            name = f"VK_{vk:02X}"
    else:
        name = str(key)

    return (name, int(vk) if vk is not None else None, char if char and char.isprintable() else None)


class MacroRecorder:
    """Captures mouse movements, clicks, scrolls, and keyboard taps with precise timestamps."""

    def __init__(
        self,
        on_event: Callable[[MacroEvent], None] | None = None,
        on_state_change: Callable[[bool], None] | None = None,
        exclude_point_check: Callable[[int, int], bool] | None = None,
    ) -> None:
        self._on_event = on_event
        self._on_state_change = on_state_change
        self._exclude_point_check = exclude_point_check

        self._lock = threading.Lock()
        self._recording = False
        self._start_time = 0.0
        self._events: list[MacroEvent] = []
        self._config = RecordConfig()

        self._last_move_time = 0.0
        self._last_move_pos: tuple[int, int] | None = None

        self._mouse_listener: mouse.Listener | None = None
        self._key_listener: keyboard.Listener | None = None
        self._pressed_modifiers: set[str] = set()
        self._reserved_bindings: list[HotkeyBinding] = [
            b for b in (parse_hotkey(s) for s in DEFAULT_RESERVED_HOTKEYS) if b is not None
        ]

    def set_reserved_hotkeys(self, specs: list[str] | tuple[str, ...]) -> None:
        """Update dynamic hotkey bindings that should never be recorded as macro keystrokes."""
        parsed = [b for b in (parse_hotkey(s) for s in specs) if b is not None]
        with self._lock:
            self._reserved_bindings = parsed

    def _matches_reserved(self, key: keyboard.Key | keyboard.KeyCode | None, is_press: bool) -> bool:
        token = pynput_key_to_token(key)
        if token is None:
            return False
        with self._lock:
            if token in MODIFIER_ORDER:
                if is_press:
                    self._pressed_modifiers.add(token)
                else:
                    self._pressed_modifiers.discard(token)
                return False
            active_mods = frozenset(self._pressed_modifiers)
            for binding in self._reserved_bindings:
                if binding.matches(active_mods, token):
                    return True
                # Also suppress key-up of a reserved single/combo primary key when its hotkey fired
                if not is_press and binding.key.lower() == token.lower() and (
                    not binding.modifiers or binding.modifiers.issubset(active_mods)
                ):
                    return True
            return False

    @property
    def is_recording(self) -> bool:
        with self._lock:
            return self._recording

    @property
    def elapsed_seconds(self) -> float:
        with self._lock:
            if not self._recording:
                return 0.0
            return max(0.0, time.perf_counter() - self._start_time)

    def start(self, config: RecordConfig | None = None) -> None:
        with self._lock:
            if self._recording:
                return
            self._config = config or RecordConfig()
            self._events = []
            self._start_time = time.perf_counter()
            self._last_move_time = 0.0
            self._last_move_pos = None
            self._pressed_modifiers.clear()
            self._recording = True

        self._mouse_listener = mouse.Listener(
            on_move=self._handle_move,
            on_click=self._handle_click,
            on_scroll=self._handle_scroll,
        )
        self._key_listener = keyboard.Listener(
            on_press=self._handle_key_press,
            on_release=self._handle_key_release,
        )
        self._mouse_listener.start()
        self._key_listener.start()

        if self._on_state_change:
            self._on_state_change(True)

    def stop(self, name: str = "New Recording") -> MacroRecording:
        mouse_l: mouse.Listener | None = None
        key_l: keyboard.Listener | None = None

        with self._lock:
            if not self._recording:
                return MacroRecording(name=name, events=list(self._events))
            self._recording = False
            mouse_l = self._mouse_listener
            key_l = self._key_listener
            self._mouse_listener = None
            self._key_listener = None
            events_copy = list(self._events)

        if mouse_l is not None:
            mouse_l.stop()
        if key_l is not None:
            key_l.stop()

        if self._on_state_change:
            self._on_state_change(False)

        # Normalize timestamps so the first captured event starts at t=0.0 if any exist
        if events_copy:
            first_t = events_copy[0].timestamp
            if first_t > 0.0:
                for ev in events_copy:
                    ev.timestamp = max(0.0, ev.timestamp - first_t)

        return MacroRecording(name=name, events=events_copy)

    def _record_event(self, event: MacroEvent) -> None:
        with self._lock:
            if not self._recording:
                return
            self._events.append(event)
        if self._on_event:
            self._on_event(event)

    def _is_excluded(self, x: int, y: int) -> bool:
        if self._exclude_point_check is None:
            return False
        try:
            return bool(self._exclude_point_check(x, y))
        except Exception:
            return False

    def _handle_move(self, x: int, y: int) -> None:
        with self._lock:
            if not self._recording or not self._config.record_mouse_move:
                return
            now = time.perf_counter()
            min_interval = self._config.move_sample_ms / 1000.0
            if (now - self._last_move_time) < min_interval:
                return
            if self._last_move_pos is not None:
                dist = math.hypot(x - self._last_move_pos[0], y - self._last_move_pos[1])
                if dist < self._config.move_min_distance:
                    return
            self._last_move_time = now
            self._last_move_pos = (int(x), int(y))
            ts = now - self._start_time

        if self._is_excluded(int(x), int(y)):
            return

        self._record_event(
            MacroEvent(timestamp=ts, event_type=EventType.MOUSE_MOVE, x=int(x), y=int(y))
        )

    def _handle_click(self, x: int, y: int, button: mouse.Button, pressed: bool) -> None:
        with self._lock:
            if not self._recording or not self._config.record_mouse_clicks:
                return
            ts = time.perf_counter() - self._start_time

        if self._is_excluded(int(x), int(y)):
            return

        self._record_event(
            MacroEvent(
                timestamp=ts,
                event_type=EventType.MOUSE_DOWN if pressed else EventType.MOUSE_UP,
                x=int(x),
                y=int(y),
                button=_button_to_name(button),
            )
        )

    def _handle_scroll(self, x: int, y: int, dx: int, dy: int) -> None:
        with self._lock:
            if not self._recording or not self._config.record_mouse_scroll:
                return
            ts = time.perf_counter() - self._start_time

        if self._is_excluded(int(x), int(y)):
            return

        self._record_event(
            MacroEvent(
                timestamp=ts,
                event_type=EventType.MOUSE_SCROLL,
                x=int(x),
                y=int(y),
                dx=int(dx),
                dy=int(dy),
            )
        )

    def _handle_key_press(self, key: keyboard.Key | keyboard.KeyCode | None) -> None:
        with self._lock:
            if not self._recording or not self._config.record_keyboard:
                return
            ts = time.perf_counter() - self._start_time

        if self._matches_reserved(key, is_press=True):
            return

        name, vk, char = _extract_key_info(key)

        self._record_event(
            MacroEvent(
                timestamp=ts,
                event_type=EventType.KEY_DOWN,
                key=name,
                vk=vk,
                char=char,
            )
        )

    def _handle_key_release(self, key: keyboard.Key | keyboard.KeyCode | None) -> None:
        with self._lock:
            if not self._recording or not self._config.record_keyboard:
                return
            ts = time.perf_counter() - self._start_time

        if self._matches_reserved(key, is_press=False):
            return

        name, vk, char = _extract_key_info(key)

        self._record_event(
            MacroEvent(
                timestamp=ts,
                event_type=EventType.KEY_UP,
                key=name,
                vk=vk,
                char=char,
            )
        )
