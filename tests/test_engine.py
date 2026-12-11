"""Unit tests for Macrocorder core models, playback engine, and storage."""

from __future__ import annotations

import threading
import time
from pathlib import Path

from pynput import keyboard

from macrocorder.core.hotkeys import GlobalHotkeyManager, parse_hotkey
from macrocorder.core.models import (
    ClickTarget,
    EventType,
    LoopMode,
    MacroEvent,
    MacroRecording,
    PlaybackConfig,
    targets_to_recording,
)
from macrocorder.core.player import MacroPlayer, PlaybackProgress
from macrocorder.core.settings import AppSettings, SettingsStore
from macrocorder.core.storage import MacroStorage


class FakeInputBackend:
    """In-memory InputBackend for deterministic playback verification."""

    def __init__(self) -> None:
        self.dispatched: list[tuple[float, MacroEvent]] = []
        self.released_count = 0
        self._start = time.perf_counter()

    def dispatch(self, event: MacroEvent) -> None:
        self.dispatched.append((time.perf_counter() - self._start, event))

    def release_all_held(self) -> None:
        self.released_count += 1


def _sample_recording() -> MacroRecording:
    return MacroRecording(
        name="Click And Type",
        events=[
            MacroEvent(timestamp=0.0, event_type=EventType.MOUSE_MOVE, x=100, y=200),
            MacroEvent(timestamp=0.04, event_type=EventType.MOUSE_DOWN, x=100, y=200, button="left"),
            MacroEvent(timestamp=0.06, event_type=EventType.MOUSE_UP, x=100, y=200, button="left"),
            MacroEvent(timestamp=0.10, event_type=EventType.KEY_DOWN, key="A", vk=0x41, char="a"),
            MacroEvent(timestamp=0.12, event_type=EventType.KEY_UP, key="A", vk=0x41, char="a"),
        ],
    )


def test_recording_roundtrip_and_strip_moves() -> None:
    rec = _sample_recording()
    raw = rec.to_dict()
    loaded = MacroRecording.from_dict(raw)

    assert loaded.name == "Click And Type"
    assert len(loaded.events) == 5
    assert loaded.duration == 0.12
    assert loaded.event_counts() == {"moves": 1, "clicks": 2, "scrolls": 0, "keys": 2}

    removed = loaded.strip_mouse_moves()
    assert removed == 1
    assert len(loaded.events) == 4
    assert all(e.event_type != EventType.MOUSE_MOVE for e in loaded.events)


def test_playback_speed_and_repeat_count() -> None:
    rec = _sample_recording()
    backend = FakeInputBackend()
    done = threading.Event()
    progress_log: list[PlaybackProgress] = []
    finished_flags: list[bool] = []

    player = MacroPlayer(
        backend=backend,
        on_progress=progress_log.append,
        on_finished=lambda ok: (finished_flags.append(ok), done.set()),
    )
    cfg = PlaybackConfig(
        speed=4.0,
        loop_mode=LoopMode.COUNT,
        loop_count=3,
        loop_delay_ms=10,
    )
    assert player.play(rec, cfg) is True
    assert done.wait(timeout=3.0)

    assert finished_flags == [True]
    assert len(backend.dispatched) == 15  # 5 events * 3 loops
    assert backend.released_count == 1
    assert progress_log[-1].loop_index == 3
    assert progress_log[-1].total_loops == 3


def test_infinite_loop_instant_cancel_releases_held() -> None:
    rec = _sample_recording()
    backend = FakeInputBackend()
    done = threading.Event()
    finished_flags: list[bool] = []

    player = MacroPlayer(
        backend=backend,
        on_finished=lambda ok: (finished_flags.append(ok), done.set()),
    )
    cfg = PlaybackConfig(
        speed=2.0,
        loop_mode=LoopMode.INFINITE,
        loop_delay_ms=10,
    )
    assert player.play(rec, cfg) is True
    time.sleep(0.14)
    player.stop()

    assert done.wait(timeout=1.5)
    assert finished_flags == [False]
    assert len(backend.dispatched) >= 5
    assert backend.released_count == 1


def test_storage_save_list_load_delete(tmp_path: Path) -> None:
    storage = MacroStorage(tmp_path / "macros")
    rec = _sample_recording()

    saved_path = storage.save(rec)
    assert saved_path.exists()

    listed = storage.list_macros()
    assert len(listed) == 1
    assert listed[0].name == "Click And Type"
    assert listed[0].event_count == 5

    reloaded = storage.load(saved_path)
    assert reloaded.name == rec.name
    assert len(reloaded.events) == len(rec.events)

    assert storage.delete(saved_path) is True
    assert storage.list_macros() == []


def test_settings_persist_custom_hotkeys_across_restarts(tmp_path: Path) -> None:
    store = SettingsStore(tmp_path / "settings.json")
    initial = store.load()
    assert initial.hotkey_record == "F6"
    assert initial.hotkey_play == "F7"
    assert initial.hotkey_emergency_stop == "Esc"

    initial.hotkey_record = "Ctrl+Shift+R"
    initial.hotkey_play = "F8"
    initial.hotkey_emergency_stop = "Pause"
    initial.theme = "onyx"
    initial.speed = 2.5
    store.save(initial)

    # Fresh SettingsStore instance simulating app restart
    reloaded = SettingsStore(tmp_path / "settings.json").load()
    assert reloaded.hotkey_record == "Ctrl+Shift+R"
    assert reloaded.hotkey_play == "F8"
    assert reloaded.hotkey_emergency_stop == "Pause"
    assert reloaded.theme == "onyx"
    assert reloaded.speed == 2.5

    # Explicit reset restores defaults
    reloaded.reset_hotkeys()
    store.save(reloaded)
    after_reset = SettingsStore(tmp_path / "settings.json").load()
    assert (after_reset.hotkey_record, after_reset.hotkey_play, after_reset.hotkey_emergency_stop) == (
        "F6",
        "F7",
        "Esc",
    )
    assert after_reset.theme == "onyx"


def test_custom_hotkey_matching_combos_and_suspension() -> None:
    b = parse_hotkey("shift+ctrl+r")
    assert b is not None
    assert b.display() == "Ctrl+Shift+R"

    fired: list[str] = []
    mgr = GlobalHotkeyManager(
        on_toggle_record=lambda: fired.append("record"),
        on_toggle_play=lambda: fired.append("play"),
        on_emergency_stop=lambda: fired.append("stop"),
        record_hotkey="Ctrl+Shift+R",
        play_hotkey="F8",
        emergency_stop_hotkey="Pause",
        debounce_sec=0.0,
    )

    # Simulate Ctrl+Shift+R press
    mgr._handle_press(keyboard.Key.ctrl_l)
    mgr._handle_press(keyboard.Key.shift_l)
    mgr._handle_press(keyboard.KeyCode(vk=0x52, char="\x12"))
    mgr._handle_release(keyboard.Key.shift_l)
    mgr._handle_release(keyboard.Key.ctrl_l)
    assert fired == ["record"]

    # Simulate F8 play press
    mgr._handle_press(keyboard.Key.f8)
    assert fired == ["record", "play"]

    # Suspended during rebind capture should NOT fire
    mgr.set_suspended(True)
    mgr._handle_press(keyboard.Key.f8)
    assert fired == ["record", "play"]

    # Rebind live and resume
    mgr.update_bindings(record="F9", play="Alt+P", emergency_stop="Esc")
    mgr.set_suspended(False)
    mgr._handle_press(keyboard.Key.f9)
    assert fired == ["record", "play", "record"]


def test_multi_target_sequence_compile_play_and_save(tmp_path: Path) -> None:
    targets = [
        ClickTarget(x=100, y=500, button="left", delay_ms=20, clicks=1),
        ClickTarget(x=250, y=400, button="right", delay_ms=20, clicks=1),
        ClickTarget(x=400, y=300, button="left", delay_ms=20, clicks=2),
    ]
    rec = targets_to_recording(targets, name="Step Sequence")
    # 1 click (2 ev) + 1 right click (2 ev) + 2 clicks (4 ev) = 8 events
    assert len(rec.events) == 8
    assert len(rec.targets) == 3

    # Verify exact sequential execution order: (100,500) -> (250,400) -> (400,300)
    backend = FakeInputBackend()
    done = threading.Event()
    player = MacroPlayer(backend=backend, on_finished=lambda _ok: done.set())
    assert player.play(rec, PlaybackConfig(speed=4.0, loop_mode=LoopMode.ONCE))
    assert done.wait(timeout=3.0)

    down_coords = [
        (ev.x, ev.y, ev.button)
        for _t, ev in backend.dispatched
        if ev.event_type == EventType.MOUSE_DOWN
    ]
    assert down_coords == [
        (100, 500, "left"),
        (250, 400, "right"),
        (400, 300, "left"),
        (400, 300, "left"),
    ]

    # Verify target layout persists through MacroStorage
    storage = MacroStorage(tmp_path / "macros")
    saved = storage.save(rec)
    listed = storage.list_macros()
    assert len(listed) == 1
    assert listed[0].target_count == 3

    reloaded = storage.load(saved)
    assert len(reloaded.targets) == 3
    assert (reloaded.targets[1].x, reloaded.targets[1].y, reloaded.targets[1].button) == (250, 400, "right")


