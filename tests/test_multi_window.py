"""Window-relative coordinates, multi-window Ghost BG broadcast, followers UI and Ghost Shield.

All Win32 calls are faked, so nothing touches the real desktop.
"""

from __future__ import annotations

import os
import random
import sys
import threading
from dataclasses import replace
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Win32 backend tests")

from PySide6.QtCore import QEvent, QPointF, Qt  # noqa: E402
from PySide6.QtGui import QMouseEvent  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from macrocorder.core import player as player_mod  # noqa: E402
from macrocorder.core import recorder as recorder_mod  # noqa: E402
from macrocorder.core import win32_input as w  # noqa: E402
from macrocorder.core.models import (  # noqa: E402
    ClickTarget,
    EventType,
    LoopMode,
    MacroEvent,
    MacroRecording,
    PlaybackConfig,
    PlaybackMode,
    targets_to_recording,
)
from macrocorder.core.settings import AppSettings  # noqa: E402
from macrocorder.core.virtual_windows import SyncCommand  # noqa: E402
from macrocorder.ui import ghost_shield as gs  # noqa: E402
from macrocorder.ui import main_window as mw  # noqa: E402

A, B, C = 0x1000, 0x2000, 0x3000


def _int_handle(h) -> int:
    return int(getattr(h, "value", h) or 0)


class FakeDesktop:
    """user32 stand-in: top-level windows without child controls, at 100% scaling."""

    def __init__(self) -> None:
        # hwnd -> client rect (left, top, width, height)
        self.rects = {A: (100, 50, 800, 600), B: (1000, 200, 400, 300), C: (0, 700, 1600, 1200)}
        self.minimized: set[int] = set()
        self.posts: list[tuple[int, int, int, int]] = []

    def close(self, hwnd: int) -> None:
        del self.rects[hwnd]

    def IsWindow(self, h):
        return int(_int_handle(h) in self.rects)

    def IsIconic(self, h):
        return int(_int_handle(h) in self.minimized)

    def GetClientRect(self, h, ref):
        r = ref._obj
        r.left = r.top = 0
        r.right, r.bottom = self.rects[_int_handle(h)][2:]
        return 1

    def ClientToScreen(self, h, ref):
        left, top, *_ = self.rects[_int_handle(h)]
        ref._obj.x += left
        ref._obj.y += top
        return 1

    def ScreenToClient(self, h, ref):
        left, top, *_ = self.rects[_int_handle(h)]
        ref._obj.x -= left
        ref._obj.y -= top
        return 1

    def ChildWindowFromPointEx(self, *_args):
        return None

    def MapVirtualKeyW(self, *_args):
        return 0

    def PostMessageW(self, h, msg, wparam, lparam):
        self.posts.append((_int_handle(h), msg, wparam, lparam))
        return 1

    def to(self, hwnd: int, *msgs: int) -> list[tuple[int, int]]:
        """(message, lParam) pairs posted to `hwnd`, optionally only those messages."""
        return [(m, lp) for h, m, _wp, lp in self.posts if h == hwnd and (not msgs or m in msgs)]


@pytest.fixture
def desk(monkeypatch) -> FakeDesktop:
    fake = FakeDesktop()
    monkeypatch.setattr(w, "_user32", fake)
    monkeypatch.setattr(w, "_DPI_CONTEXT_FUNCS_AVAILABLE", False)
    monkeypatch.setattr(w, "_PHYS_TO_LOGICAL_AVAILABLE", False)
    return fake


def _ev(kind: EventType, t: float = 0.0, **kw) -> MacroEvent:
    return MacroEvent(timestamp=t, event_type=kind, **kw)


def _click(t: float, u: float, v: float, hold: float = 0.01) -> list[MacroEvent]:
    pos = dict(x=1, y=1, button="left", rel_x=u, rel_y=v)
    return [_ev(EventType.MOUSE_DOWN, t, **pos), _ev(EventType.MOUSE_UP, t + hold, **pos)]


# ---------------------------------------------------------------------------
# Models
# ---------------------------------------------------------------------------
def test_rel_coords_roundtrip_and_backward_compat() -> None:
    ev = _ev(EventType.MOUSE_DOWN, x=10, y=20, button="left", rel_x=1 / 3, rel_y=0.5)
    raw = ev.to_dict()
    assert (raw["rx"], raw["ry"]) == (0.33333, 0.5)
    loaded = MacroEvent.from_dict(raw)
    assert (loaded.rel_x, loaded.rel_y) == (0.33333, 0.5)

    tgt = ClickTarget(x=1, y=2, rel_x=0.25, rel_y=0.75)
    assert ClickTarget.from_dict(tgt.to_dict()) == tgt

    # Macros without the fields load as before and never gain them
    for cls, old in ((MacroEvent, {"t": 0.0, "type": "mouse_down", "x": 1, "y": 2}), (ClickTarget, {"x": 1, "y": 2})):
        obj = cls.from_dict(old)
        assert (obj.rel_x, obj.rel_y) == (None, None)
        assert not {"rx", "ry"} & obj.to_dict().keys()
        # Incomplete or malformed pairs are ignored as a whole
        for bad in ({"rx": 0.5}, {"rx": "junk", "ry": 0.5}, {"rx": float("nan"), "ry": 0.5}, {"rx": None, "ry": None}):
            assert cls.from_dict({**old, **bad}).rel_x is None


def test_targets_to_recording_copies_rel_coords() -> None:
    rec = targets_to_recording([ClickTarget(x=1, y=2, clicks=2, rel_x=0.1, rel_y=0.2), ClickTarget(x=3, y=4)])
    assert [(e.rel_x, e.rel_y) for e in rec.events] == [(0.1, 0.2)] * 4 + [(None, None)] * 2
    assert (rec.targets[0].rel_x, rec.targets[0].rel_y) == (0.1, 0.2)


def test_playback_config_followers_are_runtime_only_and_deduplicated() -> None:
    cfg = PlaybackConfig(target_hwnd=A, follower_hwnds=(B, A, 0, C, B))
    assert cfg.all_target_hwnds() == (A, B, C)
    assert "follower_hwnds" not in cfg.to_dict()
    assert PlaybackConfig.from_dict(cfg.to_dict()).all_target_hwnds() == ()


# ---------------------------------------------------------------------------
# Normalized mapping
# ---------------------------------------------------------------------------
def test_normalized_mapping_across_windows(desk: FakeDesktop) -> None:
    assert w.get_client_rect_screen(A) == (100, 50, 800, 600)
    uv = w.screen_to_normalized_client(A, 300, 350)
    assert uv == (0.25, 0.5)
    assert w.normalized_client_to_screen(A, *uv) == (300, 350)
    assert w.normalized_client_to_screen(B, *uv) == (1100, 350)
    assert w.normalized_client_to_screen(C, *uv) == (400, 1300)

    # Clamped in both directions; the far edge is still a pixel inside the window
    assert w.screen_to_normalized_client(A, -500, 9999) == (0.0, 1.0)
    assert w.normalized_client_to_screen(A, 1.0, 1.0) == (899, 649)

    # Every pixel of an unmoved window survives the round trip exactly
    desk.rects[A] = (-1917, 31, 1366, 701)
    for x in range(-1917, -1917 + 1366):
        assert w.normalized_client_to_screen(A, *w.screen_to_normalized_client(A, x, 400)) == (x, 400)


def test_normalized_mapping_unavailable_windows(desk: FakeDesktop) -> None:
    desk.minimized.add(A)
    desk.rects[B] = (0, 0, 0, 300)
    desk.close(C)
    for hwnd in (A, B, C, None, 0):
        assert w.screen_to_normalized_client(hwnd, 10, 10) is None
        assert w.normalized_client_to_screen(hwnd, 0.5, 0.5) is None


# ---------------------------------------------------------------------------
# Backend broadcast
# ---------------------------------------------------------------------------
def test_broadcast_posts_scaled_coords_to_every_window(desk: FakeDesktop) -> None:
    b = w.Win32InputBackend(PlaybackMode.BACKGROUND, A, (B, C))
    for ev in _click(0.0, 0.25, 0.5):
        b.dispatch(ev)
    b.dispatch(_ev(EventType.KEY_DOWN, vk=0x41))
    b.dispatch(_ev(EventType.KEY_UP, vk=0x41))
    for hwnd, client in ((A, (200, 300)), (B, (100, 150)), (C, (400, 600))):
        lp = w.make_lparam(*client)
        assert desk.to(hwnd) == [
            (w.WM_MOUSEMOVE, lp),
            (w.WM_LBUTTONDOWN, lp),
            (w.WM_MOUSEMOVE, lp),
            (w.WM_LBUTTONUP, lp),
            (w.WM_KEYDOWN, 1),
            (w.WM_KEYUP, 1 | (1 << 30) | (1 << 31)),
        ]


def test_release_all_held_covers_every_window(desk: FakeDesktop) -> None:
    b = w.Win32InputBackend(PlaybackMode.BACKGROUND, A, (B,))
    b.dispatch(_click(0.0, 0.5, 0.5)[0])
    b.dispatch(_ev(EventType.KEY_DOWN, vk=0x41))
    desk.posts.clear()
    b.release_all_held()
    for hwnd, client in ((A, (400, 300)), (B, (200, 150))):
        assert [m for m, _lp in desk.to(hwnd)] == [w.WM_LBUTTONUP, w.WM_KEYUP]
        assert desk.to(hwnd)[0][1] == w.make_lparam(*client)
    desk.posts.clear()
    b.release_all_held()
    assert desk.posts == []


def test_events_without_rel_coords_reach_only_the_primary(desk: FakeDesktop) -> None:
    b = w.Win32InputBackend(PlaybackMode.BACKGROUND, A, (B,))
    for kind in (EventType.MOUSE_MOVE, EventType.MOUSE_DOWN, EventType.MOUSE_UP):
        b.dispatch(_ev(kind, x=110, y=70, button="left"))
    b.dispatch(_ev(EventType.MOUSE_SCROLL, x=110, y=70, dy=1))
    assert desk.to(B) == []
    assert desk.to(A, w.WM_LBUTTONDOWN, w.WM_LBUTTONUP) == [
        (w.WM_LBUTTONDOWN, w.make_lparam(10, 20)),
        (w.WM_LBUTTONUP, w.make_lparam(10, 20)),
    ]
    assert len(desk.to(A, w.WM_MOUSEWHEEL)) == 1

    # ... but a drag that began inside and ended outside must not leave a follower's button stuck
    desk.posts.clear()
    b.dispatch(_click(0.0, 0.5, 0.5)[0])
    b.dispatch(_ev(EventType.MOUSE_UP, x=5, y=5, button="left"))
    assert desk.to(B, w.WM_LBUTTONUP) == [(w.WM_LBUTTONUP, w.make_lparam(200, 150))]
    assert desk.to(A, w.WM_LBUTTONUP) == [(w.WM_LBUTTONUP, w.make_lparam(-95, -45))]


def test_inactive_windows_are_skipped_and_released(desk: FakeDesktop) -> None:
    b = w.Win32InputBackend(PlaybackMode.BACKGROUND, A, (B, C))
    down, up = _click(0.0, 0.5, 0.5)
    b.dispatch(down)
    desk.minimized.add(B)
    desk.close(C)
    desk.posts.clear()
    b.dispatch(up)
    assert [m for m, _ in desk.to(B)] == [w.WM_LBUTTONUP]  # released, no hover move
    assert len(desk.to(A)) == 2

    # Still minimized: nothing at all. Restored: takes part again, without a stray release
    desk.posts.clear()
    b.dispatch(down)
    assert desk.to(B) == []
    desk.minimized.clear()
    b.dispatch(up)
    assert desk.to(B) == []
    b.dispatch(down)
    assert [m for m, _ in desk.to(B)] == [w.WM_MOUSEMOVE, w.WM_LBUTTONDOWN]


def test_click_follows_moved_primary_and_applies_offset(desk: FakeDesktop) -> None:
    b = w.Win32InputBackend(PlaybackMode.BACKGROUND, A)
    desk.rects[A] = (500, 500, 800, 600)
    b.dispatch_to(A, _click(0.0, 0.5, 0.5)[0], (3, -2))
    assert desk.to(A, w.WM_LBUTTONDOWN) == [(w.WM_LBUTTONDOWN, w.make_lparam(403, 298))]


# ---------------------------------------------------------------------------
# Player
# ---------------------------------------------------------------------------
def _play(events: list[MacroEvent], cfg: PlaybackConfig, **callbacks) -> player_mod.MacroPlayer:
    done = threading.Event()
    player = player_mod.MacroPlayer(on_finished=lambda _ok: done.set(), **callbacks)
    player._rng = random.Random(7)
    assert player.play(MacroRecording(events=events), cfg)
    assert done.wait(timeout=5.0)
    return player


def _ghost(*followers: int, **kw) -> PlaybackConfig:
    return PlaybackConfig(playback_mode=PlaybackMode.BACKGROUND, target_hwnd=A, follower_hwnds=followers, **kw)


def test_schedule_staggers_windows_but_keeps_pairing_and_order() -> None:
    events = [e for i in range(40) for e in _click(i * 0.05, 0.5, 0.5, hold=0.02)]
    player = player_mod.MacroPlayer()
    plan = player._schedule(events, 1.0, 0.02, 3)
    assert plan == sorted(plan)
    per_window = [[(when, idx) for when, idx, win in plan if win == n] for n in range(3)]
    for times in per_window:
        assert [idx for _when, idx in times] == list(range(len(events)))
        for (down, i), (up, _j) in zip(times[::2], times[1::2]):
            assert up - down == pytest.approx(0.02)
            assert 0.0 <= down - events[i].timestamp <= 0.02
    assert all(a[0] != b[0] for a, b in zip(per_window[0], per_window[1]))

    # Without jitter the windows act together, primary first
    assert [(idx, win) for _t, idx, win in player._schedule(events[:2], 1.0, 0.0, 2)] == [(0, 0), (0, 1), (1, 0), (1, 1)]


def test_player_broadcasts_with_own_pixel_jitter_per_window(desk: FakeDesktop) -> None:
    progress: list[int] = []
    events = [e for i in range(20) for e in _click(i * 0.004, 0.5, 0.5, hold=0.002)]
    _play(events, _ghost(B, jitter_pos_px=5), on_progress=lambda p: progress.append(p.event_index))
    offsets = {}
    for hwnd, (cx, cy) in ((A, (400, 300)), (B, (200, 150))):
        downs = [lp for _m, lp in desk.to(hwnd, w.WM_LBUTTONDOWN)]
        assert downs == [lp for _m, lp in desk.to(hwnd, w.WM_LBUTTONUP)]  # a click never turns into a drag
        offsets[hwnd] = [((lp & 0xFFFF) - cx, (lp >> 16) - cy) for lp in downs]
        assert len(downs) == 20 and all(abs(dx) <= 5 and abs(dy) <= 5 for dx, dy in offsets[hwnd])
    assert offsets[A] != offsets[B]
    assert progress == list(range(len(events)))  # once per event, not once per window


def test_player_continues_on_remaining_windows_and_reports(desk: FakeDesktop) -> None:
    reports: list[tuple[int, ...]] = []

    def lose_primary(p) -> None:
        if p.event_index == 1:
            desk.rects.pop(A, None)

    events = [e for i in range(3) for e in _click(i * 0.02, 0.5, 0.5)]
    player = _play(events, _ghost(B), on_progress=lose_primary, on_inactive_targets=reports.append)
    assert player.stop_reason is None
    assert reports == [(A,)]
    assert len(desk.to(B, w.WM_LBUTTONDOWN)) == 3
    assert len(desk.to(A, w.WM_LBUTTONDOWN)) == 1


@pytest.mark.parametrize(
    ("minimize", "reason"),
    [(True, player_mod.STOP_TARGET_MINIMIZED), (False, player_mod.STOP_TARGET_CLOSED)],
)
def test_player_stops_when_every_window_is_lost(desk: FakeDesktop, minimize: bool, reason: str) -> None:
    def lose_all(p) -> None:
        if p.event_index != 1:
            return
        desk.rects.pop(A, None)
        desk.minimized.add(B) if minimize else desk.rects.pop(B, None)

    down, up = _click(0.0, 0.5, 0.5, hold=0.04)
    events = [down, _ev(EventType.KEY_DOWN, 0.02, vk=0x41), up]
    player = _play(events, _ghost(B, loop_mode=LoopMode.INFINITE), on_progress=lose_all)
    assert player.stop_reason == reason
    if minimize:
        # Lost while holding the button: released on abort
        assert [m for m, _ in desk.to(B)] == [w.WM_MOUSEMOVE, w.WM_LBUTTONDOWN, w.WM_LBUTTONUP]


# ---------------------------------------------------------------------------
# Ghost Shield
# ---------------------------------------------------------------------------
@pytest.fixture(scope="module")
def app() -> QApplication:
    return QApplication.instance() or QApplication([])


@pytest.fixture
def placed(desk: FakeDesktop, monkeypatch) -> list[int]:
    """Replace the native placement; records which targets a shield was placed over."""
    calls: list[int] = []

    def place(_shield: int, target: int) -> bool:
        calls.append(target)
        return target in desk.rects and target not in desk.minimized

    monkeypatch.setattr(gs, "make_input_shield", lambda _h: None)
    monkeypatch.setattr(gs, "place_window_over_client", place)
    return calls


def test_ghost_shield_lifecycle(app: QApplication, desk: FakeDesktop, placed: list[int]) -> None:
    ctl = gs.GhostShieldController()
    assert not ctl.is_active and ctl.shielded_hwnds() == ()
    ctl.start((A, B, C))
    assert ctl.is_active and ctl.shielded_hwnds() == (A, B, C)

    flags = ctl._shields[A].windowFlags()
    assert flags & Qt.WindowType.FramelessWindowHint and flags & Qt.WindowType.WindowDoesNotAcceptFocus
    assert flags & Qt.WindowType.WindowType_Mask == Qt.WindowType.Tool
    assert ctl._shields[A].testAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)

    desk.minimized.add(B)
    desk.close(C)
    ctl.sync()
    assert ctl.shielded_hwnds() == (A,)
    desk.minimized.clear()
    desk.rects[C] = (0, 0, 10, 10)  # a recycled HWND is some other window: never shielded again
    ctl.sync()
    assert ctl.shielded_hwnds() == (A, B)

    ctl.stop()
    assert not ctl.is_active and ctl.shielded_hwnds() == ()


def test_user32_signatures_are_declared() -> None:
    # Undeclared functions return a C int, so a returned HWND could compare unequal to its own handle
    hwnd = w.wintypes.HWND
    assert w._user32.GetWindow.restype is hwnd
    assert w._user32.GetWindow.argtypes[0] is hwnd
    assert w._user32.SetWindowPos.argtypes[:2] == (hwnd, hwnd)
    for name in ("GetWindowLongW", "SetWindowLongW", "IsWindowVisible", "GetWindowRect"):
        assert getattr(w._user32, name).argtypes[0] is hwnd


class FakeZOrder(FakeDesktop):
    """Adds a top-to-bottom Z-order with one shield and counts every SetWindowPos."""

    SHIELD = 0xFFFF_F0F0  # above 2**31: breaks comparisons against a signed 32-bit handle

    def __init__(self) -> None:
        super().__init__()
        self.z = [self.SHIELD, C, A, B]
        self.shield_rect = (0, 0, 1, 1)
        self.set_pos: list[int] = []  # flags

    def IsWindowVisible(self, _h):
        return 1

    def GetWindowLongW(self, _h, _i):
        return 0

    def GetWindowRect(self, _h, ref):
        left, top, width, height = self.shield_rect
        r = ref._obj
        r.left, r.top, r.right, r.bottom = left, top, left + width, top + height
        return 1

    def GetWindow(self, h, cmd):
        assert cmd == w.GW_HWNDPREV
        i = self.z.index(_int_handle(h))
        return self.z[i - 1] if i else None

    def SetWindowPos(self, h, after, x, y, cx, cy, flags):
        assert _int_handle(h) == self.SHIELD and flags & w.SWP_NOACTIVATE
        self.set_pos.append(flags)
        if not flags & w.SWP_NOMOVE:
            self.shield_rect = (x, y, cx, cy)
        if not flags & w.SWP_NOZORDER:
            self.z.remove(self.SHIELD)
            self.z.insert(self.z.index(_int_handle(after)) + 1 if _int_handle(after) else 0, self.SHIELD)
        return 1


def test_place_window_over_client_only_restacks_when_needed(monkeypatch) -> None:
    fake = FakeZOrder()
    monkeypatch.setattr(w, "_user32", fake)
    monkeypatch.setattr(w, "_DPI_CONTEXT_FUNCS_AVAILABLE", False)

    assert w.place_window_over_client(fake.SHIELD, A)
    assert fake.z == [C, fake.SHIELD, A, B] and fake.shield_rect == fake.rects[A]
    assert len(fake.set_pos) == 2  # one resize, one restack

    fake.set_pos.clear()
    for _ in range(5):
        assert w.place_window_over_client(fake.SHIELD, A)
    assert fake.set_pos == []  # already in place: untouched

    fake.z = [A, C, fake.SHIELD, B]  # the target was raised to the very top
    assert w.place_window_over_client(fake.SHIELD, A)
    assert fake.z[:2] == [fake.SHIELD, A] and len(fake.set_pos) == 1

    fake.rects[A] = (5, 6, 70, 80)  # moved only: no restack
    assert w.place_window_over_client(fake.SHIELD, A)
    assert fake.shield_rect == (5, 6, 70, 80)
    assert len(fake.set_pos) == 2 and fake.set_pos[-1] & w.SWP_NOZORDER


def test_make_input_shield_styles(monkeypatch) -> None:
    class FakeStyle:
        style = w.WS_EX_TRANSPARENT | w.WS_EX_TOPMOST

        def GetWindowLongW(self, _h, _i):
            return self.style

        def SetWindowLongW(self, _h, _i, value):
            self.style = value

    fake = FakeStyle()
    monkeypatch.setattr(w, "_user32", fake)
    w.make_input_shield(A)
    assert fake.style == w.WS_EX_TOPMOST | w.WS_EX_LAYERED | w.WS_EX_NOACTIVATE | w.WS_EX_TOOLWINDOW


# ---------------------------------------------------------------------------
# Main window
# ---------------------------------------------------------------------------
@pytest.fixture
def window(app: QApplication, placed, desk: FakeDesktop, tmp_path: Path, monkeypatch):
    monkeypatch.setattr(mw, "get_window_title", lambda h: f"Win{h:X}")
    monkeypatch.setattr(mw, "get_root_window_at_point", lambda _x, _y: A)
    win = mw.MacrocorderWindow(tmp_path / "macros", enable_global_hotkeys=False, settings_path=tmp_path / "s.json")
    win.show()
    win.mode_segment.setCurrentIndex(1, animate=False)
    win.sw_dynamic_island.setChecked(False, animate=False)
    yield win
    win.close()
    win.deleteLater()
    app.processEvents()


def _pick(win, hwnd: int, title: str, follower: bool = False) -> None:
    win._picking_follower = follower
    win._on_window_picked(hwnd, title)


def test_follower_picker_labels_duplicates_and_clearing(app: QApplication, window) -> None:
    app.processEvents()
    assert window.add_follower_btn.isVisible()
    height = window.options_card.height()
    window._start_follower_pick()
    assert window.toast_label.text() == "Pick the main window first"
    assert window._window_picker is None

    _pick(window, A, "Growtopia")
    assert window.target_window_lbl.text() == "Growtopia"
    _pick(window, B, "Second", follower=True)
    assert window.target_window_lbl.text() == "Growtopia (+1 follower)"
    for dup in (A, B):
        _pick(window, dup, "dup", follower=True)
        assert window.toast_label.text() == "Window already added"
    _pick(window, C, "Third", follower=True)
    assert window._follower_hwnds == [B, C]
    assert window.target_window_lbl.text() == "Growtopia (+2 followers)"
    assert all(t in window.target_window_lbl.toolTip() for t in ("Growtopia", "Second", "Third"))
    app.processEvents()
    assert window.options_card.height() == height

    menu = window._build_follower_menu()
    actions = {a.text(): a for a in menu.actions() if not a.isSeparator()}
    assert list(actions) == ["Remove Second", "Remove Third", "Clear followers"]
    actions["Remove Second"].trigger()
    assert window._follower_hwnds == [C]
    actions["Clear followers"].trigger()
    assert window._follower_hwnds == [] and window.target_window_lbl.text() == "Growtopia"
    assert not window._build_follower_menu().actions()[-1].isEnabled()

    _pick(window, B, "Second", follower=True)
    _pick(window, C, "Third")  # a new primary starts over
    assert window._target_hwnd == C and window._follower_hwnds == []

    window.mode_segment.setCurrentIndex(0, animate=False)
    assert not window.add_follower_btn.isVisible()


class FakeListener:
    """pynput listener stand-in: no hooks, the test feeds the recorder itself."""

    def __init__(self, **_callbacks) -> None:
        pass

    def start(self) -> None:
        pass

    def stop(self) -> None:
        pass


@pytest.fixture
def recording_window(window, monkeypatch):
    monkeypatch.setattr(recorder_mod.mouse, "Listener", FakeListener)
    monkeypatch.setattr(recorder_mod.keyboard, "Listener", FakeListener)
    monkeypatch.setattr(window._recorder, "_exclude_point_check", None)  # pretend clicks miss the app
    return window


def _click_on_listener_thread(win, x: int, y: int) -> None:
    """One recorded click whose UI signals stay queued until events are processed."""

    def click() -> None:
        for pressed in (True, False):
            win._recorder._handle_click(x, y, recorder_mod.mouse.Button.left, pressed)

    listener = threading.Thread(target=click)
    listener.start()
    listener.join()


def _assert_timeline_matches(win, count: int) -> None:
    assert len(win._current_recording.events) == count
    assert win.timeline_panel._recording is win._current_recording
    assert win.timeline_panel.list_widget.count() == count
    assert win.timeline_panel._row_to_event_index == list(range(count))


def test_events_queued_at_stop_are_not_recorded_twice(app: QApplication, recording_window) -> None:
    win = recording_window
    _pick(win, A, "Growtopia")
    win.toggle_record()
    _click_on_listener_thread(win, 300, 350)
    app.processEvents()
    _assert_timeline_matches(win, 2)

    _click_on_listener_thread(win, 500, 350)  # still queued when recording stops
    win.toggle_record()
    _assert_timeline_matches(win, 4)
    late = _ev(EventType.MOUSE_DOWN, x=1, y=1, button="left")
    win._bg_on_event(late)  # listener thread that got here only after stop()
    win._signals.event_captured.emit(late, 4, win._record_session)
    app.processEvents()
    _assert_timeline_matches(win, 4)
    # Events the UI never handled live still got their window-relative position
    assert [(e.rel_x, e.rel_y) for e in win._current_recording.events] == [(0.25, 0.5)] * 2 + [(0.5, 0.5)] * 2


def test_queued_events_do_not_leak_into_the_next_recording(app: QApplication, recording_window) -> None:
    win = recording_window
    win.toggle_record()
    _click_on_listener_thread(win, 300, 350)
    win.toggle_record()
    first = win._current_recording
    win.toggle_record()  # restarted before the UI got to the first session's events
    _click_on_listener_thread(win, 700, 350)
    app.processEvents()
    assert [e.x for e in win._current_recording.events] == [700, 700]
    _assert_timeline_matches(win, 2)
    win.toggle_record()
    app.processEvents()
    assert [e.x for e in win._current_recording.events] == [700, 700]
    _assert_timeline_matches(win, 2)
    assert [e.x for e in first.events] == [300, 300]


def test_recorded_events_get_relative_coords_off_the_hook_thread(app: QApplication, window, monkeypatch) -> None:
    window._live_session = 1
    real_rect, callers = mw.get_client_rect_screen, set()
    monkeypatch.setattr(
        mw, "get_client_rect_screen", lambda h: (callers.add(threading.get_ident()), real_rect(h))[1]
    )

    def captured(x: int, y: int) -> MacroEvent:
        ev = _ev(EventType.MOUSE_DOWN, x=x, y=y, button="left")
        listener = threading.Thread(target=window._bg_on_event, args=(ev,))
        listener.start()
        listener.join()
        assert ev.rel_x is None  # the listener thread only hands the event over
        app.processEvents()
        assert window._current_recording.events[-1] is ev
        return ev

    assert captured(300, 350).rel_x is None  # no target picked
    _pick(window, A, "Growtopia")
    ev = captured(300, 350)
    assert (ev.x, ev.y, ev.rel_x, ev.rel_y) == (300, 350, 0.25, 0.5)
    assert captured(99, 350).rel_x is None  # outside the client area
    monkeypatch.setattr(mw, "get_root_window_at_point", lambda _x, _y: B)
    assert captured(300, 350).rel_x is None  # another window covers the target there
    assert callers == {threading.get_ident()}


def test_ghost_playback_fills_a_copy_and_shields_targets(app: QApplication, window, desk: FakeDesktop) -> None:
    _pick(window, A, "Growtopia")
    _pick(window, B, "Second", follower=True)
    # An old macro: one click inside the target, one outside of it
    events = [
        _ev(kind, t, x=x, y=350, button="left")
        for t, kind, x in (
            (0.0, EventType.MOUSE_DOWN, 300), (0.01, EventType.MOUSE_UP, 300),
            (0.02, EventType.MOUSE_DOWN, 5), (0.5, EventType.MOUSE_UP, 5),
        )
    ]
    window._current_recording = MacroRecording(events=events)
    before = [replace(e) for e in events]
    window.toggle_play()
    assert window._ghost_shield.shielded_hwnds() == (A, B)
    deadline = threading.Event()
    for _ in range(100):
        if len(desk.to(A, w.WM_LBUTTONDOWN)) == 2:
            break
        deadline.wait(0.01)
    window._on_emergency_stop()
    assert not window._ghost_shield.is_active
    app.processEvents()

    assert window._current_recording.events == before  # never mutated
    assert [lp for _m, lp in desk.to(A, w.WM_LBUTTONDOWN)] == [w.make_lparam(200, 300), w.make_lparam(-95, 300)]
    assert [lp for _m, lp in desk.to(B, w.WM_LBUTTONDOWN)] == [w.make_lparam(100, 150)]
    assert len(desk.to(A, w.WM_LBUTTONUP)) == 2


def test_target_controls_are_locked_during_playback(app: QApplication, window, monkeypatch) -> None:
    _pick(window, A, "Growtopia")
    _pick(window, B, "Second", follower=True)
    menu = window._build_follower_menu()  # opened just before playback starts by hotkey
    window._start_follower_pick()
    assert window._window_picker.isVisible()
    window._current_recording = MacroRecording(events=_click(0.0, 0.5, 0.5, hold=2.0))
    buttons = (window.pick_window_btn, window.add_follower_btn)
    assert all(b.isEnabled() for b in buttons)

    window.toggle_play()
    assert not window._window_picker.isVisible()
    assert not any(b.isEnabled() for b in buttons)
    for action in menu.actions():
        action.trigger()
    _pick(window, C, "Third")
    _pick(window, C, "Third", follower=True)
    window._start_window_pick()
    assert not window._window_picker.isVisible()
    assert (window._target_hwnd, window._follower_hwnds) == (A, [B])

    window.toggle_play()
    app.processEvents()
    assert all(b.isEnabled() for b in buttons)
    window._clear_followers()
    assert window._follower_hwnds == []


def test_ghost_shield_can_be_disabled(app: QApplication, window) -> None:
    assert AppSettings.from_dict({}).ghost_shield is True
    window._settings = AppSettings.from_dict({"ghost_shield": False})
    _pick(window, A, "Growtopia")
    window._current_recording = MacroRecording(events=_click(0.0, 0.5, 0.5, hold=0.3))
    window.toggle_play()
    assert not window._ghost_shield.is_active
    window.toggle_play()
    app.processEvents()


def test_partial_and_total_target_loss_is_reported(window, desk: FakeDesktop) -> None:
    _pick(window, A, "Growtopia")
    _pick(window, B, "Second", follower=True)
    window._playing_targets = (A, B)
    desk.close(B)
    window._ui_on_play_inactive_targets((B,))
    assert "still playing on 1" in window.toast_label.text()
    assert window._playing_detail().endswith("1/2 win")
    assert window.target_window_lbl.text() == "Growtopia"
    desk.close(A)
    window._ui_on_play_target_lost(player_mod.STOP_TARGET_CLOSED)
    assert "all target windows were closed" in window.toast_label.text()
    assert window._target_hwnd is None


def test_pins_get_relative_coords_until_dragged(app: QApplication, window) -> None:
    def rel() -> tuple[float | None, float | None]:
        ev = window._current_recording.events[0]
        return (ev.rel_x, ev.rel_y)

    # Placed before any target is picked, then filled in by the pick
    window._target_overlay.load_targets([ClickTarget(x=300, y=350)])
    assert rel() == (None, None)
    _pick(window, A, "Growtopia")
    assert rel() == (0.25, 0.5)
    _pick(window, C, "Other")  # the pin is outside C
    assert rel() == (None, None)

    # A saved relative position wins over the pin's old screen position: the pin is drawn where
    # Ghost BG will click, both when a target is already known and when it is picked later ...
    def pin_pos() -> tuple[int, int]:
        tgt = window._target_overlay.targets[0]
        ev = window._current_recording.events[0]
        assert (ev.x, ev.y) == (tgt.x, tgt.y)
        return (tgt.x, tgt.y)

    saved = ClickTarget(x=300, y=350, rel_x=0.9, rel_y=0.9)
    window._target_overlay.load_targets([saved])
    assert pin_pos() == (300, 350)  # no window given: old screen position
    window._target_overlay.load_targets([saved], C)
    assert pin_pos() == (1440, 1780)
    _pick(window, A, "Growtopia")
    assert pin_pos() == (820, 590)
    center = window._target_overlay._pins[0].logical_center()
    assert abs(center.x() - 820) <= 1 and abs(center.y() - 590) <= 1  # offscreen: scale 1
    assert rel() == (0.9, 0.9)
    assert saved.x == 300
    # ... until the user drags the pin somewhere else
    pin = window._target_overlay._pins[0]
    start = QPointF(pin.frameGeometry().center())
    for kind, pos, btn in (
        (QEvent.Type.MouseButtonPress, start, Qt.MouseButton.LeftButton),
        (QEvent.Type.MouseMove, start + QPointF(5, 5), Qt.MouseButton.NoButton),
    ):
        app.sendEvent(pin, QMouseEvent(kind, QPointF(5, 5), pos, btn, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier))
    assert pin.target.rel_x is None
    assert rel() != (0.9, 0.9)


# ---------------------------------------------------------------------------
# Auto-target: the window under Target Pin #1
# ---------------------------------------------------------------------------
@pytest.fixture
def pin_window(window, monkeypatch):
    """`window` with two pins over A, no target, and alerts / finder calls recorded."""
    window.asked, window.beeps, window.exes = [], [], {A: r"C:\G\Game.exe", B: r"C:\G\Other.exe"}

    def find(x, y, is_excluded):
        window.asked.append((x, y, is_excluded))
        return window.under_pin

    window.under_pin = A
    monkeypatch.setattr(mw, "find_window_at_point_excluding", find)
    monkeypatch.setattr(mw, "get_window_exe_path", lambda h: window.exes.get(h))
    monkeypatch.setattr(mw, "warning_beep", lambda: window.beeps.append(1))
    window._target_overlay.load_targets([ClickTarget(x=300, y=350), ClickTarget(x=500, y=350)])
    yield window
    window._on_emergency_stop()


@pytest.mark.parametrize("start", ["toggle_play", "_on_hotkey_play"])
def test_unknown_window_under_pin_1_needs_a_second_press(pin_window, desk: FakeDesktop, start) -> None:
    win = pin_window
    getattr(win, start)()
    assert win.asked == [(300, 350, win._is_own_window)]
    assert not win._player.is_playing and desk.posts == [] and win.beeps == [1]
    assert win._target_hwnd == A and win.target_window_lbl.text() == "Win1000"
    assert win.toast_label.text() == "Ghost target: Win1000 — press Play again to start"
    def rel() -> list:
        return [(e.rel_x, e.rel_y) for e in win._current_recording.events[::2]]

    assert rel() == [(None, None)] * 2
    assert win._target_exe == win._compile_targets("x").target_exe == ""  # not confirmed yet

    getattr(win, start)()
    assert win._player.is_playing and win._playing_config.target_hwnd == A
    assert len(win.asked) == len(win.beeps) == 1 and rel() == [(0.25, 0.5), (0.5, 0.5)]
    assert win._current_recording.target_exe == win._compile_targets("x").target_exe == "game.exe"


def test_window_of_the_remembered_program_starts_right_away(pin_window, desk: FakeDesktop) -> None:
    win = pin_window
    _pick(win, C, "Game")
    win.exes[C] = win.exes[A]
    _pick(win, C, "Game")
    desk.close(C)  # the game was restarted: new window, same program
    win.toggle_play()
    assert win._player.is_playing and win._playing_config.target_hwnd == A and win.beeps == []
    assert win.toast_label.text() == "Ghost target: Win1000"
    win._on_emergency_stop()

    # Another program under the pin, twice: an ignored suggestion is not remembered
    desk.close(A)
    win.under_pin = B
    for _ in range(2):
        win.toggle_play()
        assert win._target_hwnd == B and not win._player.is_playing and win._target_exe == "game.exe"
        rect = desk.rects.pop(B)
        assert win._compile_targets("x").target_exe == ""
        desk.rects[B] = rect
        win._target_hwnd = None


def test_nothing_is_stored_relative_to_an_unconfirmed_window(pin_window) -> None:
    win = pin_window
    win.toggle_play()
    assert win._target_hwnd == A and win._target_unconfirmed
    rec = MacroRecording(events=[_ev(EventType.MOUSE_DOWN, x=300, y=350, button="left")])
    event = rec.events[0]
    win._add_relative_coords(event)  # what recording does with every captured event
    assert (event.rel_x, event.rel_y) == (None, None)
    assert win._with_relative_coords(rec).events[0].rel_x is None  # e.g. published to followers
    assert win._compile_targets("x").targets[0].rel_x is None

    _pick(win, A, "Game")
    win._add_relative_coords(event)
    assert (event.rel_x, event.rel_y) == (0.25, 0.5)


@pytest.mark.parametrize("path", [None, r"C:\Windows\System32\ApplicationFrameHost.exe"])
def test_unreadable_or_shared_programs_never_match(pin_window, desk: FakeDesktop, path) -> None:
    win = pin_window
    win.exes[A] = win.exes[C] = path
    _pick(win, C, "Picked")
    desk.close(C)
    win.toggle_play()
    assert win._target_hwnd == A and not win._player.is_playing


def test_saved_macro_knows_its_program(pin_window, desk: FakeDesktop, tmp_path: Path) -> None:
    win = pin_window
    _pick(win, A, "Game")
    win._save_targets_layout("pins")
    path = tmp_path / "macros" / "pins.json"
    assert win._storage.load(path).target_exe == "game.exe"
    assert "target_exe" not in MacroRecording().to_dict()

    for exe, starts in (("game.exe", True), ("", False), ("other.exe", False)):
        rec = win._storage.load(path)
        rec.target_exe = exe
        win._storage.save(rec, path)
        win._target_hwnd, win._target_exe = None, "game.exe"  # the loaded macro decides, not the last pick
        win._load_macro_file(path)
        win.toggle_play()
        assert win._player.is_playing is starts, exe
        win._on_emergency_stop()


def test_host_playback_never_auto_picks(pin_window) -> None:
    win = pin_window
    command = SyncCommand("id", MacroRecording(events=_click(0.0, 0.5, 0.5, hold=5.0)), PlaybackConfig())
    win._play_from_host(command)
    assert win.asked == [] and win._target_hwnd is None and not win._player.is_playing
    assert "no target picked" in win.toast_label.text()
    win.toggle_play()  # suggested, but not confirmed
    win._play_from_host(command)
    assert win._target_hwnd == A and not win._player.is_playing and "no target picked" in win.toast_label.text()
    _pick(win, A, "Game")
    win._play_from_host(command)
    assert win._player.is_playing


@pytest.mark.parametrize("foreground", [A, None])
def test_alert_reaches_the_user_when_the_game_covers_the_window(pin_window, monkeypatch, foreground) -> None:
    win = pin_window
    monkeypatch.setattr(mw, "get_window_process_id", {A: 1, B: os.getpid()}.get)
    front = [B]  # e.g. the settings or a dialog of this process
    monkeypatch.setattr(mw, "get_foreground_window", lambda: front[0])
    win._alert("working in Macrocorder")
    assert win._notice_popup is None and win.beeps == [1]

    front[0] = foreground
    assert win.isVisible() and not win.isMinimized()
    win._on_hotkey_play()
    assert win._notice_popup.isVisible() and len(win.beeps) == 2
    assert win._notice_popup.label.text() == "Ghost target: Win1000 — press Play again to start"

    win._notice_popup.hide()
    win._hud.show_playing("Loop 1", "1×")
    win._alert("in the HUD")
    assert not win._notice_popup.isVisible() and win._hud.notice_lbl.text() == "in the HUD"


def test_alert_reaches_the_user_when_the_window_is_hidden(app: QApplication, pin_window, monkeypatch) -> None:
    win = pin_window
    monkeypatch.setattr(mw, "get_foreground_window", lambda: int(win.winId()))
    win._alert("shown in the main window")
    assert win._notice_popup is None and win.beeps == [1]

    win.showMinimized()
    win.toggle_play()
    popup = win._notice_popup
    assert popup.isVisible() and popup.label.text() == win.toast_label.text()
    assert popup._timer.isActive() and popup._timer.interval() == 2500
    flags = popup.windowFlags()
    for flag in ("WindowStaysOnTopHint", "WindowDoesNotAcceptFocus", "WindowTransparentForInput"):
        assert flags & getattr(Qt.WindowType, flag)
    assert popup.testAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
    popup.hide()

    hud = win._hud
    hud.show_playing("Loop 1", "1×")
    center = hud.geometry().center()
    win._set_follow_host(True)
    win._on_hotkey_play()
    assert not popup.isVisible() and hud.notice_lbl.text() == mw.HOTKEYS_OFF_TEXT
    assert hud.notice_lbl.isVisible() and not hud.status_lbl.isVisible()
    assert hud.notice_lbl.width() >= hud.notice_lbl.sizeHint().width()
    assert abs(hud.geometry().center().x() - center.x()) <= 1
    hud._notice_timer.timeout.emit()
    assert hud.status_lbl.isVisible() and not hud.notice_lbl.isVisible() and hud.width() == hud.PILL_WIDTH
    win._set_follow_host(False)


def test_play_without_a_window_under_pin_1_or_without_pins(window, monkeypatch) -> None:
    asked = []
    monkeypatch.setattr(mw, "find_window_at_point_excluding", lambda *a: asked.append(a))
    window._current_recording = MacroRecording(events=_click(0.0, 0.5, 0.5))
    window.toggle_play()
    assert asked == [] and "click Pick Window" in window.toast_label.text()
    window._target_overlay.load_targets([ClickTarget(x=300, y=350)])
    window.toggle_play()
    assert len(asked) == 1 and not window._player.is_playing and window._target_hwnd is None
    assert "click Pick Window" in window.toast_label.text()


def test_auto_target_skips_own_windows(window, monkeypatch) -> None:
    own = int(window.winId())
    pids = {A: os.getpid(), own: 1, B: 1}  # A: e.g. a pin, shield or dialog of this process
    monkeypatch.setattr(mw, "get_window_process_id", pids.get)
    monkeypatch.setattr(
        mw, "find_window_at_point_excluding", lambda _x, _y, skip: next((h for h in (own, A, B) if not skip(h)), None)
    )
    window._target_overlay.load_targets([ClickTarget(x=1100, y=300)])
    window.toggle_play()
    assert window._target_hwnd == B
    window._on_emergency_stop()


def test_find_window_at_point_excluding(desk: FakeDesktop, monkeypatch) -> None:
    overlay, gone, shell = 0x4000, 0x5000, 0x6000
    desk.rects = {overlay: (0, 0, 3000, 3000), shell: (0, 0, 3000, 3000), A: (100, 50, 800, 600), B: (-500, 0, 2000, 1000)}
    frames = {A: (99, 20, 802, 631)}  # title bar and 1 px border; the invisible border is not in it
    classes = {shell: "Progman"}
    styles = {overlay: w.WS_EX_LAYERED | w.WS_EX_TRANSPARENT}
    desk.GetWindowLongW = lambda h, _index: styles.get(_int_handle(h), 0)
    monkeypatch.setattr(w, "get_visible_frame", frames.get)
    monkeypatch.setattr(w, "get_window_class", lambda h: classes.get(h, "Game"))
    monkeypatch.setattr(w, "list_app_windows", lambda: [gone, overlay, shell, A, B])
    find = w.find_window_at_point_excluding
    assert find(100, 50, lambda _h: False) == A  # topmost; left / top edges are inside
    assert find(905, 300, lambda _h: False) == B  # only in A's invisible border
    assert find(300, 30, lambda _h: False) is None  # A's title bar: not the window behind it
    assert find(300, 30, lambda h: h == A) == B
    assert find(-500, 999, lambda _h: False) == B
    assert find(100, 50, lambda _h: True) is None
    assert find(2500, 2500, lambda _h: False) is None
    for name in ("Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd"):
        classes[shell] = name
        assert find(2500, 2500, lambda _h: False) is None


def test_title_bar_is_found_without_dwm(desk: FakeDesktop, monkeypatch) -> None:
    desk.rects = {A: (100, 50, 800, 600), B: (-500, 0, 2000, 1000)}
    outer = {A: (92, 20, 908, 658)}

    def window_rect(h, ref):
        if _int_handle(h) not in outer:
            return 0
        ref._obj.left, ref._obj.top, ref._obj.right, ref._obj.bottom = outer[_int_handle(h)]
        return 1

    desk.GetWindowRect = window_rect
    desk.GetWindowLongW = lambda _h, _index: 0
    monkeypatch.setattr(w, "get_window_class", lambda _h: "Game")
    monkeypatch.setattr(w, "list_app_windows", lambda: [A, B])
    # The fake handles make the real DwmGetWindowAttribute fail
    assert w.get_visible_frame(A) == (92, 20, 816, 638) and w.get_visible_frame(B) is None
    find = w.find_window_at_point_excluding
    assert find(300, 30, lambda _h: False) is None  # A's title bar
    assert find(300, 300, lambda _h: False) == A
    assert find(1000, 300, lambda _h: False) == B
