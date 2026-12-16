"""Data models for Macrocorder recordings, events, and configuration."""

from __future__ import annotations

import math
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from enum import Enum
from typing import Any


def _parse_rel_coords(raw: dict[str, Any]) -> tuple[float | None, float | None]:
    """Read the optional "rx"/"ry" pair; anything missing or malformed yields (None, None)."""
    try:
        u, v = float(raw["rx"]), float(raw["ry"])
    except (KeyError, TypeError, ValueError):
        return (None, None)
    if not (math.isfinite(u) and math.isfinite(v)):
        return (None, None)
    return (max(0.0, min(1.0, u)), max(0.0, min(1.0, v)))


class EventType(str, Enum):
    MOUSE_MOVE = "mouse_move"
    MOUSE_DOWN = "mouse_down"
    MOUSE_UP = "mouse_up"
    MOUSE_SCROLL = "mouse_scroll"
    KEY_DOWN = "key_down"
    KEY_UP = "key_up"


class LoopMode(str, Enum):
    ONCE = "once"
    COUNT = "count"
    INFINITE = "infinite"


class PlaybackMode(str, Enum):
    """How replayed mouse input reaches the target application."""

    STANDARD = "standard"      # OS-level SendInput; the real cursor follows the macro
    BACKGROUND = "background"  # Win32 PostMessageW to a target HWND; the real cursor never moves
    SNAP_BACK = "snap_back"    # SendInput click, then the cursor is restored to where the user left it


@dataclass(slots=True)
class MacroEvent:
    """Single timestamped mouse or keyboard action."""

    timestamp: float
    event_type: EventType
    x: int | None = None
    y: int | None = None
    button: str | None = None
    dx: int = 0
    dy: int = 0
    key: str | None = None
    vk: int | None = None
    char: str | None = None
    # Position inside the target window's client area (0.0..1.0); None = screen position only
    rel_x: float | None = None
    rel_y: float | None = None

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "t": round(self.timestamp, 5),
            "type": self.event_type.value,
        }
        if self.x is not None:
            data["x"] = int(self.x)
        if self.y is not None:
            data["y"] = int(self.y)
        if self.button is not None:
            data["button"] = self.button
        if self.dx:
            data["dx"] = int(self.dx)
        if self.dy:
            data["dy"] = int(self.dy)
        if self.key is not None:
            data["key"] = self.key
        if self.vk is not None:
            data["vk"] = int(self.vk)
        if self.char is not None:
            data["char"] = self.char
        if self.rel_x is not None and self.rel_y is not None:
            data["rx"] = round(float(self.rel_x), 5)
            data["ry"] = round(float(self.rel_y), 5)
        return data

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> MacroEvent:
        rel_x, rel_y = _parse_rel_coords(raw)
        return cls(
            timestamp=float(raw.get("t", 0.0)),
            event_type=EventType(raw["type"]),
            x=raw.get("x"),
            y=raw.get("y"),
            button=raw.get("button"),
            dx=int(raw.get("dx", 0)),
            dy=int(raw.get("dy", 0)),
            key=raw.get("key"),
            vk=raw.get("vk"),
            char=raw.get("char"),
            rel_x=rel_x,
            rel_y=rel_y,
        )

    def display_title(self) -> str:
        match self.event_type:
            case EventType.MOUSE_MOVE:
                return "Mouse Move"
            case EventType.MOUSE_DOWN:
                btn = (self.button or "left").capitalize()
                return f"{btn} Click Down"
            case EventType.MOUSE_UP:
                btn = (self.button or "left").capitalize()
                return f"{btn} Click Up"
            case EventType.MOUSE_SCROLL:
                direction = "Up" if self.dy > 0 else "Down" if self.dy < 0 else "Side"
                return f"Scroll {direction}"
            case EventType.KEY_DOWN:
                return f"Key Down · {self.key or '?'}"
            case EventType.KEY_UP:
                return f"Key Up · {self.key or '?'}"
        return self.event_type.value

    def display_detail(self) -> str:
        if self.event_type in (EventType.MOUSE_MOVE, EventType.MOUSE_DOWN, EventType.MOUSE_UP):
            if self.x is not None and self.y is not None:
                return f"({self.x}, {self.y})"
        if self.event_type == EventType.MOUSE_SCROLL:
            pos = f"({self.x}, {self.y}) " if self.x is not None and self.y is not None else ""
            return f"{pos}Δ({self.dx}, {self.dy})"
        if self.vk is not None:
            return f"VK 0x{self.vk:02X}"
        return ""


@dataclass(slots=True)
class RecordConfig:
    """Configuration for recording input events."""

    record_mouse_move: bool = True
    record_mouse_clicks: bool = True
    record_mouse_scroll: bool = True
    record_keyboard: bool = True
    move_sample_ms: int = 16
    move_min_distance: int = 3


@dataclass(slots=True)
class PlaybackConfig:
    """Configuration for replaying a recorded macro."""

    speed: float = 1.0
    loop_mode: LoopMode = LoopMode.ONCE
    loop_count: int = 3
    loop_delay_ms: int = 250
    start_delay_ms: int = 0
    playback_mode: PlaybackMode = PlaybackMode.STANDARD
    target_hwnd: int | None = None
    jitter_time_ms: int = 0
    jitter_pos_px: int = 0
    follower_hwnds: tuple[int, ...] = ()  # extra Ghost BG windows mirroring target_hwnd

    def clamped_speed(self) -> float:
        return max(0.1, min(10.0, float(self.speed)))

    def all_target_hwnds(self) -> tuple[int, ...]:
        """Primary + follower HWNDs, primary first, without zeros or duplicates."""
        return tuple(dict.fromkeys(int(h) for h in (self.target_hwnd, *self.follower_hwnds) if h))

    def to_dict(self) -> dict[str, Any]:
        # target_hwnd / follower_hwnds are runtime-only (HWNDs are per-session): never serialized.
        return {
            "speed": float(self.speed),
            "loop_mode": self.loop_mode.value,
            "loop_count": int(self.loop_count),
            "loop_delay_ms": int(self.loop_delay_ms),
            "start_delay_ms": int(self.start_delay_ms),
            "playback_mode": self.playback_mode.value,
            "jitter_time_ms": int(self.jitter_time_ms),
            "jitter_pos_px": int(self.jitter_pos_px),
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> PlaybackConfig:
        defaults = cls()
        try:
            loop_mode = LoopMode(raw.get("loop_mode", defaults.loop_mode.value))
        except ValueError:
            loop_mode = defaults.loop_mode
        try:
            playback_mode = PlaybackMode(raw.get("playback_mode", defaults.playback_mode.value))
        except ValueError:
            playback_mode = defaults.playback_mode
        # Tolerate a target_hwnd in older dicts / runtime-built dicts; to_dict never writes it.
        hwnd = raw.get("target_hwnd")
        try:
            hwnd = int(hwnd) if hwnd else None
        except (TypeError, ValueError):
            hwnd = None
        return cls(
            speed=float(raw.get("speed", defaults.speed)),
            loop_mode=loop_mode,
            loop_count=int(raw.get("loop_count", defaults.loop_count)),
            loop_delay_ms=max(0, int(raw.get("loop_delay_ms", defaults.loop_delay_ms))),
            start_delay_ms=max(0, int(raw.get("start_delay_ms", defaults.start_delay_ms))),
            playback_mode=playback_mode,
            target_hwnd=hwnd or None,
            jitter_time_ms=max(0, int(raw.get("jitter_time_ms", defaults.jitter_time_ms))),
            jitter_pos_px=max(0, int(raw.get("jitter_pos_px", defaults.jitter_pos_px))),
        )


@dataclass(slots=True)
class ClickTarget:
    """Single numbered on-screen click point for sequential multi-target clicking."""

    x: int
    y: int
    button: str = "left"      # "left", "right", "middle"
    delay_ms: int = 200       # pause after this target before moving to the next
    clicks: int = 1           # 1 = single click, 2 = double click
    # Position inside the target window's client area (0.0..1.0); None = screen position only
    rel_x: float | None = None
    rel_y: float | None = None

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "x": int(self.x),
            "y": int(self.y),
            "button": self.button,
            "delay_ms": max(10, int(self.delay_ms)),
            "clicks": max(1, min(3, int(self.clicks))),
        }
        if self.rel_x is not None and self.rel_y is not None:
            data["rx"] = round(float(self.rel_x), 5)
            data["ry"] = round(float(self.rel_y), 5)
        return data

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> ClickTarget:
        rel_x, rel_y = _parse_rel_coords(raw)
        return cls(
            x=int(raw.get("x", 0)),
            y=int(raw.get("y", 0)),
            button=str(raw.get("button", "left")),
            delay_ms=max(10, int(raw.get("delay_ms", 200))),
            clicks=max(1, min(3, int(raw.get("clicks", 1)))),
            rel_x=rel_x,
            rel_y=rel_y,
        )


def targets_to_recording(
    targets: list[ClickTarget],
    name: str = "Multi-Target Sequence",
) -> MacroRecording:
    """Compile ordered on-screen click targets (1 -> 2 -> 3 ...) into a playable MacroRecording."""
    events: list[MacroEvent] = []
    t = 0.0
    click_hold_sec = 0.025
    double_gap_sec = 0.055

    for idx, tgt in enumerate(targets):
        click_count = max(1, min(3, int(tgt.clicks)))
        for c in range(click_count):
            events.append(
                MacroEvent(
                    timestamp=t,
                    event_type=EventType.MOUSE_DOWN,
                    x=int(tgt.x),
                    y=int(tgt.y),
                    button=tgt.button,
                    rel_x=tgt.rel_x,
                    rel_y=tgt.rel_y,
                )
            )
            t += click_hold_sec
            events.append(
                MacroEvent(
                    timestamp=t,
                    event_type=EventType.MOUSE_UP,
                    x=int(tgt.x),
                    y=int(tgt.y),
                    button=tgt.button,
                    rel_x=tgt.rel_x,
                    rel_y=tgt.rel_y,
                )
            )
            if c < click_count - 1:
                t += double_gap_sec
        if idx < len(targets) - 1:
            t += max(0.01, tgt.delay_ms / 1000.0)

    return MacroRecording(
        name=name,
        events=events,
        targets=[replace(tg) for tg in targets],
    )


@dataclass
class MacroRecording:
    """Collection of recorded events (and optional multi-target layout) with metadata."""

    name: str = "Untitled Macro"
    events: list[MacroEvent] = field(default_factory=list)
    targets: list[ClickTarget] = field(default_factory=list)
    target_exe: str = ""  # program the macro was made for, e.g. "game.exe"; empty = unknown
    created_at: str = field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat(timespec="seconds")
    )
    updated_at: str = field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat(timespec="seconds")
    )

    @property
    def duration(self) -> float:
        if not self.events:
            return 0.0
        return max(0.0, self.events[-1].timestamp)

    def event_counts(self) -> dict[str, int]:
        counts = {"moves": 0, "clicks": 0, "scrolls": 0, "keys": 0}
        for ev in self.events:
            if ev.event_type == EventType.MOUSE_MOVE:
                counts["moves"] += 1
            elif ev.event_type in (EventType.MOUSE_DOWN, EventType.MOUSE_UP):
                counts["clicks"] += 1
            elif ev.event_type == EventType.MOUSE_SCROLL:
                counts["scrolls"] += 1
            elif ev.event_type in (EventType.KEY_DOWN, EventType.KEY_UP):
                counts["keys"] += 1
        return counts

    def strip_mouse_moves(self) -> int:
        """Remove pure mouse_move events while preserving clicks, scrolls, and keys."""
        before = len(self.events)
        self.events = [e for e in self.events if e.event_type != EventType.MOUSE_MOVE]
        self.touch()
        return before - len(self.events)

    def remove_event(self, index: int) -> bool:
        if 0 <= index < len(self.events):
            self.events.pop(index)
            self.touch()
            return True
        return False

    def touch(self) -> None:
        self.updated_at = datetime.now(timezone.utc).isoformat(timespec="seconds")

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "version": 1,
            "name": self.name,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "events": [e.to_dict() for e in self.events],
        }
        if self.targets:
            payload["targets"] = [t.to_dict() for t in self.targets]
        if self.target_exe:
            payload["target_exe"] = self.target_exe
        return payload

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> MacroRecording:
        return cls(
            name=str(raw.get("name", "Untitled Macro")),
            created_at=str(raw.get("created_at", "")),
            updated_at=str(raw.get("updated_at", "")),
            events=[MacroEvent.from_dict(item) for item in raw.get("events", [])],
            targets=[ClickTarget.from_dict(item) for item in raw.get("targets", [])],
            target_exe=str(raw.get("target_exe") or ""),
        )
