"""Persistent user settings stored atomically in Windows AppData (or custom path)."""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any


DEFAULT_RECORD_HOTKEY = "F6"
DEFAULT_PLAY_HOTKEY = "F7"
DEFAULT_STOP_HOTKEY = "Esc"

PLAYBACK_MODE_VALUES = ("standard", "background", "snap_back")


_TRUE_STRINGS = frozenset({"1", "true", "yes", "on"})
_FALSE_STRINGS = frozenset({"0", "false", "no", "off", ""})


def _parse_bool(value: Any, default: bool) -> bool:
    """Parse a JSON value as a bool: real bools/ints as-is, "false"/"0"/"no"/"off" are False."""
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in _TRUE_STRINGS:
            return True
        if lowered in _FALSE_STRINGS:
            return False
    return default


def default_settings_path() -> Path:
    """Return a durable Windows AppData path so settings survive rebuilds and restarts."""
    appdata = os.environ.get("APPDATA")
    if appdata:
        return Path(appdata) / "Macrocorder" / "settings.json"
    return Path.home() / ".macrocorder" / "settings.json"


@dataclass
class AppSettings:
    """All user preferences persisted across restarts until explicitly changed or reset."""

    # Global transport hotkeys
    hotkey_record: str = DEFAULT_RECORD_HOTKEY
    hotkey_play: str = DEFAULT_PLAY_HOTKEY
    hotkey_emergency_stop: str = DEFAULT_STOP_HOTKEY

    # UI & Behavior preferences
    theme: str = "dark"
    always_on_top: bool = False
    dynamic_island_hud: bool = True

    # Capture toggles
    record_mouse_move: bool = True
    record_clicks_scroll: bool = True
    record_keyboard: bool = True

    # Playback defaults
    speed: float = 1.0
    loop_mode: str = "once"
    loop_count: int = 5
    loop_delay_ms: int = 250

    # Multitasking playback mode & humanizer jitter
    playback_mode: str = "standard"
    jitter_enabled: bool = False
    jitter_time_ms: int = 25
    jitter_pos_px: int = 3
    ghost_shield: bool = True  # block stray clicks on Ghost BG targets (settings.json only)
    follow_host: bool = False  # loaded from old files only: Follow Host is never saved, see to_dict()

    def reset_hotkeys(self) -> None:
        self.hotkey_record = DEFAULT_RECORD_HOTKEY
        self.hotkey_play = DEFAULT_PLAY_HOTKEY
        self.hotkey_emergency_stop = DEFAULT_STOP_HOTKEY

    def to_dict(self) -> dict[str, Any]:
        # Follow Host turns the record / play hotkeys off, so it must not silently outlive a session
        return {**asdict(self), "follow_host": False}

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> AppSettings:
        defaults = cls()
        mode = str(raw.get("playback_mode") or defaults.playback_mode)
        return cls(
            hotkey_record=str(raw.get("hotkey_record") or defaults.hotkey_record),
            hotkey_play=str(raw.get("hotkey_play") or defaults.hotkey_play),
            hotkey_emergency_stop=str(raw.get("hotkey_emergency_stop") or defaults.hotkey_emergency_stop),
            theme=str(raw.get("theme") or defaults.theme),
            always_on_top=bool(raw.get("always_on_top", defaults.always_on_top)),
            dynamic_island_hud=bool(raw.get("dynamic_island_hud", defaults.dynamic_island_hud)),
            record_mouse_move=bool(raw.get("record_mouse_move", defaults.record_mouse_move)),
            record_clicks_scroll=bool(raw.get("record_clicks_scroll", defaults.record_clicks_scroll)),
            record_keyboard=bool(raw.get("record_keyboard", defaults.record_keyboard)),
            speed=max(0.2, min(10.0, float(raw.get("speed", defaults.speed)))),
            loop_mode=str(raw.get("loop_mode") or defaults.loop_mode),
            loop_count=max(2, min(9999, int(raw.get("loop_count", defaults.loop_count)))),
            loop_delay_ms=max(0, min(30000, int(raw.get("loop_delay_ms", defaults.loop_delay_ms)))),
            playback_mode=mode if mode in PLAYBACK_MODE_VALUES else defaults.playback_mode,
            jitter_enabled=_parse_bool(raw.get("jitter_enabled"), defaults.jitter_enabled),
            jitter_time_ms=max(0, min(1000, int(raw.get("jitter_time_ms", defaults.jitter_time_ms)))),
            jitter_pos_px=max(0, min(50, int(raw.get("jitter_pos_px", defaults.jitter_pos_px)))),
            ghost_shield=_parse_bool(raw.get("ghost_shield"), defaults.ghost_shield),
            follow_host=_parse_bool(raw.get("follow_host"), defaults.follow_host),
        )


class SettingsStore:
    """Loads and atomically persists AppSettings to disk."""

    def __init__(self, path: Path | str | None = None) -> None:
        self.path = Path(path) if path is not None else default_settings_path()

    def load(self) -> AppSettings:
        if not self.path.exists():
            return AppSettings()
        try:
            with self.path.open("r", encoding="utf-8") as fh:
                data = json.load(fh)
            if isinstance(data, dict):
                return AppSettings.from_dict(data)
        except Exception:
            pass
        return AppSettings()

    def save(self, settings: AppSettings) -> Path:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = self.path.with_suffix(".json.tmp")
        with tmp_path.open("w", encoding="utf-8") as fh:
            json.dump(settings.to_dict(), fh, indent=2)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, self.path)
        return self.path
