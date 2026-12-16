"""Native Windows Win32 input synthesis, DPI awareness, and DWM styling helpers."""

from __future__ import annotations

import ctypes
import sys
from ctypes import wintypes
from dataclasses import dataclass, field
from typing import Callable, Protocol

from macrocorder.core.models import EventType, MacroEvent, PlaybackMode

IS_WINDOWS = sys.platform == "win32"


class InputBackend(Protocol):
    """Protocol for dispatching recorded macro events."""

    def dispatch(self, event: MacroEvent) -> None: ...
    def release_all_held(self) -> None: ...


# --- Win32 Constants ---
INPUT_MOUSE = 0
INPUT_KEYBOARD = 1

MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_MIDDLEDOWN = 0x0020
MOUSEEVENTF_MIDDLEUP = 0x0040
MOUSEEVENTF_XDOWN = 0x0080
MOUSEEVENTF_XUP = 0x0100
MOUSEEVENTF_WHEEL = 0x0800
MOUSEEVENTF_HWHEEL = 0x1000
MOUSEEVENTF_VIRTUALDESK = 0x4000
MOUSEEVENTF_ABSOLUTE = 0x8000

XBUTTON1 = 0x0001
XBUTTON2 = 0x0002
WHEEL_DELTA = 120

KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004
KEYEVENTF_SCANCODE = 0x0008

SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79

MAPVK_VK_TO_VSC = 0

# Window messages used by the background (PostMessageW) dispatch mode
WM_KEYDOWN = 0x0100
WM_KEYUP = 0x0101
WM_CHAR = 0x0102
WM_MOUSEMOVE = 0x0200
WM_LBUTTONDOWN = 0x0201
WM_LBUTTONUP = 0x0202
WM_RBUTTONDOWN = 0x0204
WM_RBUTTONUP = 0x0205
WM_MBUTTONDOWN = 0x0207
WM_MBUTTONUP = 0x0208
WM_MOUSEWHEEL = 0x020A
WM_XBUTTONDOWN = 0x020B
WM_XBUTTONUP = 0x020C
WM_MOUSEHWHEEL = 0x020E

MK_LBUTTON = 0x0001
MK_RBUTTON = 0x0002
MK_MBUTTON = 0x0010
MK_XBUTTON1 = 0x0020
MK_XBUTTON2 = 0x0040

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

GA_ROOT = 2
GW_HWNDPREV = 3
GW_OWNER = 4
HWND_TOP = 0
HWND_TOPMOST = -1
HWND_NOTOPMOST = -2
GWL_EXSTYLE = -20
WS_EX_TOPMOST = 0x00000008
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_LAYERED = 0x00080000
WS_EX_NOACTIVATE = 0x08000000
SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010
SWP_FRAMECHANGED = 0x0020
DWMWA_CLOAKED = 14
DWMWA_EXTENDED_FRAME_BOUNDS = 9
MB_ICONWARNING = 0x30
# Desktop and taskbars: never a Ghost BG target
SHELL_WINDOW_CLASSES = frozenset({"Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd"})
CWP_SKIPINVISIBLE = 0x0001
CWP_SKIPDISABLED = 0x0002
CWP_SKIPTRANSPARENT = 0x0004

# button -> (down message, up message, MK_* state flag, XBUTTON id for wParam high word)
_BUTTON_MESSAGES: dict[str, tuple[int, int, int, int]] = {
    "left": (WM_LBUTTONDOWN, WM_LBUTTONUP, MK_LBUTTON, 0),
    "right": (WM_RBUTTONDOWN, WM_RBUTTONUP, MK_RBUTTON, 0),
    "middle": (WM_MBUTTONDOWN, WM_MBUTTONUP, MK_MBUTTON, 0),
    "x1": (WM_XBUTTONDOWN, WM_XBUTTONUP, MK_XBUTTON1, XBUTTON1),
    "x2": (WM_XBUTTONDOWN, WM_XBUTTONUP, MK_XBUTTON2, XBUTTON2),
}


def _clamp_int16(value: int) -> int:
    """Clamp to the signed 16-bit range used by the wheel-delta high word of wParam."""
    return max(-0x8000, min(0x7FFF, int(value)))


def make_lparam(lo: int, hi: int) -> int:
    """Pack two 16-bit values into a mouse-message lParam: ((hi & 0xFFFF) << 16) | (lo & 0xFFFF)."""
    return ((int(hi) & 0xFFFF) << 16) | (int(lo) & 0xFFFF)

# Virtual-key codes that require KEYEVENTF_EXTENDEDKEY on Windows
EXTENDED_VKS = {
    0x21,  # Page Up
    0x22,  # Page Down
    0x23,  # End
    0x24,  # Home
    0x25,  # Left
    0x26,  # Up
    0x27,  # Right
    0x28,  # Down
    0x2D,  # Insert
    0x2E,  # Delete
    0x5B,  # Left Win
    0x5C,  # Right Win
    0x5D,  # Apps
    0x6F,  # Numpad Divide
    0x90,  # Num Lock
    0xA3,  # Right Ctrl
    0xA5,  # Right Alt
}

# Fallback VK mapping when only a canonical key name is available
KEY_NAME_TO_VK: dict[str, int] = {
    "backspace": 0x08,
    "tab": 0x09,
    "enter": 0x0D,
    "shift": 0xA0,
    "shift_l": 0xA0,
    "shift_r": 0xA1,
    "ctrl": 0xA2,
    "ctrl_l": 0xA2,
    "ctrl_r": 0xA3,
    "alt": 0xA4,
    "alt_l": 0xA4,
    "alt_r": 0xA5,
    "alt_gr": 0xA5,
    "pause": 0x13,
    "caps_lock": 0x14,
    "esc": 0x1B,
    "space": 0x20,
    "page_up": 0x21,
    "page_down": 0x22,
    "end": 0x23,
    "home": 0x24,
    "left": 0x25,
    "up": 0x26,
    "right": 0x27,
    "down": 0x28,
    "print_screen": 0x2C,
    "insert": 0x2D,
    "delete": 0x2E,
    "cmd": 0x5B,
    "cmd_l": 0x5B,
    "cmd_r": 0x5C,
    "menu": 0x5D,
    "num_lock": 0x90,
    "scroll_lock": 0x91,
    **{f"f{i}": 0x6F + i for i in range(1, 25)},
}


if IS_WINDOWS:
    ULONG_PTR = ctypes.c_uint64 if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_uint32

    class MOUSEINPUT(ctypes.Structure):
        _fields_ = [
            ("dx", wintypes.LONG),
            ("dy", wintypes.LONG),
            ("mouseData", wintypes.DWORD),
            ("dwFlags", wintypes.DWORD),
            ("time", wintypes.DWORD),
            ("dwExtraInfo", ULONG_PTR),
        ]

    class KEYBDINPUT(ctypes.Structure):
        _fields_ = [
            ("wVk", wintypes.WORD),
            ("wScan", wintypes.WORD),
            ("dwFlags", wintypes.DWORD),
            ("time", wintypes.DWORD),
            ("dwExtraInfo", ULONG_PTR),
        ]

    class HARDWAREINPUT(ctypes.Structure):
        _fields_ = [
            ("uMsg", wintypes.DWORD),
            ("wParamL", wintypes.WORD),
            ("wParamH", wintypes.WORD),
        ]

    class _INPUT_UNION(ctypes.Union):
        _fields_ = [
            ("mi", MOUSEINPUT),
            ("ki", KEYBDINPUT),
            ("hi", HARDWAREINPUT),
        ]

    class INPUT(ctypes.Structure):
        _anonymous_ = ("_union",)
        _fields_ = [
            ("type", wintypes.DWORD),
            ("_union", _INPUT_UNION),
        ]

    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _user32.SendInput.argtypes = (wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int)
    _user32.SendInput.restype = wintypes.UINT
    _user32.GetSystemMetrics.argtypes = (ctypes.c_int,)
    _user32.GetSystemMetrics.restype = ctypes.c_int
    _user32.MapVirtualKeyW.argtypes = (wintypes.UINT, wintypes.UINT)
    _user32.MapVirtualKeyW.restype = wintypes.UINT
    _user32.SetCursorPos.argtypes = (ctypes.c_int, ctypes.c_int)
    _user32.SetCursorPos.restype = wintypes.BOOL
    _user32.GetCursorPos.argtypes = (ctypes.POINTER(wintypes.POINT),)
    _user32.GetCursorPos.restype = wintypes.BOOL
    _user32.WindowFromPoint.argtypes = (wintypes.POINT,)
    _user32.WindowFromPoint.restype = wintypes.HWND
    _user32.GetForegroundWindow.argtypes = ()
    _user32.GetForegroundWindow.restype = wintypes.HWND
    _user32.GetAncestor.argtypes = (wintypes.HWND, wintypes.UINT)
    _user32.GetAncestor.restype = wintypes.HWND
    _user32.GetWindowTextLengthW.argtypes = (wintypes.HWND,)
    _user32.GetWindowTextLengthW.restype = ctypes.c_int
    _user32.GetWindowTextW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
    _user32.GetWindowTextW.restype = ctypes.c_int
    _user32.GetClassNameW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
    _user32.GetClassNameW.restype = ctypes.c_int
    _user32.MessageBeep.argtypes = (wintypes.UINT,)
    _user32.MessageBeep.restype = wintypes.BOOL
    _user32.IsWindow.argtypes = (wintypes.HWND,)
    _user32.IsWindow.restype = wintypes.BOOL
    _user32.ScreenToClient.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.POINT))
    _user32.ScreenToClient.restype = wintypes.BOOL
    _user32.ClientToScreen.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.POINT))
    _user32.ClientToScreen.restype = wintypes.BOOL
    _user32.GetClientRect.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.RECT))
    _user32.GetClientRect.restype = wintypes.BOOL
    _user32.GetWindowRect.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.RECT))
    _user32.GetWindowRect.restype = wintypes.BOOL
    _user32.GetWindow.argtypes = (wintypes.HWND, wintypes.UINT)
    _user32.GetWindow.restype = wintypes.HWND
    _user32.IsWindowVisible.argtypes = (wintypes.HWND,)
    _user32.IsWindowVisible.restype = wintypes.BOOL
    # Only used for GWL_EXSTYLE, which is 32 bits wide on 64-bit Windows as well
    _user32.GetWindowLongW.argtypes = (wintypes.HWND, ctypes.c_int)
    _user32.GetWindowLongW.restype = wintypes.LONG
    _user32.SetWindowLongW.argtypes = (wintypes.HWND, ctypes.c_int, wintypes.LONG)
    _user32.SetWindowLongW.restype = wintypes.LONG
    _user32.SetWindowPos.argtypes = (
        wintypes.HWND,
        wintypes.HWND,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.UINT,
    )
    _user32.SetWindowPos.restype = wintypes.BOOL
    _user32.ChildWindowFromPointEx.argtypes = (wintypes.HWND, wintypes.POINT, wintypes.UINT)
    _user32.ChildWindowFromPointEx.restype = wintypes.HWND
    _user32.PostMessageW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
    _user32.PostMessageW.restype = wintypes.BOOL
    _user32.IsIconic.argtypes = (wintypes.HWND,)
    _user32.IsIconic.restype = wintypes.BOOL
    _user32.GetWindowThreadProcessId.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
    _user32.GetWindowThreadProcessId.restype = wintypes.DWORD

    _WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    _user32.EnumWindows.argtypes = (_WNDENUMPROC, wintypes.LPARAM)
    _user32.EnumWindows.restype = wintypes.BOOL

    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    _kernel32.OpenProcess.restype = wintypes.HANDLE
    _kernel32.QueryFullProcessImageNameW.argtypes = (
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.LPWSTR,
        ctypes.POINTER(wintypes.DWORD),
    )
    _kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
    _kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    _kernel32.CloseHandle.restype = wintypes.BOOL

    # Per-thread DPI context APIs (Windows 10 1607+); absent on older Windows.
    _DPI_CONTEXT_FUNCS_AVAILABLE = all(
        hasattr(_user32, name)
        for name in ("GetWindowDpiAwarenessContext", "SetThreadDpiAwarenessContext")
    )
    if _DPI_CONTEXT_FUNCS_AVAILABLE:
        _user32.GetWindowDpiAwarenessContext.argtypes = (wintypes.HWND,)
        _user32.GetWindowDpiAwarenessContext.restype = ctypes.c_void_p
        _user32.SetThreadDpiAwarenessContext.argtypes = (ctypes.c_void_p,)
        _user32.SetThreadDpiAwarenessContext.restype = ctypes.c_void_p
    _PHYS_TO_LOGICAL_AVAILABLE = hasattr(_user32, "PhysicalToLogicalPointForPerMonitorDPI")
    if _PHYS_TO_LOGICAL_AVAILABLE:
        _user32.PhysicalToLogicalPointForPerMonitorDPI.argtypes = (
            wintypes.HWND,
            ctypes.POINTER(wintypes.POINT),
        )
        _user32.PhysicalToLogicalPointForPerMonitorDPI.restype = wintypes.BOOL


def enable_per_monitor_dpi_awareness() -> None:
    """Enable Windows Per-Monitor V2 DPI awareness so mouse coordinates match exact physical pixels."""
    if not IS_WINDOWS:
        return
    try:
        # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = (DPI_AWARENESS_CONTEXT)-4
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
        return
    except Exception:
        pass
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
        return
    except Exception:
        pass
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass


def apply_dwm_window_effects(hwnd: int, dark_mode: bool = True) -> None:
    """Apply subtle Windows 11 DWM rounded corners & dark-mode hint to a native window."""
    if not IS_WINDOWS or not hwnd:
        return
    try:
        dwmapi = ctypes.windll.dwmapi
        # DWMWA_USE_IMMERSIVE_DARK_MODE = 20
        dark_val = ctypes.c_int(1 if dark_mode else 0)
        dwmapi.DwmSetWindowAttribute(
            wintypes.HWND(hwnd), 20, ctypes.byref(dark_val), ctypes.sizeof(dark_val)
        )
        # DWMWA_WINDOW_CORNER_PREFERENCE = 33, DWMWCP_ROUND = 2
        corner_pref = ctypes.c_int(2)
        dwmapi.DwmSetWindowAttribute(
            wintypes.HWND(hwnd), 33, ctypes.byref(corner_pref), ctypes.sizeof(corner_pref)
        )
    except Exception:
        pass


def set_window_click_through(hwnd: int, click_through: bool) -> None:
    """Toggle Win32 WS_EX_TRANSPARENT so clicks pass directly through an overlay window."""
    if not IS_WINDOWS or not hwnd:
        return
    try:
        style = int(_user32.GetWindowLongW(wintypes.HWND(hwnd), GWL_EXSTYLE))
        if click_through:
            style |= WS_EX_LAYERED | WS_EX_TRANSPARENT
        else:
            style &= ~WS_EX_TRANSPARENT
        _user32.SetWindowLongW(wintypes.HWND(hwnd), GWL_EXSTYLE, style)
        _user32.SetWindowPos(
            wintypes.HWND(hwnd),
            0,
            0,
            0,
            0,
            0,
            SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED,
        )
    except Exception:
        pass


def get_window_center_physical(hwnd: int) -> tuple[int, int] | None:
    """Return the exact physical desktop pixel center (x, y) of a Win32 window."""
    if not IS_WINDOWS or not hwnd:
        return None
    try:
        rect = wintypes.RECT()
        if _user32.GetWindowRect(wintypes.HWND(hwnd), ctypes.byref(rect)):
            return ((rect.left + rect.right) // 2, (rect.top + rect.bottom) // 2)
    except Exception:
        pass
    return None


def move_window_center_physical(hwnd: int, x: int, y: int) -> bool:
    """Put the center of an own window on a physical desktop pixel, whatever the monitor scaling."""
    if not IS_WINDOWS or not hwnd:
        return False
    try:
        # Entering a monitor with other scaling resizes the window, which shifts its center: correct once
        for _ in range(2):
            rect = wintypes.RECT()
            if not _user32.GetWindowRect(wintypes.HWND(hwnd), ctypes.byref(rect)):
                return False
            if ((rect.left + rect.right) // 2, (rect.top + rect.bottom) // 2) == (x, y):
                return True
            left = x - (rect.right - rect.left) // 2
            top = y - (rect.bottom - rect.top) // 2
            flags = SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE
            if not _user32.SetWindowPos(wintypes.HWND(hwnd), None, left, top, 0, 0, flags):
                return False
        return True
    except Exception:
        return False


def get_cursor_pos() -> tuple[int, int]:
    """Return the current physical cursor position (GetCursorPos)."""
    if not IS_WINDOWS:
        return (0, 0)
    pt = wintypes.POINT()
    if _user32.GetCursorPos(ctypes.byref(pt)):
        return (int(pt.x), int(pt.y))
    return (0, 0)


def get_window_title(hwnd: int) -> str:
    """Return a window's caption text (GetWindowTextW), or an empty string."""
    if not IS_WINDOWS or not hwnd:
        return ""
    try:
        length = max(0, int(_user32.GetWindowTextLengthW(wintypes.HWND(hwnd))))
        buf = ctypes.create_unicode_buffer(length + 1)
        _user32.GetWindowTextW(wintypes.HWND(hwnd), buf, length + 1)
        return buf.value
    except Exception:
        return ""


def get_window_class(hwnd: int) -> str:
    """Return a window's class name (GetClassNameW), or an empty string."""
    if not IS_WINDOWS or not hwnd:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(257)
        _user32.GetClassNameW(wintypes.HWND(hwnd), buf, len(buf))
        return buf.value
    except Exception:
        return ""


def get_foreground_window() -> int | None:
    """Return the HWND the user is working in, or None (e.g. while the focus changes)."""
    if not IS_WINDOWS:
        return None
    try:
        return int(_user32.GetForegroundWindow() or 0) or None
    except Exception:
        return None


def warning_beep() -> None:
    """Play the system warning sound without waiting for it."""
    if IS_WINDOWS:
        try:
            _user32.MessageBeep(MB_ICONWARNING)
        except Exception:
            pass


def get_root_window_at_point(x: int, y: int) -> int | None:
    """Return the top-level HWND under physical screen point (x, y), or None."""
    if not IS_WINDOWS:
        return None
    try:
        hwnd = _user32.WindowFromPoint(wintypes.POINT(int(x), int(y)))
        if not hwnd:
            return None
        return int(_user32.GetAncestor(hwnd, GA_ROOT) or hwnd)
    except Exception:
        return None


def get_window_at_point(x: int, y: int) -> tuple[int, str] | None:
    """Return (top-level HWND, title) of the window under physical screen point (x, y)."""
    root = get_root_window_at_point(x, y)
    return None if root is None else (root, get_window_title(root))


def is_window_valid(hwnd: int | None) -> bool:
    """True when `hwnd` still names an existing window (IsWindow)."""
    if not IS_WINDOWS or not hwnd:
        return False
    try:
        return bool(_user32.IsWindow(wintypes.HWND(int(hwnd))))
    except Exception:
        return False


def is_window_minimized(hwnd: int | None) -> bool:
    """True when `hwnd` is minimized (IsIconic)."""
    if not IS_WINDOWS or not hwnd:
        return False
    try:
        return bool(_user32.IsIconic(wintypes.HWND(int(hwnd))))
    except Exception:
        return False


def get_window_process_id(hwnd: int | None) -> int | None:
    """Return the PID that owns `hwnd` (GetWindowThreadProcessId), or None."""
    if not IS_WINDOWS or not hwnd:
        return None
    try:
        pid = wintypes.DWORD(0)
        if not _user32.GetWindowThreadProcessId(wintypes.HWND(int(hwnd)), ctypes.byref(pid)):
            return None
        return int(pid.value) or None
    except Exception:
        return None


def get_window_exe_path(hwnd: int | None) -> str | None:
    """Full path of the .exe that owns `hwnd`, or None.

    Asks only for the image name with the least privileged access right
    (PROCESS_QUERY_LIMITED_INFORMATION) and closes the handle right away.
    """
    pid = get_window_process_id(hwnd)
    if pid is None:
        return None
    handle = _kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return None
    try:
        size = wintypes.DWORD(32768)
        buf = ctypes.create_unicode_buffer(size.value)
        if not _kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            return None
        return buf.value or None
    finally:
        _kernel32.CloseHandle(handle)


def list_app_windows() -> list[int]:
    """Visible, unowned, non-tool top-level windows of all processes, topmost first."""
    if not IS_WINDOWS:
        return []
    found: list[int] = []

    def visit(hwnd, _lparam) -> bool:
        try:
            if is_window_on_screen(hwnd):
                handle = wintypes.HWND(hwnd)
                style = int(_user32.GetWindowLongW(handle, GWL_EXSTYLE))
                if not _user32.GetWindow(handle, GW_OWNER) and not style & WS_EX_TOOLWINDOW:
                    found.append(int(hwnd))
        except Exception:
            pass  # e.g. a window that just closed; an exception must not end the enumeration
        return True

    _user32.EnumWindows(_WNDENUMPROC(visit), 0)
    return found


def find_window_at_point_excluding(x: int, y: int, is_excluded: Callable[[int], bool]) -> int | None:
    """Topmost app window whose client area contains physical screen point (x, y), or None.

    Looks below the windows for which `is_excluded(hwnd)` is True and below click-through
    overlays, which WindowFromPoint cannot do for pins that take mouse input themselves. A point
    on a window's title bar or visible border finds nothing: not the window hidden behind it.
    """
    for hwnd in list_app_windows():
        client = get_client_rect_screen(hwnd)
        if client is None:
            continue  # just closed or minimized
        in_client = is_point_in_rect(client, x, y)
        if not in_client:
            frame = get_visible_frame(hwnd)
            if frame is None or not is_point_in_rect(frame, x, y):
                continue
        try:
            style = int(_user32.GetWindowLongW(wintypes.HWND(hwnd), GWL_EXSTYLE))
        except Exception:
            continue
        if style & WS_EX_LAYERED and style & WS_EX_TRANSPARENT:
            continue
        if get_window_class(hwnd) in SHELL_WINDOW_CLASSES or is_excluded(hwnd):
            continue
        return hwnd if in_client else None
    return None


class _TargetDpiContext:
    """Temporarily run this thread under the target window's DPI awareness context.

    Macrocorder is per-monitor DPI aware, so ScreenToClient would otherwise yield
    physical client coordinates (the input point must already be in the target's screen
    space, see physical_to_target_screen_point). A DPI-unaware / system-aware target at >100% scaling
    expects logical (virtualized) coordinates in its mouse messages; adopting the
    target's own awareness context makes Windows do that conversion for us. On Windows
    builds without these APIs this is a no-op (physical coordinates are used as before).
    NOTE: not yet verified against real DPI-unaware applications.
    """

    def __init__(self, hwnd: int) -> None:
        self._hwnd = int(hwnd)
        self._previous = None

    def _context(self):
        return _user32.GetWindowDpiAwarenessContext(wintypes.HWND(self._hwnd))

    def __enter__(self) -> "_TargetDpiContext":
        if IS_WINDOWS and _DPI_CONTEXT_FUNCS_AVAILABLE:
            try:
                ctx = self._context()
                if ctx:
                    self._previous = _user32.SetThreadDpiAwarenessContext(ctx) or None
            except Exception:
                self._previous = None
        return self

    def __exit__(self, *_exc) -> None:
        if self._previous is not None:
            try:
                _user32.SetThreadDpiAwarenessContext(self._previous)
            except Exception:
                pass
            self._previous = None


class _PhysicalDpiContext(_TargetDpiContext):
    """Temporarily run this thread per-monitor DPI aware, so window APIs speak physical pixels."""

    def __init__(self) -> None:
        super().__init__(0)

    def _context(self):
        # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2; a no-op where Windows doesn't support it
        return ctypes.c_void_p(-4)


ClientRect = tuple[int, int, int, int]  # (left, top, width, height), physical screen pixels


def get_client_rect_screen(hwnd: int | None) -> ClientRect | None:
    """Client area of `hwnd` as (left, top, width, height) in physical screen pixels.

    None when the window is gone or minimized.
    """
    if not is_window_valid(hwnd) or is_window_minimized(hwnd):
        return None
    try:
        rect = wintypes.RECT()
        origin = wintypes.POINT(0, 0)
        with _PhysicalDpiContext():
            if not _user32.GetClientRect(wintypes.HWND(int(hwnd)), ctypes.byref(rect)):
                return None
            if not _user32.ClientToScreen(wintypes.HWND(int(hwnd)), ctypes.byref(origin)):
                return None
        return (int(origin.x), int(origin.y), int(rect.right - rect.left), int(rect.bottom - rect.top))
    except Exception:
        return None


def get_visible_frame(hwnd: int) -> ClientRect | None:
    """Window rectangle in physical pixels without the invisible resize border around it.

    Includes that border when DWM can't tell: better no window than the one behind a title bar.
    """
    rect = wintypes.RECT()
    try:
        failed = ctypes.windll.dwmapi.DwmGetWindowAttribute(
            wintypes.HWND(hwnd), DWMWA_EXTENDED_FRAME_BOUNDS, ctypes.byref(rect), ctypes.sizeof(rect)
        )
    except Exception:
        failed = True
    if failed:
        try:
            with _PhysicalDpiContext():
                if not _user32.GetWindowRect(wintypes.HWND(hwnd), ctypes.byref(rect)):
                    return None
        except Exception:
            return None
    return (int(rect.left), int(rect.top), int(rect.right - rect.left), int(rect.bottom - rect.top))


def is_point_in_rect(rect: ClientRect, x: int, y: int) -> bool:
    left, top, width, height = rect
    return left <= x < left + width and top <= y < top + height


def normalize_to_rect(rect: ClientRect, x: int, y: int) -> tuple[float, float] | None:
    """Screen point -> (u, v) inside `rect`, clamped to [0, 1]; None for an empty rect."""
    left, top, width, height = rect
    if width <= 0 or height <= 0:
        return None
    return (max(0.0, min(1.0, (x - left) / width)), max(0.0, min(1.0, (y - top) / height)))


def screen_to_normalized_client(hwnd: int | None, x: int, y: int) -> tuple[float, float] | None:
    """Physical screen point -> (u, v) in `hwnd`'s client area, clamped to [0, 1]."""
    rect = get_client_rect_screen(hwnd)
    return None if rect is None else normalize_to_rect(rect, x, y)


def normalized_client_to_screen(hwnd: int | None, u: float, v: float) -> tuple[int, int] | None:
    """(u, v) -> physical screen point, always a pixel inside `hwnd`'s current client area.

    Exact inverse of screen_to_normalized_client for any point inside an unmoved window.
    """
    rect = get_client_rect_screen(hwnd)
    if rect is None:
        return None
    left, top, width, height = rect
    if width <= 0 or height <= 0:
        return None
    px = max(0, min(width - 1, int(round(u * width))))
    py = max(0, min(height - 1, int(round(v * height))))
    return (left + px, top + py)


def is_window_on_screen(hwnd: int | None) -> bool:
    """True when `hwnd` is shown on the current desktop: visible, not minimized and not cloaked.

    Cloaked windows (other virtual desktops, suspended apps) still report as visible.
    """
    if not is_window_valid(hwnd) or is_window_minimized(hwnd):
        return False
    try:
        if not _user32.IsWindowVisible(wintypes.HWND(int(hwnd))):
            return False
        cloaked = wintypes.DWORD(0)
        ctypes.windll.dwmapi.DwmGetWindowAttribute(
            wintypes.HWND(int(hwnd)), DWMWA_CLOAKED, ctypes.byref(cloaked), ctypes.sizeof(cloaked)
        )
        return cloaked.value == 0
    except Exception:
        return False


def make_input_shield(hwnd: int) -> None:
    """Style an own window as a shield: swallows mouse input, never activates, not in Alt+Tab."""
    if not IS_WINDOWS or not hwnd:
        return
    try:
        style = int(_user32.GetWindowLongW(wintypes.HWND(hwnd), GWL_EXSTYLE))
        style |= WS_EX_LAYERED | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW
        style &= ~WS_EX_TRANSPARENT  # click-through would defeat the purpose
        _user32.SetWindowLongW(wintypes.HWND(hwnd), GWL_EXSTYLE, style)
    except Exception:
        pass


def place_window_over_client(hwnd: int, target_hwnd: int) -> bool:
    """Cover `target_hwnd`'s client area with the own window `hwnd`, directly above it in Z-order.

    Never activates either window; does nothing when already in place. Returns False when the
    target currently has no client area on screen.
    """
    rect = get_client_rect_screen(target_hwnd) if is_window_on_screen(target_hwnd) else None
    if rect is None or rect[2] <= 0 or rect[3] <= 0:
        return False
    own = wintypes.HWND(hwnd)
    target = wintypes.HWND(int(target_hwnd))
    try:
        with _PhysicalDpiContext():
            current = wintypes.RECT()
            _user32.GetWindowRect(own, ctypes.byref(current))
            left, top, width, height = rect
            if (current.left, current.top, current.right, current.bottom) != (left, top, left + width, top + height):
                _user32.SetWindowPos(own, None, left, top, width, height, SWP_NOZORDER | SWP_NOACTIVATE)

            above = _user32.GetWindow(target, GW_HWNDPREV)
            if above != hwnd:
                def is_topmost(h) -> bool:
                    return bool(_user32.GetWindowLongW(h, GWL_EXSTYLE) & WS_EX_TOPMOST)

                flags = SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE
                target_topmost = is_topmost(target)
                if is_topmost(own) and not target_topmost:
                    _user32.SetWindowPos(own, wintypes.HWND(HWND_NOTOPMOST), 0, 0, 0, 0, flags)
                if not above:
                    above = HWND_TOPMOST if target_topmost else HWND_TOP
                elif not target_topmost and is_topmost(wintypes.HWND(above)):
                    above = HWND_TOP  # right below the topmost band, without joining it
                _user32.SetWindowPos(own, wintypes.HWND(above), 0, 0, 0, 0, flags)
        return True
    except Exception:
        return False


def resolve_child_at_point(target_hwnd: int, x: int, y: int) -> tuple[int, int, int]:
    """Find the deepest visible child control of `target_hwnd` under screen point (x, y).

    Returns (hwnd, client_x, client_y), client coordinates being relative to that hwnd
    and expressed in the target's own DPI coordinate space (see _TargetDpiContext).
    Falls back to `target_hwnd` itself when no child control covers the point.
    """
    hwnd = int(target_hwnd)
    if not IS_WINDOWS:
        return (hwnd, int(x), int(y))
    lx, ly = physical_to_target_screen_point(hwnd, x, y)
    with _TargetDpiContext(hwnd):
        return _resolve_child_at_point(hwnd, lx, ly)


def physical_to_target_screen_point(hwnd: int, x: int, y: int) -> tuple[int, int]:
    """Convert a physical screen point into `hwnd`'s (possibly DPI-virtualized) screen space.

    Identity for per-monitor-aware targets, at 100% scaling, and on Windows builds that
    lack PhysicalToLogicalPointForPerMonitorDPI (Windows 8.1+).
    """
    if not IS_WINDOWS or not hwnd or not _PHYS_TO_LOGICAL_AVAILABLE:
        return (int(x), int(y))
    try:
        pt = wintypes.POINT(int(x), int(y))
        if _user32.PhysicalToLogicalPointForPerMonitorDPI(wintypes.HWND(int(hwnd)), ctypes.byref(pt)):
            return (int(pt.x), int(pt.y))
    except Exception:
        pass
    return (int(x), int(y))


def _resolve_child_at_point(target_hwnd: int, x: int, y: int) -> tuple[int, int, int]:
    hwnd = target_hwnd
    flags = CWP_SKIPINVISIBLE | CWP_SKIPDISABLED | CWP_SKIPTRANSPARENT
    for _ in range(32):  # guard against pathological window hierarchies
        pt = wintypes.POINT(int(x), int(y))
        if not _user32.ScreenToClient(wintypes.HWND(hwnd), ctypes.byref(pt)):
            break
        child = _user32.ChildWindowFromPointEx(wintypes.HWND(hwnd), pt, flags)
        child_int = int(child) if child else 0
        if not child_int or child_int == hwnd:
            break
        hwnd = child_int
    pt = wintypes.POINT(int(x), int(y))
    if not _user32.ScreenToClient(wintypes.HWND(hwnd), ctypes.byref(pt)):
        return (int(target_hwnd), int(x), int(y))
    return (hwnd, int(pt.x), int(pt.y))


@dataclass(slots=True)
class _BackgroundWindow:
    """Ghost BG state of one target window."""

    root: int
    is_primary: bool
    last_hwnd: int | None = None  # child control that received the last mouse event
    last_client: tuple[int, int] = (0, 0)
    held_buttons: set[str] = field(default_factory=set)
    held_vks: set[int] = field(default_factory=set)


class Win32InputBackend:
    """Low-level Windows input backend with stuck-key safety tracking.

    Dispatch modes (see PlaybackMode):
      * STANDARD   - SendInput; the real cursor follows the macro.
      * SNAP_BACK  - SendInput clicks, but the user's cursor is snapshotted on button
                     down and restored right after button up. Moves are replayed only
                     while a button is held (drags); otherwise they are skipped.
      * BACKGROUND - PostMessageW straight to `target_hwnd` (or the child control under
                     the point); the real cursor and foreground window are untouched.
                     Every event is mirrored onto the `follower_hwnds` as well.

    Ghost BG coordinates: an event with rel_x/rel_y is placed at that fraction of *each*
    window's own client area. An event without them only has a screen position, which is
    meaningless for another window, so it goes to the primary target alone and followers
    skip it (except that a button a follower still holds is released where it last was).
    Keys go to every window.
    """

    def __init__(
        self,
        mode: PlaybackMode = PlaybackMode.STANDARD,
        target_hwnd: int | None = None,
        follower_hwnds: tuple[int, ...] = (),
    ) -> None:
        self._held_buttons: set[str] = set()
        self._held_vks: set[int] = set()
        self._mode = PlaybackMode.STANDARD
        self._target_hwnd: int | None = None
        self._snap_saved_pos: tuple[int, int] | None = None
        self._bg_windows: dict[int, _BackgroundWindow] = {}  # primary first, then followers
        self.configure(mode, target_hwnd, follower_hwnds)

    @property
    def mode(self) -> PlaybackMode:
        return self._mode

    @property
    def target_hwnd(self) -> int | None:
        return self._target_hwnd

    def configure(
        self,
        mode: PlaybackMode,
        target_hwnd: int | None = None,
        follower_hwnds: tuple[int, ...] = (),
    ) -> None:
        """Select the dispatch mode (and background target windows) for the next playback."""
        self._mode = PlaybackMode(mode)
        self._target_hwnd = int(target_hwnd) if target_hwnd else None
        self._snap_saved_pos = None
        self._bg_windows = {}
        for hwnd in (target_hwnd, *follower_hwnds):
            if hwnd and int(hwnd) not in self._bg_windows:
                root = int(hwnd)
                self._bg_windows[root] = _BackgroundWindow(root, is_primary=root == self._target_hwnd)

    def _send(self, *inputs: INPUT) -> None:
        if not IS_WINDOWS or not inputs:
            return
        arr = (INPUT * len(inputs))(*inputs)
        _user32.SendInput(len(inputs), arr, ctypes.sizeof(INPUT))

    def _move_cursor_abs(self, x: int, y: int) -> None:
        if not IS_WINDOWS:
            return
        vx = _user32.GetSystemMetrics(SM_XVIRTUALSCREEN)
        vy = _user32.GetSystemMetrics(SM_YVIRTUALSCREEN)
        vw = max(1, _user32.GetSystemMetrics(SM_CXVIRTUALSCREEN))
        vh = max(1, _user32.GetSystemMetrics(SM_CYVIRTUALSCREEN))

        # Normalize to Windows 0..65535 virtual desktop space
        norm_x = int(round(((x - vx) * 65535) / max(1, vw - 1)))
        norm_y = int(round(((y - vy) * 65535) / max(1, vh - 1)))
        norm_x = max(0, min(65535, norm_x))
        norm_y = max(0, min(65535, norm_y))

        inp = INPUT(type=INPUT_MOUSE)
        inp.mi = MOUSEINPUT(
            dx=norm_x,
            dy=norm_y,
            mouseData=0,
            dwFlags=MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK,
            time=0,
            dwExtraInfo=0,
        )
        self._send(inp)

    def _mouse_button(self, button: str, down: bool) -> None:
        if not IS_WINDOWS:
            return
        btn = (button or "left").lower()
        mouse_data = 0
        if btn == "left":
            flags = MOUSEEVENTF_LEFTDOWN if down else MOUSEEVENTF_LEFTUP
        elif btn == "right":
            flags = MOUSEEVENTF_RIGHTDOWN if down else MOUSEEVENTF_RIGHTUP
        elif btn == "middle":
            flags = MOUSEEVENTF_MIDDLEDOWN if down else MOUSEEVENTF_MIDDLEUP
        elif btn == "x1":
            flags = MOUSEEVENTF_XDOWN if down else MOUSEEVENTF_XUP
            mouse_data = XBUTTON1
        elif btn == "x2":
            flags = MOUSEEVENTF_XDOWN if down else MOUSEEVENTF_XUP
            mouse_data = XBUTTON2
        else:
            flags = MOUSEEVENTF_LEFTDOWN if down else MOUSEEVENTF_LEFTUP

        inp = INPUT(type=INPUT_MOUSE)
        inp.mi = MOUSEINPUT(dx=0, dy=0, mouseData=mouse_data, dwFlags=flags, time=0, dwExtraInfo=0)
        self._send(inp)

        if down:
            self._held_buttons.add(btn)
        else:
            self._held_buttons.discard(btn)

    def _mouse_scroll(self, dx: int, dy: int) -> None:
        if not IS_WINDOWS:
            return
        events: list[INPUT] = []
        if dy:
            inp = INPUT(type=INPUT_MOUSE)
            inp.mi = MOUSEINPUT(
                dx=0,
                dy=0,
                mouseData=ctypes.c_uint32(int(dy) * WHEEL_DELTA).value,
                dwFlags=MOUSEEVENTF_WHEEL,
                time=0,
                dwExtraInfo=0,
            )
            events.append(inp)
        if dx:
            inp = INPUT(type=INPUT_MOUSE)
            inp.mi = MOUSEINPUT(
                dx=0,
                dy=0,
                mouseData=ctypes.c_uint32(int(dx) * WHEEL_DELTA).value,
                dwFlags=MOUSEEVENTF_HWHEEL,
                time=0,
                dwExtraInfo=0,
            )
            events.append(inp)
        if events:
            self._send(*events)

    def _resolve_vk(self, event: MacroEvent) -> int | None:
        if event.vk is not None and 1 <= event.vk <= 254:
            return event.vk
        if event.key:
            key_lower = event.key.lower()
            if key_lower in KEY_NAME_TO_VK:
                return KEY_NAME_TO_VK[key_lower]
            if len(event.key) == 1:
                vk = _user32.VkKeyScanW(ord(event.key)) & 0xFF
                if vk != 0xFF:
                    return vk
        return None

    def _send_key(self, event: MacroEvent, down: bool) -> None:
        if not IS_WINDOWS:
            return
        vk = self._resolve_vk(event)
        if vk is not None:
            scan = _user32.MapVirtualKeyW(vk, MAPVK_VK_TO_VSC)
            flags = 0
            if vk in EXTENDED_VKS:
                flags |= KEYEVENTF_EXTENDEDKEY
            if not down:
                flags |= KEYEVENTF_KEYUP

            inp = INPUT(type=INPUT_KEYBOARD)
            inp.ki = KEYBDINPUT(wVk=vk, wScan=scan, dwFlags=flags, time=0, dwExtraInfo=0)
            self._send(inp)

            if down:
                self._held_vks.add(vk)
            else:
                self._held_vks.discard(vk)
        elif event.char and len(event.char) == 1:
            flags = KEYEVENTF_UNICODE | (0 if down else KEYEVENTF_KEYUP)
            inp = INPUT(type=INPUT_KEYBOARD)
            inp.ki = KEYBDINPUT(wVk=0, wScan=ord(event.char), dwFlags=flags, time=0, dwExtraInfo=0)
            self._send(inp)

    # --- Snap-Back helpers ---------------------------------------------------
    def _restore_snap_cursor(self) -> None:
        saved = self._snap_saved_pos
        self._snap_saved_pos = None
        if saved is not None and IS_WINDOWS:
            _user32.SetCursorPos(int(saved[0]), int(saved[1]))

    def _dispatch_snap_back(self, event: MacroEvent) -> None:
        has_pos = event.x is not None and event.y is not None
        match event.event_type:
            case EventType.MOUSE_MOVE:
                # Between clicks the user's cursor is left alone; while a button is held
                # (a drag) the moves must be replayed or the drag would break.
                if self._held_buttons and has_pos:
                    self._move_cursor_abs(event.x, event.y)
            case EventType.MOUSE_DOWN:
                if self._snap_saved_pos is None:
                    self._snap_saved_pos = get_cursor_pos()
                if has_pos:
                    self._move_cursor_abs(event.x, event.y)
                self._mouse_button(event.button or "left", down=True)
            case EventType.MOUSE_UP:
                if has_pos:
                    self._move_cursor_abs(event.x, event.y)
                self._mouse_button(event.button or "left", down=False)
                if not self._held_buttons:
                    self._restore_snap_cursor()
            case EventType.MOUSE_SCROLL:
                if has_pos and not self._held_buttons:
                    self._snap_saved_pos = get_cursor_pos()
                    self._move_cursor_abs(event.x, event.y)
                    self._mouse_scroll(event.dx, event.dy)
                    self._restore_snap_cursor()
                else:
                    if has_pos:
                        self._move_cursor_abs(event.x, event.y)
                    self._mouse_scroll(event.dx, event.dy)
            case EventType.KEY_DOWN:
                self._send_key(event, down=True)
            case EventType.KEY_UP:
                self._send_key(event, down=False)

    # --- Background (PostMessageW) helpers ----------------------------------
    def _post(self, win: _BackgroundWindow, hwnd: int, msg: int, wparam: int, lparam: int) -> None:
        if not IS_WINDOWS or not hwnd:
            return
        # Coordinates in lParam were already converted into the target's DPI space
        # (physical_to_target_screen_point + ScreenToClient under _TargetDpiContext). Post
        # under that same context too, so the sending thread's awareness matches the
        # target's and no further DPI virtualization can be applied to WM_MOUSE* points.
        with _TargetDpiContext(win.root):
            _user32.PostMessageW(wintypes.HWND(hwnd), msg, wparam, lparam)

    @staticmethod
    def _bg_mk_state(win: _BackgroundWindow) -> int:
        state = 0
        for btn in win.held_buttons:
            info = _BUTTON_MESSAGES.get(btn)
            if info is not None:
                state |= info[2]
        return state

    @staticmethod
    def _has_position(event: MacroEvent) -> bool:
        return (event.x is not None and event.y is not None) or (
            event.rel_x is not None and event.rel_y is not None
        )

    @staticmethod
    def _bg_screen_point(
        win: _BackgroundWindow, event: MacroEvent, offset: tuple[int, int]
    ) -> tuple[int, int] | None:
        """Physical screen point of `event` for this window, or None when it has none."""
        if event.rel_x is not None and event.rel_y is not None:
            point = normalized_client_to_screen(win.root, event.rel_x, event.rel_y)
        elif win.is_primary and event.x is not None and event.y is not None:
            point = (event.x, event.y)
        else:
            point = None
        return None if point is None else (point[0] + offset[0], point[1] + offset[1])

    @staticmethod
    def _bg_locate(win: _BackgroundWindow, point: tuple[int, int]) -> tuple[int, int, int]:
        """Resolve (hwnd, client_x, client_y) under `point` and remember it as the last position."""
        hwnd, cx, cy = resolve_child_at_point(win.root, *point)
        win.last_hwnd = hwnd
        win.last_client = (cx, cy)
        return (hwnd, cx, cy)

    @staticmethod
    def _bg_last_location(win: _BackgroundWindow) -> tuple[int, int, int]:
        return (win.last_hwnd or win.root, *win.last_client)

    def _bg_button(
        self, win: _BackgroundWindow, event: MacroEvent, down: bool, offset: tuple[int, int]
    ) -> None:
        btn = (event.button or "left").lower()
        if btn not in _BUTTON_MESSAGES:
            btn = "left"
        releasing_held = not down and btn in win.held_buttons
        if not down and not releasing_held and not win.is_primary:
            return  # this follower never got the matching press
        point = self._bg_screen_point(win, event, offset)
        if point is not None:
            hwnd, cx, cy = self._bg_locate(win, point)
        elif releasing_held or not self._has_position(event):
            hwnd, cx, cy = self._bg_last_location(win)
        else:
            return
        down_msg, up_msg, _mk_flag, xbutton = _BUTTON_MESSAGES[btn]
        lparam = make_lparam(cx, cy)

        # Hover first (state before the transition) so the control sees the pointer arrive
        self._post(win, hwnd, WM_MOUSEMOVE, self._bg_mk_state(win), lparam)
        if down:
            win.held_buttons.add(btn)
        else:
            win.held_buttons.discard(btn)
        # Button message wParam carries the state *after* the transition (+ XBUTTON id)
        self._post(win, hwnd, down_msg if down else up_msg, self._bg_mk_state(win) | (xbutton << 16), lparam)

    def _bg_scroll(self, win: _BackgroundWindow, event: MacroEvent, offset: tuple[int, int]) -> None:
        point = self._bg_screen_point(win, event, offset)
        if point is not None:
            hwnd = self._bg_locate(win, point)[0]
        elif not self._has_position(event):
            hwnd = self._bg_last_location(win)[0]
            point = (0, 0)
        else:
            return
        # Wheel messages carry *screen* coordinates (in the target's DPI space) in lParam
        lparam = make_lparam(*physical_to_target_screen_point(win.root, *point))
        state = self._bg_mk_state(win)
        if event.dy:
            delta = _clamp_int16(int(event.dy) * WHEEL_DELTA) & 0xFFFF
            self._post(win, hwnd, WM_MOUSEWHEEL, (delta << 16) | state, lparam)
        if event.dx:
            delta = _clamp_int16(int(event.dx) * WHEEL_DELTA) & 0xFFFF
            self._post(win, hwnd, WM_MOUSEHWHEEL, (delta << 16) | state, lparam)

    def _bg_key_lparam(self, vk: int, down: bool) -> int:
        scan = (int(_user32.MapVirtualKeyW(vk, MAPVK_VK_TO_VSC)) & 0xFF) if IS_WINDOWS else 0
        lparam = 1 | (scan << 16)  # repeat count 1 + scan code
        if vk in EXTENDED_VKS:
            lparam |= 1 << 24
        if not down:
            lparam |= (1 << 30) | (1 << 31)  # previous-state + transition bits
        return lparam

    def _bg_key(self, win: _BackgroundWindow, event: MacroEvent, down: bool) -> None:
        hwnd = win.last_hwnd or win.root
        vk = self._resolve_vk(event)
        if vk is not None:
            self._post(win, hwnd, WM_KEYDOWN if down else WM_KEYUP, vk, self._bg_key_lparam(vk, down))
            if down:
                win.held_vks.add(vk)
            else:
                win.held_vks.discard(vk)
        elif down and event.char and len(event.char) == 1:
            self._post(win, hwnd, WM_CHAR, ord(event.char), 1)

    def dispatch_to(self, hwnd: int, event: MacroEvent, offset: tuple[int, int] = (0, 0)) -> None:
        """Ghost BG: post `event` to one configured window, shifted by `offset` pixels.

        With several windows, closed / minimized ones are skipped (after releasing whatever
        they still hold). A lone target is posted to unconditionally: the player already
        stops playback when it is lost.
        """
        win = self._bg_windows.get(int(hwnd))
        if win is None:
            return
        if len(self._bg_windows) > 1 and (not is_window_valid(win.root) or is_window_minimized(win.root)):
            self._release_background_window(win)
            return
        match event.event_type:
            case EventType.MOUSE_MOVE:
                point = self._bg_screen_point(win, event, offset)
                if point is not None:
                    child, cx, cy = self._bg_locate(win, point)
                    self._post(win, child, WM_MOUSEMOVE, self._bg_mk_state(win), make_lparam(cx, cy))
            case EventType.MOUSE_DOWN:
                self._bg_button(win, event, True, offset)
            case EventType.MOUSE_UP:
                self._bg_button(win, event, False, offset)
            case EventType.MOUSE_SCROLL:
                self._bg_scroll(win, event, offset)
            case EventType.KEY_DOWN:
                self._bg_key(win, event, down=True)
            case EventType.KEY_UP:
                self._bg_key(win, event, down=False)

    # --- InputBackend API ----------------------------------------------------
    def dispatch(self, event: MacroEvent) -> None:
        if self._mode == PlaybackMode.BACKGROUND:
            for hwnd in self._bg_windows:
                self.dispatch_to(hwnd, event)
            return
        if self._mode == PlaybackMode.SNAP_BACK:
            self._dispatch_snap_back(event)
            return
        match event.event_type:
            case EventType.MOUSE_MOVE:
                if event.x is not None and event.y is not None:
                    self._move_cursor_abs(event.x, event.y)
            case EventType.MOUSE_DOWN:
                if event.x is not None and event.y is not None:
                    self._move_cursor_abs(event.x, event.y)
                self._mouse_button(event.button or "left", down=True)
            case EventType.MOUSE_UP:
                if event.x is not None and event.y is not None:
                    self._move_cursor_abs(event.x, event.y)
                self._mouse_button(event.button or "left", down=False)
            case EventType.MOUSE_SCROLL:
                if event.x is not None and event.y is not None:
                    self._move_cursor_abs(event.x, event.y)
                self._mouse_scroll(event.dx, event.dy)
            case EventType.KEY_DOWN:
                self._send_key(event, down=True)
            case EventType.KEY_UP:
                self._send_key(event, down=False)

    def _release_background_window(self, win: _BackgroundWindow) -> None:
        hwnd, cx, cy = self._bg_last_location(win)
        lparam = make_lparam(cx, cy)
        for btn in list(win.held_buttons):
            win.held_buttons.discard(btn)
            info = _BUTTON_MESSAGES.get(btn)
            if info is None:
                continue
            try:
                self._post(win, hwnd, info[1], self._bg_mk_state(win) | (info[3] << 16), lparam)
            except Exception:
                pass

        for vk in list(win.held_vks):
            try:
                self._post(win, hwnd, WM_KEYUP, vk, self._bg_key_lparam(vk, down=False))
            except Exception:
                pass
        win.held_vks.clear()

    def _release_all_background(self) -> None:
        for win in self._bg_windows.values():
            self._release_background_window(win)

    def release_all_held(self) -> None:
        """Ensure no mouse buttons or keyboard keys remain stuck after stop/abort."""
        if self._mode == PlaybackMode.BACKGROUND:
            self._release_all_background()
            return

        for btn in list(self._held_buttons):
            try:
                self._mouse_button(btn, down=False)
            except Exception:
                pass
        self._held_buttons.clear()

        for vk in list(self._held_vks):
            try:
                scan = _user32.MapVirtualKeyW(vk, MAPVK_VK_TO_VSC)
                flags = KEYEVENTF_KEYUP | (KEYEVENTF_EXTENDEDKEY if vk in EXTENDED_VKS else 0)
                inp = INPUT(type=INPUT_KEYBOARD)
                inp.ki = KEYBDINPUT(wVk=vk, wScan=scan, dwFlags=flags, time=0, dwExtraInfo=0)
                self._send(inp)
            except Exception:
                pass
        self._held_vks.clear()

        # Snap-Back: never leave the user's cursor parked on the target after an abort
        if self._mode == PlaybackMode.SNAP_BACK:
            try:
                self._restore_snap_cursor()
            except Exception:
                pass
