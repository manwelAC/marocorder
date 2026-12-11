"""Native Windows Win32 input synthesis, DPI awareness, and DWM styling helpers."""

from __future__ import annotations

import ctypes
import sys
from ctypes import wintypes
from typing import Protocol

from macrocorder.core.models import EventType, MacroEvent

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
        GWL_EXSTYLE = -20
        WS_EX_LAYERED = 0x00080000
        WS_EX_TRANSPARENT = 0x00000020
        SWP_NOMOVE = 0x0002
        SWP_NOSIZE = 0x0001
        SWP_NOZORDER = 0x0004
        SWP_NOACTIVATE = 0x0010
        SWP_FRAMECHANGED = 0x0020
        get_fn = getattr(_user32, "GetWindowLongPtrW", _user32.GetWindowLongW)
        set_fn = getattr(_user32, "SetWindowLongPtrW", _user32.SetWindowLongW)
        style = int(get_fn(wintypes.HWND(hwnd), GWL_EXSTYLE))
        if click_through:
            style |= WS_EX_LAYERED | WS_EX_TRANSPARENT
        else:
            style &= ~WS_EX_TRANSPARENT
        set_fn(wintypes.HWND(hwnd), GWL_EXSTYLE, style)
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


class Win32InputBackend:
    """Low-level Windows SendInput backend with stuck-key safety tracking."""

    def __init__(self) -> None:
        self._held_buttons: set[str] = set()
        self._held_vks: set[int] = set()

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

    def dispatch(self, event: MacroEvent) -> None:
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

    def release_all_held(self) -> None:
        """Ensure no mouse buttons or keyboard keys remain stuck after stop/abort."""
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
