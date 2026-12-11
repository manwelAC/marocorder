"""High-precision macro playback engine with speed scaling, looping, and instant cancellation."""

from __future__ import annotations

import random
import threading
import time
from dataclasses import dataclass, replace
from typing import Callable

from macrocorder.core.models import EventType, LoopMode, MacroEvent, MacroRecording, PlaybackConfig
from macrocorder.core.win32_input import InputBackend, Win32InputBackend


# Event types that receive humanizer timing jitter (clicks and key taps)
_TIME_JITTER_TYPES = frozenset(
    {EventType.MOUSE_DOWN, EventType.MOUSE_UP, EventType.KEY_DOWN, EventType.KEY_UP}
)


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
    ) -> None:
        self._backend: InputBackend = backend or Win32InputBackend()
        self._on_progress = on_progress
        self._on_state_change = on_state_change
        self._on_finished = on_finished
        self._rng = random.Random()

        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._playing = False

    @property
    def is_playing(self) -> bool:
        with self._lock:
            return self._playing

    def play(self, recording: MacroRecording, config: PlaybackConfig | None = None) -> bool:
        if not recording.events:
            return False

        with self._lock:
            if self._playing:
                return False
            self._playing = True
            self._stop_event.clear()

        cfg = config or PlaybackConfig()
        events_snapshot = list(recording.events)

        # Backends that support multiple dispatch modes (Win32InputBackend) are
        # switched to the requested Standard / Background / Snap-Back mode here.
        configure = getattr(self._backend, "configure", None)
        if callable(configure):
            try:
                configure(cfg.playback_mode, cfg.target_hwnd)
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

    def _jitter_offset(self, pos_px: int) -> tuple[int, int]:
        return (self._rng.randint(-pos_px, pos_px), self._rng.randint(-pos_px, pos_px))

    @staticmethod
    def _offset_event(ev: MacroEvent, offset: tuple[int, int]) -> MacroEvent:
        """Return a shifted copy of `ev`; the recorded macro is never mutated."""
        if offset == (0, 0) or ev.x is None or ev.y is None:
            return ev
        return replace(ev, x=ev.x + offset[0], y=ev.y + offset[1])

    def _humanize_position(
        self,
        ev: MacroEvent,
        pos_px: int,
        active_offsets: dict[str, tuple[int, int]],
    ) -> MacroEvent:
        """Apply one shared random (dx, dy) per click sequence (MOUSE_DOWN + matching MOUSE_UP)."""
        if pos_px <= 0:
            return ev
        if ev.event_type == EventType.MOUSE_DOWN:
            offset = self._jitter_offset(pos_px)
            active_offsets[ev.button or "left"] = offset
            return self._offset_event(ev, offset)
        if ev.event_type == EventType.MOUSE_UP:
            offset = active_offsets.pop(ev.button or "left", (0, 0))
            return self._offset_event(ev, offset)
        if ev.event_type == EventType.MOUSE_MOVE and active_offsets:
            # Keep drags coherent: moves while a button is held follow that click's offset
            return self._offset_event(ev, next(reversed(active_offsets.values())))
        return ev

    def _run_loop(self, events: list, config: PlaybackConfig) -> None:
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
                loop_start = time.perf_counter()
                first_ts = events[0].timestamp
                # Accumulated humanizer delay: shifts this and every later event so ordering holds
                jitter_shift = 0.0
                active_offsets: dict[str, tuple[int, int]] = {}

                for idx, ev in enumerate(events):
                    if self._stop_event.is_set():
                        return

                    if jitter_time_sec > 0.0 and ev.event_type in _TIME_JITTER_TYPES:
                        jitter_shift += self._rng.uniform(0.0, jitter_time_sec)
                    target_offset = max(0.0, (ev.timestamp - first_ts) / speed) + jitter_shift
                    now_offset = time.perf_counter() - loop_start
                    wait_sec = target_offset - now_offset
                    if wait_sec > 0.0:
                        if not self._interruptible_sleep(wait_sec):
                            return

                    self._backend.dispatch(self._humanize_position(ev, jitter_pos_px, active_offsets))

                    if self._on_progress:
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
