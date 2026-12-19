"""Win32 mouse/keyboard input driver (Smart Idle-Safe, Win32 Background, Turbo Direct) & global hotkeys."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import sys
import threading
import time
from typing import Any, Callable

from cpmacro.child_session import is_running_in_child_session
from cpmacro.window_capture import client_to_screen_px, get_client_size, norm_to_client_px

IS_WINDOWS = sys.platform == "win32"

WM_ACTIVATE = 0x0006
WA_ACTIVE = 1
WM_INPUTLANGCHANGEREQUEST = 0x0050
WM_KEYDOWN = 0x0100
WM_KEYUP = 0x0101
WM_CHAR = 0x0102
WM_MOUSEMOVE = 0x0200
WM_LBUTTONDOWN = 0x0201
WM_LBUTTONUP = 0x0202
WM_MOUSEWHEEL = 0x020A
MK_LBUTTON = 0x0001

KLF_ACTIVATE = 0x00000001
KLF_SUBSTITUTE_OK = 0x00000002
HKL_EN_US = 0x04090409

CF_UNICODETEXT = 13
GMEM_MOVEABLE = 0x0002

INPUT_MOUSE = 0
INPUT_KEYBOARD = 1

SW_SHOW = 5
SW_RESTORE = 9
ASFW_ANY = 0xFFFFFFFF

SM_CXSCREEN = 0
SM_CYSCREEN = 1
SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79

MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_WHEEL = 0x0800
MOUSEEVENTF_VIRTUALDESK = 0x4000
MOUSEEVENTF_ABSOLUTE = 0x8000

KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004
KEYEVENTF_SCANCODE = 0x0008

CWP_SKIPINVISIBLE = 0x0001
CWP_SKIPDISABLED = 0x0002

VK_BACK = 0x08
VK_RETURN = 0x0D
VK_SHIFT = 0x10
VK_CONTROL = 0x11
VK_MENU = 0x12
VK_ESCAPE = 0x1B
VK_SPACE = 0x20
VK_LEFT = 0x25
VK_UP = 0x26
VK_RIGHT = 0x27
VK_DOWN = 0x28
VK_A = 0x41
VK_D = 0x44
VK_E = 0x45
VK_F = 0x46
VK_I = 0x49
VK_O = 0x4F
VK_R = 0x52
VK_S = 0x53
VK_V = 0x56
VK_W = 0x57
VK_F1 = 0x70
VK_F3 = 0x72

EXTENDED_VKS = frozenset({VK_LEFT, VK_UP, VK_RIGHT, VK_DOWN})

KEY_NAME_TO_VK: dict[str, int] = {
    "w": VK_W,
    "a": VK_A,
    "s": VK_S,
    "d": VK_D,
    "space": VK_SPACE,
    "f": VK_F,
    "e": VK_E,
    "r": VK_R,
    "o": VK_O,
    "i": VK_I,
    "esc": VK_ESCAPE,
    "escape": VK_ESCAPE,
    "enter": VK_RETURN,
    "return": VK_RETURN,
    "shift": VK_SHIFT,
    "left": VK_LEFT,
    "right": VK_RIGHT,
    "up": VK_UP,
    "down": VK_DOWN,
}

LRESULT = ctypes.c_ssize_t
ULONG_PTR = ctypes.c_size_t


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


class LASTINPUTINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.UINT),
        ("dwTime", wintypes.DWORD),
    ]


if IS_WINDOWS:
    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    _user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    _user32.PostMessageW.restype = wintypes.BOOL

    _user32.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    _user32.SendMessageW.restype = LRESULT

    _user32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
    _user32.SendInput.restype = wintypes.UINT

    _user32.GetLastInputInfo.argtypes = [ctypes.POINTER(LASTINPUTINFO)]
    _user32.GetLastInputInfo.restype = wintypes.BOOL

    _user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
    _user32.GetCursorPos.restype = wintypes.BOOL

    _user32.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
    _user32.SetCursorPos.restype = wintypes.BOOL

    _user32.GetForegroundWindow.argtypes = []
    _user32.GetForegroundWindow.restype = wintypes.HWND

    _user32.SetForegroundWindow.argtypes = [wintypes.HWND]
    _user32.SetForegroundWindow.restype = wintypes.BOOL

    _user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    _user32.GetWindowThreadProcessId.restype = wintypes.DWORD

    _user32.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
    _user32.AttachThreadInput.restype = wintypes.BOOL

    _user32.BringWindowToTop.argtypes = [wintypes.HWND]
    _user32.BringWindowToTop.restype = wintypes.BOOL

    _user32.AllowSetForegroundWindow.argtypes = [wintypes.DWORD]
    _user32.AllowSetForegroundWindow.restype = wintypes.BOOL

    _user32.IsIconic.argtypes = [wintypes.HWND]
    _user32.IsIconic.restype = wintypes.BOOL

    _user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    _user32.ShowWindow.restype = wintypes.BOOL

    _user32.GetSystemMetrics.argtypes = [ctypes.c_int]
    _user32.GetSystemMetrics.restype = ctypes.c_int

    _user32.SetActiveWindow.argtypes = [wintypes.HWND]
    _user32.SetActiveWindow.restype = wintypes.HWND

    _user32.SetFocus.argtypes = [wintypes.HWND]
    _user32.SetFocus.restype = wintypes.HWND

    _user32.MapVirtualKeyW.argtypes = [wintypes.UINT, wintypes.UINT]
    _user32.MapVirtualKeyW.restype = wintypes.UINT

    _user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
    _user32.GetAsyncKeyState.restype = ctypes.c_short

    _user32.ChildWindowFromPointEx.argtypes = [wintypes.HWND, wintypes.POINT, wintypes.UINT]
    _user32.ChildWindowFromPointEx.restype = wintypes.HWND

    _user32.MapWindowPoints.argtypes = [
        wintypes.HWND,
        wintypes.HWND,
        ctypes.POINTER(wintypes.POINT),
        wintypes.UINT,
    ]
    _user32.MapWindowPoints.restype = ctypes.c_int

    _user32.LoadKeyboardLayoutW.argtypes = [wintypes.LPCWSTR, wintypes.UINT]
    _user32.LoadKeyboardLayoutW.restype = ctypes.c_void_p

    _user32.ActivateKeyboardLayout.argtypes = [ctypes.c_void_p, wintypes.UINT]
    _user32.ActivateKeyboardLayout.restype = ctypes.c_void_p

    _user32.OpenClipboard.argtypes = [wintypes.HWND]
    _user32.OpenClipboard.restype = wintypes.BOOL

    _user32.EmptyClipboard.argtypes = []
    _user32.EmptyClipboard.restype = wintypes.BOOL

    _user32.SetClipboardData.argtypes = [wintypes.UINT, ctypes.c_void_p]
    _user32.SetClipboardData.restype = ctypes.c_void_p

    _user32.GetClipboardData.argtypes = [wintypes.UINT]
    _user32.GetClipboardData.restype = ctypes.c_void_p

    _user32.CloseClipboard.argtypes = []
    _user32.CloseClipboard.restype = wintypes.BOOL

    _kernel32.GetTickCount.argtypes = []
    _kernel32.GetTickCount.restype = wintypes.DWORD

    _kernel32.GetCurrentThreadId.argtypes = []
    _kernel32.GetCurrentThreadId.restype = wintypes.DWORD

    _kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
    _kernel32.GlobalAlloc.restype = ctypes.c_void_p

    _kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
    _kernel32.GlobalLock.restype = ctypes.c_void_p

    _kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
    _kernel32.GlobalUnlock.restype = wintypes.BOOL

    _kernel32.GlobalFree.argtypes = [ctypes.c_void_p]
    _kernel32.GlobalFree.restype = ctypes.c_void_p
else:
    _user32 = None
    _kernel32 = None


def _pack_lparam(x: int, y: int) -> int:
    return ((y & 0xFFFF) << 16) | (x & 0xFFFF)


def _interruptible_sleep(seconds: float, stop_event: threading.Event | None = None) -> bool:
    """Sleep for ``seconds``; returns False if interrupted by stop_event."""
    if seconds <= 0:
        return not (stop_event and stop_event.is_set())
    if stop_event is not None:
        return not stop_event.wait(seconds)
    time.sleep(seconds)
    return True


def _get_idle_ms() -> int:
    if not IS_WINDOWS or _user32 is None or _kernel32 is None:
        return 10000
    lii = LASTINPUTINFO()
    lii.cbSize = ctypes.sizeof(LASTINPUTINFO)
    if not _user32.GetLastInputInfo(ctypes.byref(lii)):
        return 10000
    now_ms = _kernel32.GetTickCount()
    return int((now_ms - lii.dwTime) & 0xFFFFFFFF)


def _send_mouse_flags(flags: int, dx: int = 0, dy: int = 0) -> None:
    if not IS_WINDOWS or _user32 is None:
        return
    inp = INPUT(type=INPUT_MOUSE)
    inp.mi = MOUSEINPUT(dx=dx, dy=dy, mouseData=0, dwFlags=flags, time=0, dwExtraInfo=0)
    _user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))


def _send_key_input(vk: int, scan: int, flags: int) -> None:
    if not IS_WINDOWS or _user32 is None:
        return
    inp = INPUT(type=INPUT_KEYBOARD)
    inp.ki = KEYBDINPUT(wVk=vk, wScan=scan, dwFlags=flags, time=0, dwExtraInfo=0)
    _user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))


def _send_scancode_input(scan: int, is_up: bool = False, extended: bool = False) -> None:
    if not IS_WINDOWS or _user32 is None:
        return
    flags = KEYEVENTF_SCANCODE
    if is_up:
        flags |= KEYEVENTF_KEYUP
    if extended:
        flags |= KEYEVENTF_EXTENDEDKEY
    inp = INPUT(type=INPUT_KEYBOARD)
    inp.ki = KEYBDINPUT(wVk=0, wScan=int(scan), dwFlags=flags, time=0, dwExtraInfo=0)
    _user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))


def ensure_english_keyboard_layout(hwnd: int | None = None) -> bool:
    """Load and activate US English (00000409) keyboard layout to prevent Vietnamese IME hijacking."""
    if not IS_WINDOWS or _user32 is None:
        return False
    try:
        raw_hkl = _user32.LoadKeyboardLayoutW("00000409", KLF_ACTIVATE | KLF_SUBSTITUTE_OK)
        if isinstance(raw_hkl, ctypes.c_void_p):
            hkl_val = int(raw_hkl.value or 0)
        elif raw_hkl:
            hkl_val = int(raw_hkl)
        else:
            hkl_val = 0
        if not hkl_val:
            hkl_val = HKL_EN_US
        try:
            _user32.ActivateKeyboardLayout(ctypes.c_void_p(hkl_val), 0)
        except Exception:
            pass
        if hwnd:
            _user32.PostMessageW(wintypes.HWND(hwnd), WM_INPUTLANGCHANGEREQUEST, 0, hkl_val)
        return True
    except Exception:
        return False


def _get_clipboard_text(retries: int = 3) -> str | None:
    """Read Unicode text from the Win32 clipboard, or return None if unavailable."""
    if not IS_WINDOWS or _user32 is None or _kernel32 is None:
        return None
    opened = False
    for attempt in range(max(1, int(retries))):
        try:
            if _user32.OpenClipboard(None):
                opened = True
                break
        except Exception:
            return None
        if attempt + 1 < retries:
            time.sleep(0.01)
    if not opened:
        return None
    try:
        hdata = _user32.GetClipboardData(CF_UNICODETEXT)
        if not hdata:
            return None
        ptr = _kernel32.GlobalLock(hdata)
        if not ptr:
            return None
        try:
            return ctypes.wstring_at(ptr)
        finally:
            _kernel32.GlobalUnlock(hdata)
    except Exception:
        return None
    finally:
        try:
            _user32.CloseClipboard()
        except Exception:
            pass


def _set_clipboard_text(text: str, retries: int = 5) -> bool:
    """Write Unicode text to the Win32 clipboard with retry on OpenClipboard contention."""
    if not IS_WINDOWS or _user32 is None or _kernel32 is None:
        return False
    opened = False
    for attempt in range(max(1, int(retries))):
        try:
            if _user32.OpenClipboard(None):
                opened = True
                break
        except Exception:
            return False
        if attempt + 1 < retries:
            time.sleep(0.015)
    if not opened:
        return False
    try:
        if not _user32.EmptyClipboard():
            return False
        raw = (text + "\x00").encode("utf-16-le")
        hmem = _kernel32.GlobalAlloc(GMEM_MOVEABLE, len(raw))
        if not hmem:
            return False
        ptr = _kernel32.GlobalLock(hmem)
        if not ptr:
            _kernel32.GlobalFree(hmem)
            return False
        try:
            ctypes.memmove(ptr, raw, len(raw))
        except Exception:
            _kernel32.GlobalUnlock(hmem)
            _kernel32.GlobalFree(hmem)
            return False
        _kernel32.GlobalUnlock(hmem)
        res = _user32.SetClipboardData(CF_UNICODETEXT, hmem)
        if not res:
            _kernel32.GlobalFree(hmem)
            return False
        # Ownership of hmem transfers to Windows once SetClipboardData succeeds.
        return True
    except Exception:
        return False
    finally:
        try:
            _user32.CloseClipboard()
        except Exception:
            pass


class InputDriver:
    """Mockable Windows input driver supporting Smart Idle-Safe, Win32 Background, and Turbo Direct."""

    def __init__(self, config_getter: Callable[[], dict] | None = None) -> None:
        self._config_getter = config_getter

    def _cfg(self, override: dict | None = None) -> dict:
        if override is not None:
            return override
        if self._config_getter is not None:
            return self._config_getter()
        return {
            "input_mode": "background",
            "send_wm_activate": True,
            "idle_wait_ms": 450,
            "click_hold_ms": 35,
        }

    def wait_for_idle(self, idle_wait_ms: int, stop_event: threading.Event | None = None) -> bool:
        """Wait until user input idle time >= idle_wait_ms (interruptible)."""
        if idle_wait_ms <= 0:
            return not (stop_event and stop_event.is_set())
        while _get_idle_ms() < idle_wait_ms:
            if not _interruptible_sleep(0.02, stop_event):
                return False
        return True

    def click_norm(
        self,
        hwnd: int,
        rx: float,
        ry: float,
        width: int | None = None,
        height: int | None = None,
        stop_event: threading.Event | None = None,
        config: dict | None = None,
    ) -> bool:
        """Click a normalized client-relative point (rx, ry) on ``hwnd``."""
        if width is None or height is None:
            w, h = get_client_size(hwnd)
        else:
            w, h = int(width), int(height)
        if w <= 0 or h <= 0:
            return False
        cx, cy = norm_to_client_px(rx, ry, w, h)
        return self.click_client(hwnd, cx, cy, stop_event=stop_event, config=config)

    def click_client(
        self,
        hwnd: int,
        cx: int,
        cy: int,
        stop_event: threading.Event | None = None,
        config: dict | None = None,
    ) -> bool:
        """Click client-relative pixel (cx, cy) with Roblox 1px hover jiggle."""
        if not IS_WINDOWS or _user32 is None or not hwnd:
            return False

        cfg = self._cfg(config)
        mode = cfg.get("input_mode", "background")
        hold_sec = max(0.005, float(cfg.get("click_hold_ms", 35)) / 1000.0)

        if mode in ("background", "win32_background"):
            if is_running_in_child_session():
                return self._click_foreground(
                    hwnd, cx, cy, hold_sec, restore_state=False, stop_event=stop_event
                )
            return self._click_win32_background(hwnd, cx, cy, hold_sec, cfg, stop_event)

        if mode == "smart_idle":
            idle_ms = int(cfg.get("idle_wait_ms", 450))
            if not self.wait_for_idle(idle_ms, stop_event):
                return False
            return self._click_foreground(
                hwnd, cx, cy, hold_sec, restore_state=True, stop_event=stop_event
            )

        # turbo_direct
        return self._click_foreground(
            hwnd, cx, cy, hold_sec, restore_state=False, stop_event=stop_event
        )

    def is_foreground(self, hwnd: int) -> bool:
        """Return True when ``hwnd`` is currently the foreground window."""
        if not IS_WINDOWS or _user32 is None or not hwnd:
            return False
        fg = _user32.GetForegroundWindow()
        return isinstance(fg, int) and not isinstance(fg, bool) and fg == int(hwnd)

    def force_foreground_window(self, hwnd: int) -> bool:
        """Reliably focus ``hwnd`` across Windows Foreground Lock and Child Sessions."""
        if not IS_WINDOWS or _user32 is None or not hwnd:
            return False

        hwnd_int = int(hwnd)
        fg = _user32.GetForegroundWindow()
        if isinstance(fg, int) and not isinstance(fg, bool) and fg == hwnd_int:
            return True

        def _safe_tid(val: Any) -> int:
            return int(val) if isinstance(val, int) and not isinstance(val, bool) and val > 0 else 0

        hwnd_t = wintypes.HWND(hwnd_int)
        cur_tid = _safe_tid(_kernel32.GetCurrentThreadId()) if _kernel32 is not None else 0
        fg_int = fg if (isinstance(fg, int) and not isinstance(fg, bool) and fg > 0) else 0
        fg_tid = (
            _safe_tid(_user32.GetWindowThreadProcessId(wintypes.HWND(fg_int), None))
            if fg_int
            else 0
        )
        target_tid = _safe_tid(_user32.GetWindowThreadProcessId(hwnd_t, None))

        attached_fg = False
        attached_target = False
        try:
            if cur_tid and fg_tid and fg_tid != cur_tid:
                attached_fg = bool(_user32.AttachThreadInput(cur_tid, fg_tid, True))
            if cur_tid and target_tid and target_tid != cur_tid and target_tid != fg_tid:
                attached_target = bool(_user32.AttachThreadInput(cur_tid, target_tid, True))

            _user32.AllowSetForegroundWindow(ASFW_ANY)
            if _user32.IsIconic(hwnd_t):
                _user32.ShowWindow(hwnd_t, SW_RESTORE)
            _user32.BringWindowToTop(hwnd_t)
            _user32.SetForegroundWindow(hwnd_t)
            _user32.SetActiveWindow(hwnd_t)
            _user32.SetFocus(hwnd_t)
            _user32.PostMessageW(hwnd_t, WM_ACTIVATE, WA_ACTIVE, 0)
        finally:
            if attached_target:
                _user32.AttachThreadInput(cur_tid, target_tid, False)
            if attached_fg:
                _user32.AttachThreadInput(cur_tid, fg_tid, False)

        fg_after = _user32.GetForegroundWindow()
        if fg_after is None or (
            isinstance(fg_after, int) and not isinstance(fg_after, bool) and fg_after != hwnd_int
        ):
            alt_scan = _user32.MapVirtualKeyW(VK_MENU, 0)
            alt_scan_int = (
                int(alt_scan)
                if isinstance(alt_scan, int) and not isinstance(alt_scan, bool)
                else 0
            )
            _send_key_input(VK_MENU, alt_scan_int, 0)
            try:
                pass
            finally:
                _send_key_input(VK_MENU, alt_scan_int, KEYEVENTF_KEYUP)
            _user32.BringWindowToTop(hwnd_t)
            _user32.SetForegroundWindow(hwnd_t)
            _user32.SetActiveWindow(hwnd_t)

        fg_final = _user32.GetForegroundWindow()
        if fg_final is None:
            return False
        if isinstance(fg_final, int) and not isinstance(fg_final, bool):
            return fg_final == hwnd_int
        return True

    def _click_foreground(
        self,
        hwnd: int,
        cx: int,
        cy: int,
        hold_sec: float,
        restore_state: bool,
        stop_event: threading.Event | None,
    ) -> bool:
        saved_cursor = wintypes.POINT()
        has_cursor = bool(_user32.GetCursorPos(ctypes.byref(saved_cursor)))
        prev_fg = _user32.GetForegroundWindow()

        try:
            if prev_fg != hwnd:
                self.force_foreground_window(hwnd)
                _interruptible_sleep(0.035, stop_event)

            sx, sy = client_to_screen_px(hwnd, cx, cy)
            # Roblox hover jiggle: SetCursorPos + absolute move -> nudge (x+1, y) -> settle -> down -> hold -> up
            _user32.SetCursorPos(sx, sy)

            def _is_int(val: Any) -> bool:
                return isinstance(val, int) and not isinstance(val, bool)

            vx = _user32.GetSystemMetrics(SM_XVIRTUALSCREEN)
            vy = _user32.GetSystemMetrics(SM_YVIRTUALSCREEN)
            vw = _user32.GetSystemMetrics(SM_CXVIRTUALSCREEN)
            vh = _user32.GetSystemMetrics(SM_CYVIRTUALSCREEN)
            use_virtual_desk = True
            if not (_is_int(vx) and _is_int(vy) and _is_int(vw) and _is_int(vh) and vw > 1 and vh > 1):
                vx, vy = 0, 0
                vw = _user32.GetSystemMetrics(SM_CXSCREEN)
                vh = _user32.GetSystemMetrics(SM_CYSCREEN)
                use_virtual_desk = False
            if _is_int(vw) and _is_int(vh) and vw > 1 and vh > 1:
                abs_x = max(0, min(65535, int(round(((sx - vx) * 65535.0) / float(vw - 1)))))
                abs_y = max(0, min(65535, int(round(((sy - vy) * 65535.0) / float(vh - 1)))))
                abs_flags = MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE
                if use_virtual_desk:
                    abs_flags |= MOUSEEVENTF_VIRTUALDESK
                _send_mouse_flags(abs_flags, dx=abs_x, dy=abs_y)

            _interruptible_sleep(0.015, stop_event)
            _user32.SetCursorPos(sx + 1, sy)
            _send_mouse_flags(MOUSEEVENTF_MOVE, dx=1, dy=0)
            _interruptible_sleep(0.025, stop_event)
            _send_mouse_flags(MOUSEEVENTF_LEFTDOWN)
            _interruptible_sleep(max(hold_sec, 0.045), stop_event)
            _send_mouse_flags(MOUSEEVENTF_LEFTUP)
            return True
        finally:
            if restore_state:
                if has_cursor:
                    _user32.SetCursorPos(saved_cursor.x, saved_cursor.y)
                if prev_fg and prev_fg != hwnd:
                    _user32.SetForegroundWindow(wintypes.HWND(prev_fg))

    def _click_win32_background(
        self,
        hwnd: int,
        cx: int,
        cy: int,
        hold_sec: float,
        cfg: dict,
        stop_event: threading.Event | None,
    ) -> bool:
        hwnd_t = wintypes.HWND(hwnd)
        pt = wintypes.POINT(int(cx), int(cy))
        child = _user32.ChildWindowFromPointEx(
            hwnd_t, pt, CWP_SKIPINVISIBLE | CWP_SKIPDISABLED
        )
        target = child if child else hwnd_t
        target_pt = wintypes.POINT(int(cx), int(cy))
        if target != hwnd_t:
            _user32.MapWindowPoints(hwnd_t, target, ctypes.byref(target_pt), 1)

        if cfg.get("send_wm_activate", True):
            _user32.PostMessageW(hwnd_t, WM_ACTIVATE, WA_ACTIVE, 0)

        lp_init = _pack_lparam(target_pt.x, target_pt.y)
        lp_nudge = _pack_lparam(target_pt.x + 1, target_pt.y)

        _user32.PostMessageW(target, WM_MOUSEMOVE, 0, lp_init)
        _interruptible_sleep(0.006, stop_event)
        _user32.PostMessageW(target, WM_MOUSEMOVE, 0, lp_nudge)
        _interruptible_sleep(0.006, stop_event)
        _user32.PostMessageW(target, WM_LBUTTONDOWN, MK_LBUTTON, lp_nudge)
        _interruptible_sleep(hold_sec, stop_event)
        _user32.PostMessageW(target, WM_LBUTTONUP, 0, lp_nudge)
        return True

    def press_key(
        self,
        hwnd: int,
        vk_code: int,
        stop_event: threading.Event | None = None,
        config: dict | None = None,
    ) -> bool:
        """Press and release a virtual key (e.g., 0x46 F, 0x20 Space, 0x1B Esc, 0x08 Backspace)."""
        if not IS_WINDOWS or _user32 is None or not hwnd:
            return False

        cfg = self._cfg(config)
        mode = cfg.get("input_mode", "background")
        vk_int = int(vk_code)
        scan = _user32.MapVirtualKeyW(vk_int, 0)

        if mode in ("background", "win32_background") and not is_running_in_child_session():
            hwnd_t = wintypes.HWND(hwnd)
            if cfg.get("send_wm_activate", True):
                _user32.PostMessageW(hwnd_t, WM_ACTIVATE, WA_ACTIVE, 0)
            lparam_down = 1 | (scan << 16)
            lparam_up = 1 | (scan << 16) | (1 << 30) | (1 << 31)
            _user32.PostMessageW(hwnd_t, WM_KEYDOWN, vk_int, lparam_down)
            _interruptible_sleep(0.02, stop_event)
            _user32.PostMessageW(hwnd_t, WM_KEYUP, vk_int, lparam_up)
            return True

        if mode == "smart_idle":
            if not self.wait_for_idle(int(cfg.get("idle_wait_ms", 450)), stop_event):
                return False

        prev_fg = _user32.GetForegroundWindow()
        try:
            if prev_fg != hwnd:
                self.force_foreground_window(hwnd)
                _interruptible_sleep(0.015, stop_event)
            if scan:
                ext = vk_int in EXTENDED_VKS
                _send_scancode_input(scan, is_up=False, extended=ext)
                _interruptible_sleep(0.045, stop_event)
                _send_scancode_input(scan, is_up=True, extended=ext)
            else:
                _send_key_input(vk_int, scan, 0)
                _interruptible_sleep(0.02, stop_event)
                _send_key_input(vk_int, scan, KEYEVENTF_KEYUP)
            return True
        finally:
            if mode == "smart_idle" and prev_fg and prev_fg != hwnd:
                _user32.SetForegroundWindow(wintypes.HWND(prev_fg))

    def hold_keys(
        self,
        hwnd: int,
        vk_codes: list[int] | tuple[int, ...],
        duration_ms: float,
        stop_event: threading.Event | None = None,
        config: dict | None = None,
    ) -> bool:
        """Hold one or more keys simultaneously for ``duration_ms``, releasing in reverse order."""
        if not IS_WINDOWS or _user32 is None or not hwnd:
            return False
        if not vk_codes or float(duration_ms) < 0:
            return False
        if stop_event is not None and stop_event.is_set():
            return False

        cfg = self._cfg(config)
        mode = cfg.get("input_mode", "background")
        duration_sec = float(duration_ms) / 1000.0

        if mode in ("background", "win32_background") and not is_running_in_child_session():
            hwnd_t = wintypes.HWND(hwnd)
            if cfg.get("send_wm_activate", True):
                _user32.PostMessageW(hwnd_t, WM_ACTIVATE, WA_ACTIVE, 0)
            pressed_bg: list[tuple[int, int, int]] = []
            try:
                for vk in vk_codes:
                    vk_int = int(vk)
                    scan = _user32.MapVirtualKeyW(vk_int, 0)
                    ext_bit = (1 << 24) if vk_int in EXTENDED_VKS else 0
                    lparam_down = 1 | (scan << 16) | ext_bit
                    _user32.PostMessageW(hwnd_t, WM_KEYDOWN, vk_int, lparam_down)
                    pressed_bg.append((vk_int, scan, ext_bit))
                return _interruptible_sleep(duration_sec, stop_event)
            finally:
                for vk_int, scan, ext_bit in reversed(pressed_bg):
                    lparam_up = 1 | (scan << 16) | ext_bit | (1 << 30) | (1 << 31)
                    _user32.PostMessageW(hwnd_t, WM_KEYUP, vk_int, lparam_up)

        if mode == "smart_idle":
            if not self.wait_for_idle(int(cfg.get("idle_wait_ms", 450)), stop_event):
                return False

        prev_fg = _user32.GetForegroundWindow()
        pressed_fg: list[tuple[int, bool]] = []
        try:
            if prev_fg != hwnd:
                self.force_foreground_window(hwnd)
                if not _interruptible_sleep(0.015, stop_event):
                    return False
            for vk in vk_codes:
                vk_int = int(vk)
                scan = _user32.MapVirtualKeyW(vk_int, 0)
                ext = vk_int in EXTENDED_VKS
                _send_scancode_input(scan, is_up=False, extended=ext)
                pressed_fg.append((scan, ext))
            return _interruptible_sleep(duration_sec, stop_event)
        finally:
            for scan, ext in reversed(pressed_fg):
                _send_scancode_input(scan, is_up=True, extended=ext)
            if mode == "smart_idle" and prev_fg and prev_fg != hwnd:
                _user32.SetForegroundWindow(wintypes.HWND(prev_fg))

    def hold_key(
        self,
        hwnd: int,
        vk_code: int,
        duration_ms: float,
        stop_event: threading.Event | None = None,
        config: dict | None = None,
    ) -> bool:
        """Hold a single virtual key for ``duration_ms`` milliseconds."""
        return self.hold_keys(
            hwnd,
            (int(vk_code),),
            duration_ms,
            stop_event=stop_event,
            config=config,
        )

    def release_movement_keys(
        self,
        hwnd: int | None = None,
        config: dict | None = None,
    ) -> None:
        """Send scancode key-up for movement keys as defense-in-depth on Stop/Pause."""
        if not IS_WINDOWS or _user32 is None:
            return
        cfg = self._cfg(config)
        mode = cfg.get("input_mode", "background")
        if not (is_running_in_child_session() or mode in ("turbo_direct", "smart_idle")):
            return
        for vk in (VK_W, VK_A, VK_S, VK_D, VK_SPACE, VK_SHIFT):
            scan = _user32.MapVirtualKeyW(int(vk), 0)
            _send_scancode_input(scan, is_up=True, extended=(vk in EXTENDED_VKS))

    def key_down(
        self,
        hwnd: int,
        vk_code: int,
        config: dict | None = None,
    ) -> bool:
        """Send a key-down event for ``vk_code`` without releasing it."""
        if not IS_WINDOWS or _user32 is None or not hwnd:
            return False

        cfg = self._cfg(config)
        mode = cfg.get("input_mode", "background")
        vk_int = int(vk_code)
        scan = _user32.MapVirtualKeyW(vk_int, 0)
        extended = vk_int in EXTENDED_VKS

        if is_running_in_child_session() or mode in ("turbo_direct", "smart_idle"):
            if _user32.GetForegroundWindow() != hwnd:
                self.force_foreground_window(hwnd)
            _send_scancode_input(scan, is_up=False, extended=extended)
            return True

        hwnd_t = wintypes.HWND(hwnd)
        if cfg.get("send_wm_activate", True):
            _user32.PostMessageW(hwnd_t, WM_ACTIVATE, WA_ACTIVE, 0)
        ext_bit = (1 << 24) if extended else 0
        lparam_down = 1 | (scan << 16) | ext_bit
        _user32.PostMessageW(hwnd_t, WM_KEYDOWN, vk_int, lparam_down)
        return True

    def key_up(
        self,
        hwnd: int,
        vk_code: int,
        config: dict | None = None,
    ) -> bool:
        """Send a key-up event for ``vk_code``."""
        if not IS_WINDOWS or _user32 is None or not hwnd:
            return False

        cfg = self._cfg(config)
        mode = cfg.get("input_mode", "background")
        vk_int = int(vk_code)
        scan = _user32.MapVirtualKeyW(vk_int, 0)
        extended = vk_int in EXTENDED_VKS

        if is_running_in_child_session() or mode in ("turbo_direct", "smart_idle"):
            _send_scancode_input(scan, is_up=True, extended=extended)
            return True

        hwnd_t = wintypes.HWND(hwnd)
        ext_bit = (1 << 24) if extended else 0
        lparam_up = 1 | (scan << 16) | ext_bit | (1 << 30) | (1 << 31)
        _user32.PostMessageW(hwnd_t, WM_KEYUP, vk_int, lparam_up)
        return True

    def drag_right_mouse_relative(
        self,
        hwnd: int,
        dx_step: int = 0,
        dy_step: int = 10,
        steps: int = 20,
        step_delay_ms: float = 30.0,
        stop_event: threading.Event | None = None,
        config: dict | None = None,
    ) -> bool:
        """Hold right mouse button at window center and drag relative (MMacro tilt_up port)."""
        if not IS_WINDOWS or _user32 is None or not hwnd:
            return False
        if stop_event is not None and stop_event.is_set():
            return False

        cfg = self._cfg(config)
        mode = cfg.get("input_mode", "background")
        if mode in ("background", "win32_background") and not is_running_in_child_session():
            return False

        if mode == "smart_idle":
            idle_ms = int(cfg.get("idle_wait_ms", 450))
            if not self.wait_for_idle(idle_ms, stop_event):
                return False

        cw, ch = get_client_size(hwnd)
        if cw <= 0 or ch <= 0:
            return False
        sx, sy = client_to_screen_px(hwnd, cw // 2, ch // 2)

        prev_fg = _user32.GetForegroundWindow()
        if prev_fg != hwnd:
            self.force_foreground_window(hwnd)
            if not _interruptible_sleep(0.015, stop_event):
                if mode == "smart_idle" and prev_fg and prev_fg != hwnd:
                    _user32.SetForegroundWindow(wintypes.HWND(prev_fg))
                return False

        _user32.SetCursorPos(sx, sy)
        _send_mouse_flags(MOUSEEVENTF_RIGHTDOWN)
        try:
            if _interruptible_sleep(0.2, stop_event):
                delay_sec = max(0.0, float(step_delay_ms) / 1000.0)
                for _ in range(max(0, int(steps))):
                    if stop_event is not None and stop_event.is_set():
                        break
                    inp = INPUT(type=INPUT_MOUSE)
                    inp.mi = MOUSEINPUT(
                        dx=int(dx_step),
                        dy=int(dy_step),
                        mouseData=0,
                        dwFlags=MOUSEEVENTF_MOVE,
                        time=0,
                        dwExtraInfo=0,
                    )
                    _user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))
                    _interruptible_sleep(delay_sec, stop_event)
                _interruptible_sleep(0.2, stop_event)
            return not (stop_event is not None and stop_event.is_set())
        finally:
            _send_mouse_flags(MOUSEEVENTF_RIGHTUP)
            if mode == "smart_idle" and prev_fg and prev_fg != hwnd:
                _user32.SetForegroundWindow(wintypes.HWND(prev_fg))

    def scroll_wheel(
        self,
        hwnd: int,
        rx: float,
        ry: float,
        delta_notches: int,
        width: int | None = None,
        height: int | None = None,
        stop_event: threading.Event | None = None,
        config: dict[str, Any] | None = None,
    ) -> bool:
        """Scroll mouse wheel at normalized (rx, ry) on ``hwnd``."""
        if not IS_WINDOWS or _user32 is None or not hwnd:
            return False
        if stop_event is not None and stop_event.is_set():
            return False

        if width is None or height is None:
            w, h = get_client_size(hwnd)
        else:
            w, h = int(width), int(height)
        if w <= 0 or h <= 0:
            return False

        cx, cy = norm_to_client_px(rx, ry, w, h)
        wheel_delta = int(delta_notches) * 120
        cfg = self._cfg(config)
        mode = cfg.get("input_mode", "background")

        if mode in ("background", "win32_background") and not is_running_in_child_session():
            hwnd_t = wintypes.HWND(hwnd)
            pt = wintypes.POINT(int(cx), int(cy))
            child = _user32.ChildWindowFromPointEx(
                hwnd_t, pt, CWP_SKIPINVISIBLE | CWP_SKIPDISABLED
            )
            target = child if child else hwnd_t
            if cfg.get("send_wm_activate", True):
                _user32.PostMessageW(hwnd_t, WM_ACTIVATE, WA_ACTIVE, 0)
            sx, sy = client_to_screen_px(hwnd, cx, cy)
            wparam = (wheel_delta & 0xFFFF) << 16
            lparam = ((sy & 0xFFFF) << 16) | (sx & 0xFFFF)
            _user32.PostMessageW(target, WM_MOUSEWHEEL, wparam, lparam)
            return True

        if mode == "smart_idle":
            if not self.wait_for_idle(int(cfg.get("idle_wait_ms", 450)), stop_event):
                return False

        saved_cursor = wintypes.POINT()
        has_cursor = bool(_user32.GetCursorPos(ctypes.byref(saved_cursor)))
        prev_fg = _user32.GetForegroundWindow()
        restore_state = mode == "smart_idle"

        try:
            if prev_fg != hwnd:
                self.force_foreground_window(hwnd)
                if not _interruptible_sleep(0.015, stop_event):
                    return False

            sx, sy = client_to_screen_px(hwnd, cx, cy)
            _user32.SetCursorPos(sx, sy)
            if not _interruptible_sleep(0.006, stop_event):
                return False
            _user32.SetCursorPos(sx + 1, sy)
            _send_mouse_flags(MOUSEEVENTF_MOVE, dx=1, dy=0)
            if not _interruptible_sleep(0.006, stop_event):
                return False

            inp = INPUT(type=INPUT_MOUSE)
            inp.mi = MOUSEINPUT(
                dx=0,
                dy=0,
                mouseData=ctypes.c_uint32(wheel_delta & 0xFFFFFFFF).value,
                dwFlags=MOUSEEVENTF_WHEEL,
                time=0,
                dwExtraInfo=0,
            )
            _user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))
            return True
        finally:
            if restore_state:
                if has_cursor:
                    _user32.SetCursorPos(saved_cursor.x, saved_cursor.y)
                if prev_fg and prev_fg != hwnd:
                    _user32.SetForegroundWindow(wintypes.HWND(prev_fg))

    def _paste_text_via_clipboard(
        self,
        hwnd: int,
        text: str,
        stop_event: threading.Event | None,
        restore_clipboard: bool,
    ) -> bool:
        if not IS_WINDOWS or _user32 is None or _kernel32 is None:
            return False
        prev_text = _get_clipboard_text() if restore_clipboard else None
        if not _set_clipboard_text(text):
            return False
        try:
            if stop_event and stop_event.is_set():
                return False
            ctrl_scan = _user32.MapVirtualKeyW(VK_CONTROL, 0)
            v_scan = _user32.MapVirtualKeyW(VK_V, 0)
            _send_key_input(VK_CONTROL, ctrl_scan, 0)
            try:
                _interruptible_sleep(0.015, stop_event)
                _send_key_input(VK_V, v_scan, 0)
                _interruptible_sleep(0.015, stop_event)
                _send_key_input(VK_V, v_scan, KEYEVENTF_KEYUP)
            finally:
                _send_key_input(VK_CONTROL, ctrl_scan, KEYEVENTF_KEYUP)
            _interruptible_sleep(0.03, stop_event)
            return not (stop_event and stop_event.is_set())
        finally:
            if restore_clipboard and prev_text is not None:
                _set_clipboard_text(prev_text)

    def type_text(
        self,
        hwnd: int,
        text: str,
        stop_event: threading.Event | None = None,
        config: dict | None = None,
        method: str = "auto",
    ) -> bool:
        """Type a string into ``hwnd`` using the configured input mode or explicit method."""
        if not IS_WINDOWS or _user32 is None or not hwnd:
            return False

        cfg = self._cfg(config)
        mode = cfg.get("input_mode", "background")

        use_wm_char = (method == "wm_char") or (
            method == "auto"
            and mode in ("background", "win32_background")
            and not is_running_in_child_session()
        )
        if use_wm_char:
            hwnd_t = wintypes.HWND(hwnd)
            if cfg.get("send_wm_activate", True):
                _user32.PostMessageW(hwnd_t, WM_ACTIVATE, WA_ACTIVE, 0)
            for ch in text:
                if stop_event and stop_event.is_set():
                    return False
                _user32.PostMessageW(hwnd_t, WM_CHAR, ord(ch), 1)
                _interruptible_sleep(0.01, stop_event)
            return True

        if not text:
            return True

        if mode == "smart_idle":
            if not self.wait_for_idle(int(cfg.get("idle_wait_ms", 450)), stop_event):
                return False

        prev_fg = _user32.GetForegroundWindow()
        try:
            if prev_fg != hwnd:
                self.force_foreground_window(hwnd)
                _interruptible_sleep(0.015, stop_event)

            ensure_english_keyboard_layout(hwnd)
            if not _interruptible_sleep(0.03, stop_event):
                return False

            if method != "scancode" and self._paste_text_via_clipboard(
                hwnd,
                text,
                stop_event,
                restore_clipboard=not is_running_in_child_session(),
            ):
                return True

            for ch in text:
                if stop_event and stop_event.is_set():
                    return False
                if ch == " " or ("a" <= ch <= "z") or ("0" <= ch <= "9"):
                    vk = VK_SPACE if ch == " " else ord(ch.upper())
                    scan = _user32.MapVirtualKeyW(vk, 0)
                    if scan:
                        _send_scancode_input(scan, is_up=False)
                        _interruptible_sleep(0.015, stop_event)
                        _send_scancode_input(scan, is_up=True)
                        _interruptible_sleep(0.02, stop_event)
                        continue
                code = ord(ch)
                _send_key_input(0, code, KEYEVENTF_UNICODE)
                _send_key_input(0, code, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP)
                _interruptible_sleep(0.01, stop_event)
            return True
        finally:
            if mode == "smart_idle" and prev_fg and prev_fg != hwnd:
                _user32.SetForegroundWindow(wintypes.HWND(prev_fg))

    def clear_text_box(
        self,
        hwnd: int,
        stop_event: threading.Event | None = None,
        config: dict | None = None,
    ) -> bool:
        """Clear a focused text box in ``hwnd`` using Ctrl+A + Backspace (or WM_KEYDOWN Backspace in console bg)."""
        if not IS_WINDOWS or _user32 is None or not hwnd:
            return False

        cfg = self._cfg(config)
        mode = cfg.get("input_mode", "background")

        if mode in ("background", "win32_background") and not is_running_in_child_session():
            hwnd_t = wintypes.HWND(hwnd)
            if cfg.get("send_wm_activate", True):
                _user32.PostMessageW(hwnd_t, WM_ACTIVATE, WA_ACTIVE, 0)
            scan = _user32.MapVirtualKeyW(VK_BACK, 0)
            lparam_down = 1 | (scan << 16)
            lparam_up = 1 | (scan << 16) | (1 << 30) | (1 << 31)
            for _ in range(8):
                if stop_event and stop_event.is_set():
                    return False
                _user32.PostMessageW(hwnd_t, WM_KEYDOWN, VK_BACK, lparam_down)
                _user32.PostMessageW(hwnd_t, WM_KEYUP, VK_BACK, lparam_up)
                _interruptible_sleep(0.01, stop_event)
            return True

        if mode == "smart_idle":
            if not self.wait_for_idle(int(cfg.get("idle_wait_ms", 450)), stop_event):
                return False

        ctrl_scan = _user32.MapVirtualKeyW(VK_CONTROL, 0)
        a_scan = _user32.MapVirtualKeyW(VK_A, 0)
        back_scan = _user32.MapVirtualKeyW(VK_BACK, 0)

        prev_fg = _user32.GetForegroundWindow()
        try:
            if prev_fg != hwnd:
                self.force_foreground_window(hwnd)
                _interruptible_sleep(0.015, stop_event)
            if stop_event and stop_event.is_set():
                return False

            ensure_english_keyboard_layout(hwnd)

            _send_key_input(VK_CONTROL, ctrl_scan, 0)
            try:
                _interruptible_sleep(0.015, stop_event)
                _send_key_input(VK_A, a_scan, 0)
                _interruptible_sleep(0.015, stop_event)
                _send_key_input(VK_A, a_scan, KEYEVENTF_KEYUP)
            finally:
                _send_key_input(VK_CONTROL, ctrl_scan, KEYEVENTF_KEYUP)
            _interruptible_sleep(0.015, stop_event)

            if back_scan:
                _send_scancode_input(back_scan, is_up=False)
                _interruptible_sleep(0.015, stop_event)
                _send_scancode_input(back_scan, is_up=True)
            else:
                _send_key_input(VK_BACK, 0, 0)
                _interruptible_sleep(0.015, stop_event)
                _send_key_input(VK_BACK, 0, KEYEVENTF_KEYUP)

            _interruptible_sleep(0.02, stop_event)
            return True
        finally:
            if mode == "smart_idle" and prev_fg and prev_fg != hwnd:
                _user32.SetForegroundWindow(wintypes.HWND(prev_fg))


class GlobalHotkeyPoller:
    """30ms edge-triggered global hotkey poller for F1 (Start/Pause) and F3 (Emergency Stop)."""

    def __init__(
        self,
        on_toggle: Callable[[], None],
        on_emergency_stop: Callable[[], None],
        poll_interval_sec: float = 0.03,
    ) -> None:
        self._on_toggle = on_toggle
        self._on_emergency_stop = on_emergency_stop
        self._poll_interval = poll_interval_sec
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._prev_f1 = False
        self._prev_f3 = False

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run, name="GlobalHotkeyPoller", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=1.0)

    def _run(self) -> None:
        while not self._stop_event.is_set():
            if IS_WINDOWS and _user32 is not None:
                f1_down = bool(_user32.GetAsyncKeyState(VK_F1) & 0x8000)
                f3_down = bool(_user32.GetAsyncKeyState(VK_F3) & 0x8000)

                if f1_down and not self._prev_f1:
                    try:
                        self._on_toggle()
                    except Exception:
                        pass

                if f3_down and not self._prev_f3:
                    try:
                        self._on_emergency_stop()
                    except Exception:
                        pass

                self._prev_f1 = f1_down
                self._prev_f3 = f3_down

            self._stop_event.wait(self._poll_interval)
