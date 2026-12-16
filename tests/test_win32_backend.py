"""Win32InputBackend dispatch tests for Ghost BG (PostMessageW) and Snap-Back modes.

All user32 calls are replaced by a recording fake, so nothing touches the real desktop.
"""

from __future__ import annotations

import ctypes
import sys

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Win32 backend tests")

from macrocorder.core import win32_input as w  # noqa: E402
from macrocorder.core.models import EventType, MacroEvent, PlaybackMode  # noqa: E402

TARGET = 0x1000
CHILD = 0x2000
USER_CURSOR = (500, 600)
SCAN_A = 0x1E


def _int_handle(h) -> int:
    value = getattr(h, "value", h)
    return int(value or 0)


class FakeUser32:
    """Records every call the backend makes into user32."""

    def __init__(self) -> None:
        self.calls: list[tuple] = []
        self.cursor = USER_CURSOR

    # --- SendInput path ---
    def SendInput(self, n, arr, _size):
        for i in range(n):
            inp = arr[i]
            if inp.type == w.INPUT_MOUSE:
                self.calls.append(("mouse", inp.mi.dwFlags, inp.mi.mouseData, inp.mi.dx, inp.mi.dy))
            else:
                self.calls.append(("key", inp.ki.wVk, inp.ki.wScan, inp.ki.dwFlags))
        return n

    def GetSystemMetrics(self, idx):
        return {w.SM_XVIRTUALSCREEN: 0, w.SM_YVIRTUALSCREEN: 0,
                w.SM_CXVIRTUALSCREEN: 1001, w.SM_CYVIRTUALSCREEN: 1001}[idx]

    def VkKeyScanW(self, _ch):
        return -1  # no VK for this character -> backend falls back to WM_CHAR / unicode

    def MapVirtualKeyW(self, vk, _map_type):
        return SCAN_A if vk == 0x41 else 0

    def GetCursorPos(self, ref):
        pt = ref._obj
        pt.x, pt.y = self.cursor
        return 1

    def SetCursorPos(self, x, y):
        self.calls.append(("setcursor", x, y))
        self.cursor = (x, y)
        return 1

    # --- PostMessageW path ---
    def PostMessageW(self, hwnd, msg, wparam, lparam):
        self.calls.append(("post", _int_handle(hwnd), msg, wparam, lparam))
        return 1

    def of(self, kind: str) -> list[tuple]:
        return [c for c in self.calls if c[0] == kind]


@pytest.fixture
def fake(monkeypatch) -> FakeUser32:
    fu = FakeUser32()
    monkeypatch.setattr(w, "_user32", fu)
    # Child-control resolution: everything lands on CHILD, client = screen - (10, 20)
    monkeypatch.setattr(w, "resolve_child_at_point", lambda _t, x, y: (CHILD, int(x) - 10, int(y) - 20))
    monkeypatch.setattr(w, "_PHYS_TO_LOGICAL_AVAILABLE", False)
    return fu


def _ev(kind: EventType, **kw) -> MacroEvent:
    return MacroEvent(timestamp=0.0, event_type=kind, **kw)


def _norm(v: int) -> int:
    return int(round(v * 65535 / 1000))


ABS_MOVE = w.MOUSEEVENTF_MOVE | w.MOUSEEVENTF_ABSOLUTE | w.MOUSEEVENTF_VIRTUALDESK


# ---------------------------------------------------------------------------
# Ghost BG (PostMessageW)
# ---------------------------------------------------------------------------
def test_background_click_drag_sequence_and_lparam(fake: FakeUser32) -> None:
    b = w.Win32InputBackend(PlaybackMode.BACKGROUND, TARGET)
    b.dispatch(_ev(EventType.MOUSE_DOWN, x=110, y=220, button="left"))
    b.dispatch(_ev(EventType.MOUSE_MOVE, x=150, y=260))
    b.dispatch(_ev(EventType.MOUSE_UP, x=150, y=260, button="left"))
    b.dispatch(_ev(EventType.MOUSE_MOVE, x=160, y=270))

    lp1 = (200 << 16) | 100
    lp2 = (240 << 16) | 140
    lp3 = (250 << 16) | 150
    assert lp1 == w.make_lparam(100, 200)
    assert fake.calls == [
        ("post", CHILD, w.WM_MOUSEMOVE, 0, lp1),
        ("post", CHILD, w.WM_LBUTTONDOWN, w.MK_LBUTTON, lp1),
        ("post", CHILD, w.WM_MOUSEMOVE, w.MK_LBUTTON, lp2),  # drag move carries button state
        ("post", CHILD, w.WM_MOUSEMOVE, w.MK_LBUTTON, lp2),
        ("post", CHILD, w.WM_LBUTTONUP, 0, lp2),
        ("post", CHILD, w.WM_MOUSEMOVE, 0, lp3),
    ]
    # The real cursor is never touched and no SendInput happens
    assert not fake.of("mouse") and not fake.of("setcursor")


def test_background_negative_client_coords_pack_as_16bit(fake: FakeUser32) -> None:
    b = w.Win32InputBackend(PlaybackMode.BACKGROUND, TARGET)
    b.dispatch(_ev(EventType.MOUSE_DOWN, x=5, y=10, button="right"))  # client (-5, -10)
    lp = (0xFFF6 << 16) | 0xFFFB
    assert fake.calls[1] == ("post", CHILD, w.WM_RBUTTONDOWN, w.MK_RBUTTON, lp)


@pytest.mark.parametrize(
    ("button", "mk", "xid"),
    [("x1", w.MK_XBUTTON1, w.XBUTTON1), ("x2", w.MK_XBUTTON2, w.XBUTTON2)],
)
def test_background_xbutton_wparam(fake: FakeUser32, button: str, mk: int, xid: int) -> None:
    b = w.Win32InputBackend(PlaybackMode.BACKGROUND, TARGET)
    b.dispatch(_ev(EventType.MOUSE_DOWN, x=20, y=30, button=button))
    b.dispatch(_ev(EventType.MOUSE_UP, x=20, y=30, button=button))
    posts = [(c[2], c[3]) for c in fake.of("post")]
    assert posts == [
        (w.WM_MOUSEMOVE, 0),
        (w.WM_XBUTTONDOWN, mk | (xid << 16)),
        (w.WM_MOUSEMOVE, mk),
        (w.WM_XBUTTONUP, xid << 16),
    ]


def test_background_scroll_screen_lparam_and_int16_clamp(fake: FakeUser32) -> None:
    b = w.Win32InputBackend(PlaybackMode.BACKGROUND, TARGET)
    b.dispatch(_ev(EventType.MOUSE_SCROLL, x=300, y=400, dy=-1))
    b.dispatch(_ev(EventType.MOUSE_SCROLL, x=300, y=400, dx=2))
    b.dispatch(_ev(EventType.MOUSE_SCROLL, x=300, y=400, dy=1000))   # 120000 -> clamp 0x7FFF
    b.dispatch(_ev(EventType.MOUSE_SCROLL, x=300, y=400, dy=-1000))  # -120000 -> clamp -0x8000
    screen_lp = (400 << 16) | 300  # wheel lParam uses *screen* coordinates
    assert fake.of("post") == [
        ("post", CHILD, w.WM_MOUSEWHEEL, ((-120) & 0xFFFF) << 16, screen_lp),
        ("post", CHILD, w.WM_MOUSEHWHEEL, 240 << 16, screen_lp),
        ("post", CHILD, w.WM_MOUSEWHEEL, 0x7FFF << 16, screen_lp),
        ("post", CHILD, w.WM_MOUSEWHEEL, 0x8000 << 16, screen_lp),
    ]


def test_background_keys_go_to_last_control(fake: FakeUser32) -> None:
    b = w.Win32InputBackend(PlaybackMode.BACKGROUND, TARGET)
    b.dispatch(_ev(EventType.KEY_DOWN, key="a", vk=0x41))  # no click yet -> top-level target
    b.dispatch(_ev(EventType.MOUSE_DOWN, x=50, y=60, button="left"))
    b.dispatch(_ev(EventType.MOUSE_UP, x=50, y=60, button="left"))
    b.dispatch(_ev(EventType.KEY_UP, key="a", vk=0x41))
    b.dispatch(_ev(EventType.KEY_DOWN, key="\u00e9", char="\u00e9"))  # no vk -> WM_CHAR

    down_lp = 1 | (SCAN_A << 16)
    up_lp = down_lp | (1 << 30) | (1 << 31)
    posts = fake.of("post")
    assert posts[0] == ("post", TARGET, w.WM_KEYDOWN, 0x41, down_lp)
    assert posts[-2] == ("post", CHILD, w.WM_KEYUP, 0x41, up_lp)
    assert posts[-1] == ("post", CHILD, w.WM_CHAR, 0xE9, 1)


def test_background_release_all_held(fake: FakeUser32) -> None:
    b = w.Win32InputBackend(PlaybackMode.BACKGROUND, TARGET)
    b.dispatch(_ev(EventType.MOUSE_DOWN, x=110, y=220, button="left"))
    b.dispatch(_ev(EventType.KEY_DOWN, key="a", vk=0x41))
    fake.calls.clear()

    b.release_all_held()
    lp = w.make_lparam(100, 200)
    assert fake.calls == [
        ("post", CHILD, w.WM_LBUTTONUP, 0, lp),
        ("post", CHILD, w.WM_KEYUP, 0x41, 1 | (SCAN_A << 16) | (1 << 30) | (1 << 31)),
    ]
    # Nothing left held: a second release is a no-op, and no SendInput / cursor moves happened
    fake.calls.clear()
    b.release_all_held()
    assert fake.calls == []


def test_background_without_target_posts_nothing(fake: FakeUser32) -> None:
    b = w.Win32InputBackend(PlaybackMode.BACKGROUND, None)
    b.dispatch(_ev(EventType.MOUSE_DOWN, x=1, y=2, button="left"))
    b.dispatch(_ev(EventType.KEY_DOWN, key="a", vk=0x41))
    assert fake.calls == []


# ---------------------------------------------------------------------------
# Snap-Back (SendInput + cursor restore)
# ---------------------------------------------------------------------------
def test_snap_back_click_restores_cursor_and_skips_idle_moves(fake: FakeUser32) -> None:
    b = w.Win32InputBackend(PlaybackMode.SNAP_BACK)
    b.dispatch(_ev(EventType.MOUSE_MOVE, x=10, y=10))  # no button held -> skipped
    assert fake.calls == []

    b.dispatch(_ev(EventType.MOUSE_DOWN, x=100, y=200, button="left"))
    b.dispatch(_ev(EventType.MOUSE_UP, x=100, y=200, button="left"))
    assert fake.calls == [
        ("mouse", ABS_MOVE, 0, _norm(100), _norm(200)),
        ("mouse", w.MOUSEEVENTF_LEFTDOWN, 0, 0, 0),
        ("mouse", ABS_MOVE, 0, _norm(100), _norm(200)),
        ("mouse", w.MOUSEEVENTF_LEFTUP, 0, 0, 0),
        ("setcursor", *USER_CURSOR),
    ]


def test_snap_back_replays_drag_moves_while_held(fake: FakeUser32) -> None:
    b = w.Win32InputBackend(PlaybackMode.SNAP_BACK)
    b.dispatch(_ev(EventType.MOUSE_DOWN, x=100, y=100, button="left"))
    b.dispatch(_ev(EventType.MOUSE_MOVE, x=200, y=150))
    b.dispatch(_ev(EventType.MOUSE_MOVE, x=300, y=200))
    b.dispatch(_ev(EventType.MOUSE_UP, x=300, y=200, button="left"))
    b.dispatch(_ev(EventType.MOUSE_MOVE, x=400, y=400))  # released again -> skipped

    moves = [(c[3], c[4]) for c in fake.of("mouse") if c[1] == ABS_MOVE]
    assert moves == [
        (_norm(100), _norm(100)),
        (_norm(200), _norm(150)),
        (_norm(300), _norm(200)),
        (_norm(300), _norm(200)),
    ]
    assert fake.calls[-1] == ("setcursor", *USER_CURSOR)
    assert len(fake.of("setcursor")) == 1


def test_snap_back_xbutton_mouse_data(fake: FakeUser32) -> None:
    b = w.Win32InputBackend(PlaybackMode.SNAP_BACK)
    b.dispatch(_ev(EventType.MOUSE_DOWN, x=1, y=1, button="x2"))
    b.dispatch(_ev(EventType.MOUSE_UP, x=1, y=1, button="x2"))
    buttons = [(c[1], c[2]) for c in fake.of("mouse") if c[1] != ABS_MOVE]
    assert buttons == [(w.MOUSEEVENTF_XDOWN, w.XBUTTON2), (w.MOUSEEVENTF_XUP, w.XBUTTON2)]


def test_snap_back_abort_releases_and_restores_cursor(fake: FakeUser32) -> None:
    b = w.Win32InputBackend(PlaybackMode.SNAP_BACK)
    b.dispatch(_ev(EventType.MOUSE_DOWN, x=100, y=200, button="left"))
    b.dispatch(_ev(EventType.KEY_DOWN, key="a", vk=0x41))
    fake.calls.clear()

    b.release_all_held()  # player abort path
    assert fake.calls == [
        ("mouse", w.MOUSEEVENTF_LEFTUP, 0, 0, 0),
        ("key", 0x41, SCAN_A, w.KEYEVENTF_KEYUP),
        ("setcursor", *USER_CURSOR),
    ]
    fake.calls.clear()
    b.release_all_held()
    assert fake.calls == []


# ---------------------------------------------------------------------------
# Ghost BG DPI conversion (mocked; not verified against real DPI-unaware apps)
# ---------------------------------------------------------------------------
class FakeDpiUser32:
    PREV_CTX = 0x111
    TARGET_CTX = 0x222

    def __init__(self) -> None:
        self.thread_ctx = self.PREV_CTX
        self.ctx_during_screen_to_client: list[int] = []
        self.set_calls: list[int] = []

    def GetWindowDpiAwarenessContext(self, _hwnd):
        return self.TARGET_CTX

    def SetThreadDpiAwarenessContext(self, ctx):
        prev, self.thread_ctx = self.thread_ctx, ctx
        self.set_calls.append(ctx)
        return prev

    def PhysicalToLogicalPointForPerMonitorDPI(self, _hwnd, ref):
        pt = ref._obj
        pt.x, pt.y = int(pt.x / 1.5), int(pt.y / 1.5)  # 150% scaling, DPI-unaware target
        return 1

    def ScreenToClient(self, _hwnd, ref):
        self.ctx_during_screen_to_client.append(self.thread_ctx)
        pt = ref._obj
        pt.x, pt.y = pt.x - 100, pt.y - 50
        return 1

    def ChildWindowFromPointEx(self, _hwnd, _pt, _flags):
        return None


def test_resolve_child_uses_target_dpi_context_and_restores(monkeypatch) -> None:
    fu = FakeDpiUser32()
    monkeypatch.setattr(w, "_user32", fu)
    monkeypatch.setattr(w, "_DPI_CONTEXT_FUNCS_AVAILABLE", True)
    monkeypatch.setattr(w, "_PHYS_TO_LOGICAL_AVAILABLE", True)

    hwnd, cx, cy = w.resolve_child_at_point(TARGET, 600, 300)
    assert (hwnd, cx, cy) == (TARGET, 400 - 100, 200 - 50)
    assert set(fu.ctx_during_screen_to_client) == {FakeDpiUser32.TARGET_CTX}
    assert fu.set_calls == [FakeDpiUser32.TARGET_CTX, FakeDpiUser32.PREV_CTX]
    assert fu.thread_ctx == FakeDpiUser32.PREV_CTX


def test_resolve_child_without_dpi_apis_is_plain_conversion(monkeypatch) -> None:
    fu = FakeDpiUser32()
    monkeypatch.setattr(w, "_user32", fu)
    monkeypatch.setattr(w, "_DPI_CONTEXT_FUNCS_AVAILABLE", False)
    monkeypatch.setattr(w, "_PHYS_TO_LOGICAL_AVAILABLE", False)

    assert w.resolve_child_at_point(TARGET, 600, 300) == (TARGET, 500, 250)
    assert fu.set_calls == []
    assert w.physical_to_target_screen_point(TARGET, 600, 300) == (600, 300)


class FakeDpiPostUser32(FakeDpiUser32):
    def __init__(self) -> None:
        super().__init__()
        self.posts: list[tuple] = []

    def PostMessageW(self, hwnd, msg, wparam, lparam):
        self.posts.append((self.thread_ctx, _int_handle(hwnd), msg, wparam, lparam))
        return 1


def test_background_post_runs_under_target_dpi_context(monkeypatch) -> None:
    fu = FakeDpiPostUser32()
    monkeypatch.setattr(w, "_user32", fu)
    monkeypatch.setattr(w, "_DPI_CONTEXT_FUNCS_AVAILABLE", True)
    monkeypatch.setattr(w, "_PHYS_TO_LOGICAL_AVAILABLE", True)

    b = w.Win32InputBackend(PlaybackMode.BACKGROUND, TARGET)
    b.dispatch(_ev(EventType.MOUSE_DOWN, x=600, y=300, button="left"))
    # Converted exactly once: physical (600, 300) -> logical (400, 200) -> client (300, 150)
    lp = w.make_lparam(300, 150)
    assert fu.posts == [
        (FakeDpiUser32.TARGET_CTX, TARGET, w.WM_MOUSEMOVE, 0, lp),
        (FakeDpiUser32.TARGET_CTX, TARGET, w.WM_LBUTTONDOWN, w.MK_LBUTTON, lp),
    ]
    assert fu.thread_ctx == FakeDpiUser32.PREV_CTX  # restored after every post


def test_get_window_process_id(monkeypatch) -> None:
    class FakePid:
        def GetWindowThreadProcessId(self, hwnd, ref):
            ref._obj.value = 4242 if _int_handle(hwnd) == TARGET else 0
            return 77 if _int_handle(hwnd) == TARGET else 0

    monkeypatch.setattr(w, "_user32", FakePid())
    assert w.get_window_process_id(TARGET) == 4242
    assert w.get_window_process_id(CHILD) is None
    assert w.get_window_process_id(0) is None


def test_ctypes_byref_obj_available() -> None:
    # The fakes rely on CArgObject._obj to write through byref() pointers.
    pt = w.wintypes.POINT(1, 2)
    assert ctypes.byref(pt)._obj is pt
