"""High-precision macro playback engine with speed scaling, looping, and instant cancellation."""

from __future__ import annotations

import random
import threading
import time
from dataclasses import dataclass, replace
from typing import Callable

from macrocorder.core.models import EventType, LoopMode, MacroEvent, MacroRecording, PlaybackConfig, PlaybackMode
from macrocorder.core.win32_input import (
    InputBackend,
    Win32InputBackend,
    is_window_minimized,
    is_window_valid,
)

# Reasons reported via MacroPlayer.stop_reason when Ghost BG playback aborts on its own
STOP_TARGET_CLOSED = "target_closed"
STOP_TARGET_MINIMIZED = "target_minimized"


# Press events that receive humanizer timing jitter; the matching release reuses the same shift
_PRESS_TYPES = frozenset({EventType.MOUSE_DOWN, EventType.KEY_DOWN})
_RELEASE_TYPES = frozenset({EventType.MOUSE_UP, EventType.KEY_UP})


def _press_key(ev: MacroEvent) -> tuple[str, object]:
    """Identity that pairs a press with its release (mouse button, or key vk/name/char)."""
    if ev.event_type in (EventType.MOUSE_DOWN, EventType.MOUSE_UP):
        return ("mouse", (ev.button or "left").lower())
    if ev.vk is not None:
        return ("vk", int(ev.vk))
    return ("key", ev.key or ev.char)


@dataclass(slots=True)
class PlaybackProgress:
    loop_index: int
    total_loops: int | None  # None when infinite
    event_index: int
    total_events: int
    progress_ratio: float  # 0.0..1.0 within current loop


class MacroPlayer:
    """Replays a MacroRecording with adjustable speed and loop modes."""

    def __init__(
        self,
        backend: InputBackend | None = None,
        on_progress: Callable[[PlaybackProgress], None] | None = None,
        on_state_change: Callable[[bool], None] | None = None,
        on_finished: Callable[[bool], None] | None = None,
        on_inactive_targets: Callable[[tuple[int, ...]], None] | None = None,
    ) -> None:
        self._backend: InputBackend = backend or Win32InputBackend()
        self._on_progress = on_progress
        self._on_state_change = on_state_change
        self._on_finished = on_finished
        # Ghost BG with followers: called with the currently closed / minimized HWNDs whenever
        # that set changes while at least one other window keeps playing
        self._on_inactive_targets = on_inactive_targets
        self._rng = random.Random()

        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._playing = False
        self._stop_reason: str | None = None
        self._inactive_targets: tuple[int, ...] = ()

    @property
    def is_playing(self) -> bool:
        with self._lock:
            return self._playing

    @property
    def stop_reason(self) -> str | None:
        """Why the last playback aborted by itself (STOP_TARGET_*), or None."""
        with self._lock:
            return self._stop_reason

    def play(self, recording: MacroRecording, config: PlaybackConfig | None = None) -> bool:
        if not recording.events:
            return False

        with self._lock:
            if self._playing:
                return False
            self._playing = True
            self._stop_reason = None
            self._inactive_targets = ()
            self._stop_event.clear()

        cfg = config or PlaybackConfig()
        events_snapshot = list(recording.events)

        # Backends that support multiple dispatch modes (Win32InputBackend) are
        # switched to the requested Standard / Background / Snap-Back mode here.
        configure = getattr(self._backend, "configure", None)
        if callable(configure):
            try:
                configure(cfg.playback_mode, cfg.target_hwnd, cfg.follower_hwnds)
            except Exception:
                with self._lock:
                    self._playing = False
                raise

        self._thread = threading.Thread(
            target=self._run_loop,
            args=(events_snapshot, cfg),
            name="MacrocorderPlayback",
            daemon=True,
        )
        self._thread.start()

        if self._on_state_change:
            self._on_state_change(True)
        return True

    def stop(self) -> None:
        self._stop_event.set()
        thread = self._thread
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=1.5)

    def _interruptible_sleep(self, seconds: float) -> bool:
        """Sleep for `seconds` with low-latency cancellation. Returns False if stopped."""
        if seconds <= 0.0:
            return not self._stop_event.is_set()
        deadline = time.perf_counter() + seconds
        while True:
            if self._stop_event.is_set():
                return False
            remaining = deadline - time.perf_counter()
            if remaining <= 0.0:
                return True
            if remaining > 0.015:
                if self._stop_event.wait(timeout=min(0.015, remaining - 0.004)):
                    return False
            else:
                # Fine-grained spin/yield for sub-millisecond accuracy on fast macros
                time.sleep(min(0.001, remaining))

    @staticmethod
    def _ghost_target_problem(hwnd: int) -> str | None:
        """STOP_TARGET_* when the window is gone or minimized, None while it can receive input."""
        if not is_window_valid(hwnd):
            return STOP_TARGET_CLOSED
        if is_window_minimized(hwnd):
            return STOP_TARGET_MINIMIZED
        return None

    def _abort_if_targets_lost(self, targets: tuple[int, ...]) -> bool:
        """Record the stop reason and return True when no Ghost BG target is usable anymore.

        While at least one window is left, playback continues and changes to the set of
        unusable windows are only reported.
        """
        if not targets:
            return False
        problems = {hwnd: p for hwnd in targets if (p := self._ghost_target_problem(hwnd)) is not None}
        if len(problems) < len(targets):
            inactive = tuple(problems)
            if inactive != self._inactive_targets:
                self._inactive_targets = inactive
                if self._on_inactive_targets:
                    self._on_inactive_targets(inactive)
            return False
        # "Closed" only when every window is gone: a minimized one can still be restored
        any_minimized = STOP_TARGET_MINIMIZED in problems.values()
        problem = STOP_TARGET_MINIMIZED if any_minimized else STOP_TARGET_CLOSED
        with self._lock:
            self._stop_reason = problem
        self._stop_event.set()
        return True

    def _jitter_offset(self, pos_px: int) -> tuple[int, int]:
        return (self._rng.randint(-pos_px, pos_px), self._rng.randint(-pos_px, pos_px))

    @staticmethod
    def _offset_event(ev: MacroEvent, offset: tuple[int, int]) -> MacroEvent:
        """Return a shifted copy of `ev`; the recorded macro is never mutated."""
        if offset == (0, 0) or ev.x is None or ev.y is None:
            return ev
        return replace(ev, x=ev.x + offset[0], y=ev.y + offset[1])

    def _plan_offsets(self, events: list[MacroEvent], speed: float, jitter_sec: float) -> list[float]:
        """Target dispatch time (seconds from loop start) for every event of one loop.

        Timing jitter is *non-cumulative*: each MOUSE_DOWN / KEY_DOWN gets its own random
        delay U(0, jitter_sec) relative to its recorded timestamp, and the matching
        MOUSE_UP / KEY_UP reuses that delay so hold durations are preserved. Every target is
        clamped to be >= the previous one so event order always holds. Since each target is
        at most (recorded offset + jitter_sec), total drift never exceeds jitter_sec.
        """
        if not events:
            return []
        first_ts = events[0].timestamp
        shifts: dict[tuple[str, object], float] = {}
        offsets: list[float] = []
        prev = 0.0
        for ev in events:
            base = max(0.0, (ev.timestamp - first_ts) / speed)
            shift = 0.0
            if jitter_sec > 0.0:
                if ev.event_type in _PRESS_TYPES:
                    shift = self._rng.uniform(0.0, jitter_sec)
                    shifts[_press_key(ev)] = shift
                elif ev.event_type in _RELEASE_TYPES:
                    shift = shifts.pop(_press_key(ev), 0.0)
            target = max(prev, base + shift)
            offsets.append(target)
            prev = target
        return offsets

    def _schedule(
        self, events: list[MacroEvent], speed: float, jitter_sec: float, window_count: int
    ) -> list[tuple[float, int, int]]:
        """One loop as (dispatch time, event index, window index), in dispatch order.

        Every window gets its own _plan_offsets() draw, so with timing jitter on, windows
        drift apart while event order and press/release pairing still hold within each of
        them. Without jitter they all act together, primary first.
        """
        plan = [
            (when, idx, win)
            for win in range(window_count)
            for idx, when in enumerate(self._plan_offsets(events, speed, jitter_sec))
        ]
        plan.sort()
        return plan

    def _click_offset(
        self,
        ev: MacroEvent,
        pos_px: int,
        active_offsets: dict[str, tuple[int, int]],
    ) -> tuple[int, int]:
        """One shared random (dx, dy) per click sequence (MOUSE_DOWN + matching MOUSE_UP)."""
        if pos_px <= 0:
            return (0, 0)
        if ev.event_type == EventType.MOUSE_DOWN:
            offset = self._jitter_offset(pos_px)
            active_offsets[ev.button or "left"] = offset
            return offset
        if ev.event_type == EventType.MOUSE_UP:
            return active_offsets.pop(ev.button or "left", (0, 0))
        if ev.event_type == EventType.MOUSE_MOVE and active_offsets:
            # Keep drags coherent: moves while a button is held follow that click's offset
            return next(reversed(active_offsets.values()))
        return (0, 0)

    def _run_loop(self, events: list[MacroEvent], config: PlaybackConfig) -> None:
        completed_normally = False
        speed = config.clamped_speed()
        total_events = len(events)
        jitter_time_sec = max(0, int(config.jitter_time_ms)) / 1000.0
        jitter_pos_px = max(0, int(config.jitter_pos_px))

        if config.loop_mode == LoopMode.ONCE:
            total_loops: int | None = 1
        elif config.loop_mode == LoopMode.COUNT:
            total_loops = max(1, int(config.loop_count))
        else:
            total_loops = None

        targets = config.all_target_hwnds() if config.playback_mode == PlaybackMode.BACKGROUND else ()
        # A backend that can address one window at a time gets an own schedule and own click
        # jitter per window; any other backend (or mode) gets each event exactly once.
        dispatch_to = getattr(self._backend, "dispatch_to", None) if targets else None
        window_count = len(targets) if dispatch_to is not None else 1

        try:
            if config.start_delay_ms > 0:
                if not self._interruptible_sleep(config.start_delay_ms / 1000.0):
                    return

            loop_idx = 0
            while not self._stop_event.is_set():
                if total_loops is not None and loop_idx >= total_loops:
                    completed_normally = True
                    break

                loop_idx += 1
                schedule = self._schedule(events, speed, jitter_time_sec, window_count)
                loop_start = time.perf_counter()
                active_offsets: list[dict[str, tuple[int, int]]] = [{} for _ in range(window_count)]
                last_reported = -1

                for when, idx, win in schedule:
                    if self._stop_event.is_set():
                        return

                    wait_sec = when - (time.perf_counter() - loop_start)
                    if wait_sec > 0.0:
                        if not self._interruptible_sleep(wait_sec):
                            return

                    # Ghost BG: losing every target window mid-run stops playback
                    # (held input is released in the finally block below).
                    if self._abort_if_targets_lost(targets):
                        return

                    ev = events[idx]
                    offset = self._click_offset(ev, jitter_pos_px, active_offsets[win])
                    if dispatch_to is not None:
                        dispatch_to(targets[win], ev, offset)
                    else:
                        self._backend.dispatch(self._offset_event(ev, offset))

                    # Progress follows whichever window reaches an event first
                    if self._on_progress and idx > last_reported:
                        last_reported = idx
                        ratio = (idx + 1) / max(1, total_events)
                        self._on_progress(
                            PlaybackProgress(
                                loop_index=loop_idx,
                                total_loops=total_loops,
                                event_index=idx,
                                total_events=total_events,
                                progress_ratio=ratio,
                            )
                        )

                # Pause between loops if another loop will follow
                more_loops = total_loops is None or loop_idx < total_loops
                if more_loops:
                    gap_sec = max(0, int(config.loop_delay_ms)) / 1000.0
                    if jitter_time_sec > 0.0:
                        gap_sec += self._rng.uniform(0.0, jitter_time_sec)
                    if gap_sec > 0.0 and not self._interruptible_sleep(gap_sec):
                        return

        finally:
            self._backend.release_all_held()
            with self._lock:
                self._playing = False
            if self._on_state_change:
                self._on_state_change(False)
            if self._on_finished:
                self._on_finished(completed_normally)
