"""Customizable global Windows hotkeys supporting single keys and modifier combos."""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from typing import Callable

from pynput import keyboard


MODIFIER_ORDER = ("Ctrl", "Shift", "Alt")

_MODIFIER_ALIASES: dict[str, str] = {
    "ctrl": "Ctrl",
    "ctrl_l": "Ctrl",
    "ctrl_r": "Ctrl",
    "control": "Ctrl",
    "shift": "Shift",
    "shift_l": "Shift",
    "shift_r": "Shift",
    "alt": "Alt",
    "alt_l": "Alt",
    "alt_r": "Alt",
    "alt_gr": "Alt",
}

_SPECIAL_KEY_CANONICAL: dict[str, str] = {
    "esc": "Esc",
    "escape": "Esc",
    "space": "Space",
    "tab": "Tab",
    "enter": "Enter",
    "return": "Enter",
    "backspace": "Backspace",
    "insert": "Insert",
    "delete": "Delete",
    "home": "Home",
    "end": "End",
    "page_up": "PageUp",
    "pageup": "PageUp",
    "page_down": "PageDown",
    "pagedown": "PageDown",
    "pause": "Pause",
    "up": "Up",
    "down": "Down",
    "left": "Left",
    "right": "Right",
    "caps_lock": "CapsLock",
    "capslock": "CapsLock",
    "num_lock": "NumLock",
    "scroll_lock": "ScrollLock",
    "print_screen": "PrintScreen",
    **{f"f{i}": f"F{i}" for i in range(1, 25)},
}

# Windows OEM virtual-key codes for punctuation keys
_OEM_VK_TO_NAME: dict[int, str] = {
    0xBA: ";",
    0xBB: "=",
    0xBC: ",",
    0xBD: "-",
    0xBE: ".",
    0xBF: "/",
    0xC0: "`",
    0xDB: "[",
    0xDC: "\\",
    0xDD: "]",
    0xDE: "'",
    0xDF: "`",  # VK_OEM_8: the backtick key on UK layouts
    # Numpad operators. Not here: "+" (separates combos) and the decimal key (differs per layout)
    0x6A: "*",
    0x6D: "-",
    0x6F: "/",
}


def vk_to_key_token(vk: int | None) -> str | None:
    """Hotkey token of a Windows virtual-key code, or None for keys without a fixed token.

    Shared by hotkey capture (Qt) and the global listener (pynput), so a captured key always
    matches at runtime, whatever character the keyboard layout or Shift gives it. Numpad digits
    share the tokens of the digit row.
    """
    if not vk:
        return None
    if 0x30 <= vk <= 0x39 or 0x41 <= vk <= 0x5A:
        return chr(vk)
    if 0x60 <= vk <= 0x69:
        return chr(vk - 0x30)
    if 0x70 <= vk <= 0x87:
        return f"F{vk - 0x6F}"
    return _OEM_VK_TO_NAME.get(vk)


# Windows repeats a held key after at most 1 s; a later press means that the release was missed
KEY_REPEAT_MAX_SEC = 1.2


@dataclass(frozen=True, slots=True)
class HotkeyBinding:
    """Normalized hotkey combination such as 'F6' or 'Ctrl+Shift+R'."""

    modifiers: frozenset[str]
    key: str

    def display(self) -> str:
        ordered_mods = [m for m in MODIFIER_ORDER if m in self.modifiers]
        return "+".join([*ordered_mods, self.key])

    def matches(self, active_modifiers: frozenset[str], key_name: str) -> bool:
        return self.key.lower() == key_name.lower() and self.modifiers == active_modifiers


def normalize_key_token(token: str) -> str | None:
    cleaned = token.strip()
    if not cleaned:
        return None
    low = cleaned.lower()
    if low in _MODIFIER_ALIASES:
        return _MODIFIER_ALIASES[low]
    if low in _SPECIAL_KEY_CANONICAL:
        return _SPECIAL_KEY_CANONICAL[low]
    if len(cleaned) == 1 and cleaned.isprintable():
        return cleaned.upper()
    return cleaned


def parse_hotkey(spec: str) -> HotkeyBinding | None:
    """Parse a string like 'Ctrl+Shift+F6' or 'Esc' into a normalized HotkeyBinding."""
    if not spec or not spec.strip():
        return None
    parts = [p.strip() for p in spec.split("+") if p.strip()]
    if not parts:
        return None

    mods: set[str] = set()
    main_key: str | None = None

    for part in parts:
        tok = normalize_key_token(part)
        if tok is None:
            continue
        if tok in MODIFIER_ORDER:
            mods.add(tok)
        else:
            main_key = tok

    if main_key is None:
        return None
    return HotkeyBinding(modifiers=frozenset(mods), key=main_key)


def canonicalize_hotkey(spec: str) -> str | None:
    binding = parse_hotkey(spec)
    return binding.display() if binding is not None else None


def pynput_key_to_token(key: keyboard.Key | keyboard.KeyCode | None) -> str | None:
    """Convert a pynput key event into a canonical modifier or key token."""
    if key is None:
        return None

    if isinstance(key, keyboard.Key):
        name = (key.name or "").lower()
        if name in _MODIFIER_ALIASES:
            return _MODIFIER_ALIASES[name]
        if name in _SPECIAL_KEY_CANONICAL:
            return _SPECIAL_KEY_CANONICAL[name]
        return normalize_key_token(name)

    # KeyCode: prioritize Windows VK so Ctrl+A / Ctrl+R resolve to 'A' / 'R' instead of control chars
    token = vk_to_key_token(getattr(key, "vk", None))
    if token is not None:
        return token

    char = getattr(key, "char", None)
    if char and len(char) == 1 and char.isprintable() and not char.isspace():
        return char.upper()
    return None


class GlobalHotkeyManager:
    """Listens globally for customizable transport hotkeys even when unfocused."""

    def __init__(
        self,
        on_toggle_record: Callable[[], None],
        on_toggle_play: Callable[[], None],
        on_emergency_stop: Callable[[], None],
        record_hotkey: str = "F6",
        play_hotkey: str = "F7",
        emergency_stop_hotkey: str = "Esc",
        debounce_sec: float = 0.25,
    ) -> None:
        self._on_toggle_record = on_toggle_record
        self._on_toggle_play = on_toggle_play
        self._on_emergency_stop = on_emergency_stop
        self._debounce_sec = debounce_sec

        self._lock = threading.Lock()
        self._suspended = False
        self._pressed_modifiers: set[str] = set()
        self._last_fire: dict[str, float] = {}
        self._held_since: dict[str, float] = {}  # held key -> time of its last press or repeat
        self._listener: keyboard.Listener | None = None

        self._record_binding: HotkeyBinding | None = parse_hotkey(record_hotkey)
        self._play_binding: HotkeyBinding | None = parse_hotkey(play_hotkey)
        self._stop_binding: HotkeyBinding | None = parse_hotkey(emergency_stop_hotkey)

    def update_bindings(self, record: str, play: str, emergency_stop: str) -> None:
        with self._lock:
            self._record_binding = parse_hotkey(record)
            self._play_binding = parse_hotkey(play)
            self._stop_binding = parse_hotkey(emergency_stop)

    def set_suspended(self, suspended: bool) -> None:
        """Temporarily suspend firing while the user is capturing a new keybind."""
        with self._lock:
            self._suspended = suspended
            if suspended:
                self._pressed_modifiers.clear()

    def start(self) -> None:
        if self._listener is not None:
            return
        self._listener = keyboard.Listener(
            on_press=self._handle_press,
            on_release=self._handle_release,
        )
        self._listener.start()

    def stop(self) -> None:
        if self._listener is not None:
            self._listener.stop()
            self._listener = None
        with self._lock:
            self._pressed_modifiers.clear()
            self._held_since.clear()

    def _can_fire(self, tag: str) -> bool:
        now = time.perf_counter()
        prev = self._last_fire.get(tag, 0.0)
        if now - prev < self._debounce_sec:
            return False
        self._last_fire[tag] = now
        return True

    def _is_repeat(self, token: str) -> bool:
        now = time.perf_counter()
        prev = self._held_since.get(token)
        self._held_since[token] = now
        return prev is not None and now - prev < KEY_REPEAT_MAX_SEC

    def _handle_press(self, key: keyboard.Key | keyboard.KeyCode | None) -> None:
        token = pynput_key_to_token(key)
        if token is None:
            return

        action: Callable[[], None] | None = None
        with self._lock:
            if token in MODIFIER_ORDER:
                self._pressed_modifiers.add(token)
                return
            # Holding a key is one press: a repeat must not toggle or confirm anything
            repeat = self._is_repeat(token)
            if self._suspended:
                return

            active_mods = frozenset(self._pressed_modifiers)
            if self._stop_binding and self._stop_binding.matches(active_mods, token):
                if self._can_fire("stop"):
                    action = self._on_emergency_stop
            elif repeat:
                return
            elif self._record_binding and self._record_binding.matches(active_mods, token):
                if self._can_fire("record"):
                    action = self._on_toggle_record
            elif self._play_binding and self._play_binding.matches(active_mods, token):
                if self._can_fire("play"):
                    action = self._on_toggle_play

        if action is not None:
            action()

    def _handle_release(self, key: keyboard.Key | keyboard.KeyCode | None) -> None:
        token = pynput_key_to_token(key)
        if token is None:
            return
        with self._lock:
            if token in MODIFIER_ORDER:
                self._pressed_modifiers.discard(token)
            else:
                self._held_since.pop(token, None)
