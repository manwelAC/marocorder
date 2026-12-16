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
    PlaybackMode,
    targets_to_recording,
)
from macrocorder.core import player as player_mod
from macrocorder.core.player import MacroPlayer, PlaybackProgress
from macrocorder.core.settings import AppSettings, SettingsStore
from macrocorder.core.storage import MacroStorage
from macrocorder.core.win32_input import make_lparam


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




def test_playback_config_roundtrip_modes_and_jitter() -> None:
    cfg = PlaybackConfig(
        speed=2.0,
        loop_mode=LoopMode.COUNT,
        loop_count=4,
        playback_mode=PlaybackMode.SNAP_BACK,
        target_hwnd=0x1234,
        jitter_time_ms=40,
        jitter_pos_px=5,
    )
    raw = cfg.to_dict()
    # target_hwnd is runtime-only: never serialized
    assert "target_hwnd" not in raw
    loaded = PlaybackConfig.from_dict(raw)
    assert loaded.playback_mode == PlaybackMode.SNAP_BACK
    assert loaded.target_hwnd is None
    assert (loaded.jitter_time_ms, loaded.jitter_pos_px) == (40, 5)
    assert (loaded.speed, loaded.loop_mode, loaded.loop_count) == (2.0, LoopMode.COUNT, 4)

    # Old / partial dicts fall back to safe defaults
    legacy = PlaybackConfig.from_dict({"speed": 1.5, "loop_mode": "infinite"})
    assert legacy.playback_mode == PlaybackMode.STANDARD
    assert legacy.target_hwnd is None
    assert (legacy.jitter_time_ms, legacy.jitter_pos_px) == (0, 0)
    assert PlaybackConfig.from_dict({"playback_mode": "bogus"}).playback_mode == PlaybackMode.STANDARD
    # from_dict stays tolerant of a target_hwnd (older dicts / runtime-built dicts)
    assert PlaybackConfig.from_dict({"target_hwnd": 0x1234}).target_hwnd == 0x1234
    assert PlaybackConfig.from_dict({"target_hwnd": "junk"}).target_hwnd is None


def test_settings_roundtrip_playback_mode_and_jitter(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    store = SettingsStore(path)
    fresh = store.load()
    assert fresh.playback_mode == "standard"
    assert fresh.jitter_enabled is False
    assert (fresh.jitter_time_ms, fresh.jitter_pos_px) == (25, 3)

    fresh.playback_mode = "background"
    fresh.jitter_enabled = True
    fresh.jitter_time_ms = 60
    fresh.jitter_pos_px = 7
    store.save(fresh)

    reloaded = SettingsStore(path).load()
    assert reloaded.playback_mode == "background"
    assert reloaded.jitter_enabled is True
    assert (reloaded.jitter_time_ms, reloaded.jitter_pos_px) == (60, 7)

    # Settings files written before these fields existed still load with defaults
    old = AppSettings.from_dict({"hotkey_record": "F9", "speed": 2.0, "loop_mode": "count"})
    assert old.hotkey_record == "F9"
    assert old.playback_mode == "standard"
    assert old.jitter_enabled is False
    assert (old.jitter_time_ms, old.jitter_pos_px) == (25, 3)
    assert AppSettings.from_dict({"playback_mode": "nonsense"}).playback_mode == "standard"


def test_settings_jitter_enabled_parsed_robustly() -> None:
    for raw, expected in [
        (True, True), (False, False), (1, True), (0, False),
        ("true", True), ("True", True), ("1", True), ("yes", True), ("on", True),
        ("false", False), ("FALSE", False), ("0", False), ("no", False), ("off", False), ("", False),
        (None, False), ("garbage", False), ([1], False),
    ]:
        assert AppSettings.from_dict({"jitter_enabled": raw}).jitter_enabled is expected, raw


def _click_pairs_recording(clicks: int) -> MacroRecording:
    events: list[MacroEvent] = []
    t = 0.0
    for i in range(clicks):
        x, y = 300 + i * 10, 400 - i * 10
        button = "right" if i % 3 == 2 else "left"
        events.append(MacroEvent(timestamp=t, event_type=EventType.MOUSE_DOWN, x=x, y=y, button=button))
        events.append(MacroEvent(timestamp=t + 0.002, event_type=EventType.MOUSE_UP, x=x, y=y, button=button))
        t += 0.004
    return MacroRecording(name="Clicks", events=events)


def test_coordinate_jitter_bounded_and_shared_per_click() -> None:
    rec = _click_pairs_recording(40)
    original = [(e.x, e.y) for e in rec.events]
    backend = FakeInputBackend()
    done = threading.Event()
    player = MacroPlayer(backend=backend, on_finished=lambda _ok: done.set())
    cfg = PlaybackConfig(speed=4.0, loop_mode=LoopMode.ONCE, jitter_pos_px=4)
    assert player.play(rec, cfg)
    assert done.wait(timeout=3.0)

    dispatched = [ev for _t, ev in backend.dispatched]
    assert len(dispatched) == len(rec.events)
    # Recorded macro is never mutated
    assert [(e.x, e.y) for e in rec.events] == original

    offsets_seen: set[tuple[int, int]] = set()
    for i in range(0, len(dispatched), 2):
        down, up = dispatched[i], dispatched[i + 1]
        src_down, src_up = rec.events[i], rec.events[i + 1]
        assert down.event_type == EventType.MOUSE_DOWN and up.event_type == EventType.MOUSE_UP
        d_off = (down.x - src_down.x, down.y - src_down.y)
        u_off = (up.x - src_up.x, up.y - src_up.y)
        assert d_off == u_off, "MOUSE_DOWN and its MOUSE_UP must share the same jitter offset"
        assert -4 <= d_off[0] <= 4 and -4 <= d_off[1] <= 4
        offsets_seen.add(d_off)
    assert len(offsets_seen) > 1, "offsets should vary between click sequences"


def test_no_jitter_keeps_exact_coordinates() -> None:
    rec = _click_pairs_recording(5)
    backend = FakeInputBackend()
    done = threading.Event()
    player = MacroPlayer(backend=backend, on_finished=lambda _ok: done.set())
    assert player.play(rec, PlaybackConfig(speed=4.0))
    assert done.wait(timeout=3.0)
    assert [(ev.x, ev.y) for _t, ev in backend.dispatched] == [(e.x, e.y) for e in rec.events]


def test_timing_jitter_applied_and_stop_cancels_instantly() -> None:
    rec = _click_pairs_recording(10)  # recorded span: ~0.038s
    backend = FakeInputBackend()
    done = threading.Event()
    player = MacroPlayer(backend=backend, on_finished=lambda _ok: done.set())
    cfg = PlaybackConfig(speed=1.0, loop_mode=LoopMode.ONCE, jitter_time_ms=30)
    t0 = time.perf_counter()
    assert player.play(rec, cfg)
    assert done.wait(timeout=3.0)
    elapsed = time.perf_counter() - t0
    # Non-cumulative: the whole run lasts at most recording (0.038s) + one jitter (0.030s)
    assert elapsed < 0.038 + 0.030 + 0.1
    gaps = [b[0] - a[0] for a, b in zip(backend.dispatched, backend.dispatched[1:])]
    assert max(gaps) > 0.005

    # Large timing jitter + large loop gap: stop() must still cancel immediately
    backend2 = FakeInputBackend()
    done2 = threading.Event()
    flags: list[bool] = []
    player2 = MacroPlayer(backend=backend2, on_finished=lambda ok: (flags.append(ok), done2.set()))
    cfg2 = PlaybackConfig(
        speed=1.0,
        loop_mode=LoopMode.INFINITE,
        loop_delay_ms=5000,
        jitter_time_ms=5000,
    )
    assert player2.play(rec, cfg2)
    time.sleep(0.1)
    t_stop = time.perf_counter()
    player2.stop()
    assert done2.wait(timeout=1.0)
    assert time.perf_counter() - t_stop < 0.2
    assert flags == [False]
    assert backend2.released_count == 1


def _long_mixed_recording(pairs: int) -> list[MacroEvent]:
    """Many click / key taps interleaved with moves, each press held for a known time."""
    events: list[MacroEvent] = []
    t = 0.0
    for i in range(pairs):
        events.append(MacroEvent(timestamp=t, event_type=EventType.MOUSE_MOVE, x=i, y=i))
        if i % 2:
            events.append(MacroEvent(timestamp=t + 0.01, event_type=EventType.KEY_DOWN, key="a", vk=0x41))
            events.append(MacroEvent(timestamp=t + 0.05, event_type=EventType.KEY_UP, key="a", vk=0x41))
        else:
            events.append(MacroEvent(timestamp=t + 0.01, event_type=EventType.MOUSE_DOWN, x=i, y=i, button="left"))
            events.append(MacroEvent(timestamp=t + 0.03, event_type=EventType.MOUSE_MOVE, x=i + 1, y=i))
            events.append(MacroEvent(timestamp=t + 0.05, event_type=EventType.MOUSE_UP, x=i + 1, y=i, button="left"))
        t += 0.1
    return events


def test_timing_jitter_non_cumulative_and_preserves_holds() -> None:
    events = _long_mixed_recording(500)  # 1000+ jittered press/release events, ~50s recorded
    jitter_sec = 0.040
    player = MacroPlayer(backend=FakeInputBackend())
    offsets = player._plan_offsets(events, speed=1.0, jitter_sec=jitter_sec)
    assert len(offsets) == len(events)

    first = events[0].timestamp
    shifts = [off - (ev.timestamp - first) for off, ev in zip(offsets, events)]
    # Total drift never exceeds one jitter window, no matter how long the macro is
    assert all(-1e-9 <= s <= jitter_sec + 1e-9 for s in shifts)
    assert abs(shifts[-1]) <= jitter_sec + 1e-9
    # Order always holds
    assert all(b >= a for a, b in zip(offsets, offsets[1:]))
    # Jitter is actually applied and varies
    press_shifts = [s for s, ev in zip(shifts, events) if ev.event_type in (EventType.MOUSE_DOWN, EventType.KEY_DOWN)]
    assert max(press_shifts) > 0.01 and len({round(s, 6) for s in press_shifts}) > 10

    # Each release reuses its press's shift: hold durations are exactly preserved
    for i, ev in enumerate(events):
        if ev.event_type in (EventType.MOUSE_DOWN, EventType.KEY_DOWN):
            j = next(
                k for k in range(i + 1, len(events))
                if events[k].event_type in (EventType.MOUSE_UP, EventType.KEY_UP)
            )
            recorded_hold = events[j].timestamp - ev.timestamp
            assert abs((offsets[j] - offsets[i]) - recorded_hold) < 1e-9

    # Speed scaling still applies to the recorded offsets; jitter stays bounded in real seconds
    fast = player._plan_offsets(events, speed=2.0, jitter_sec=jitter_sec)
    assert all(
        -1e-9 <= off - (ev.timestamp - first) / 2.0 <= jitter_sec + 1e-9 for off, ev in zip(fast, events)
    )
    # No jitter -> exact recorded schedule
    exact = player._plan_offsets(events, speed=1.0, jitter_sec=0.0)
    assert exact == [ev.timestamp - first for ev in events]


class ConfigurableFakeBackend(FakeInputBackend):
    def __init__(self) -> None:
        super().__init__()
        self.configured: list[tuple[PlaybackMode, int | None, tuple[int, ...]]] = []

    def configure(
        self, mode: PlaybackMode, target_hwnd: int | None = None, follower_hwnds: tuple[int, ...] = ()
    ) -> None:
        self.configured.append((mode, target_hwnd, follower_hwnds))


def test_player_configures_backend_playback_mode(monkeypatch) -> None:
    monkeypatch.setattr(player_mod, "is_window_valid", lambda _h: True)
    monkeypatch.setattr(player_mod, "is_window_minimized", lambda _h: False)
    backend = ConfigurableFakeBackend()
    done = threading.Event()
    player = MacroPlayer(backend=backend, on_finished=lambda _ok: done.set())
    cfg = PlaybackConfig(speed=4.0, playback_mode=PlaybackMode.BACKGROUND, target_hwnd=0xBEEF, follower_hwnds=(0xCAFE,))
    assert player.play(_sample_recording(), cfg)
    assert done.wait(timeout=3.0)
    assert backend.configured == [(PlaybackMode.BACKGROUND, 0xBEEF, (0xCAFE,))]
    assert len(backend.dispatched) == 5
    assert player.stop_reason is None


def _run_ghost_until_target_lost(monkeypatch, *, closed: bool) -> tuple[MacroPlayer, FakeInputBackend, list[bool]]:
    """Ghost BG playback whose target disappears (closed) or minimizes after the 2nd event."""
    backend = FakeInputBackend()
    checks = {"n": 0}

    def target_ok() -> bool:
        checks["n"] += 1
        return checks["n"] <= 2

    if closed:
        monkeypatch.setattr(player_mod, "is_window_valid", lambda _h: target_ok())
        monkeypatch.setattr(player_mod, "is_window_minimized", lambda _h: False)
    else:
        monkeypatch.setattr(player_mod, "is_window_valid", lambda _h: True)
        monkeypatch.setattr(player_mod, "is_window_minimized", lambda _h: not target_ok())

    done = threading.Event()
    finished: list[bool] = []
    states: list[bool] = []
    player = MacroPlayer(
        backend=backend,
        on_state_change=states.append,
        on_finished=lambda ok: (finished.append(ok), done.set()),
    )
    cfg = PlaybackConfig(
        speed=4.0,
        loop_mode=LoopMode.INFINITE,
        playback_mode=PlaybackMode.BACKGROUND,
        target_hwnd=0xBEEF,
    )
    assert player.play(_sample_recording(), cfg)
    assert done.wait(timeout=3.0)
    assert states == [True, False]
    return player, backend, finished


def test_ghost_bg_stops_when_target_closed_mid_run(monkeypatch) -> None:
    player, backend, finished = _run_ghost_until_target_lost(monkeypatch, closed=True)
    assert finished == [False]
    assert player.stop_reason == player_mod.STOP_TARGET_CLOSED
    assert not player.is_playing
    # Two events went out, then the check failed before the 3rd (a held MOUSE_DOWN is released)
    assert [ev.event_type for _t, ev in backend.dispatched] == [EventType.MOUSE_MOVE, EventType.MOUSE_DOWN]
    assert backend.released_count == 1


def test_ghost_bg_stops_when_target_minimized_mid_run(monkeypatch) -> None:
    player, backend, finished = _run_ghost_until_target_lost(monkeypatch, closed=False)
    assert finished == [False]
    assert player.stop_reason == player_mod.STOP_TARGET_MINIMIZED
    assert len(backend.dispatched) == 2
    assert backend.released_count == 1


def test_target_checks_only_apply_to_ghost_bg(monkeypatch) -> None:
    monkeypatch.setattr(player_mod, "is_window_valid", lambda _h: False)
    monkeypatch.setattr(player_mod, "is_window_minimized", lambda _h: True)
    backend = FakeInputBackend()
    done = threading.Event()
    finished: list[bool] = []
    player = MacroPlayer(backend=backend, on_finished=lambda ok: (finished.append(ok), done.set()))
    cfg = PlaybackConfig(speed=4.0, playback_mode=PlaybackMode.SNAP_BACK, target_hwnd=0xBEEF)
    assert player.play(_sample_recording(), cfg)
    assert done.wait(timeout=3.0)
    assert finished == [True]
    assert len(backend.dispatched) == 5
    assert player.stop_reason is None


def test_make_lparam_packs_client_coords() -> None:
    assert make_lparam(10, 20) == (20 << 16) | 10
    assert make_lparam(-1, -2) == (0xFFFE << 16) | 0xFFFF
