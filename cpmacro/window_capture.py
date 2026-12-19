"""Win32 window enumeration, DPI awareness, and background PrintWindow/BitBlt capture."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import os
import sys
import threading
from typing import Any

import numpy as np

IS_WINDOWS = sys.platform == "win32"

_DIB_TLS = threading.local()

BI_RGB = 0
DIB_RGB_COLORS = 0
SRCCOPY = 0x00CC0020
PW_RENDERFULLCONTENT = 2
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

LRESULT = ctypes.c_ssize_t


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", wintypes.LONG),
        ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


class BITMAPINFO(ctypes.Structure):
    _fields_ = [
        ("bmiHeader", BITMAPINFOHEADER),
        ("bmiColors", wintypes.DWORD * 3),
    ]


if IS_WINDOWS:
    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    try:
        _shcore = ctypes.WinDLL("shcore", use_last_error=True)
    except OSError:
        _shcore = None

    WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    _user32.EnumWindows.argtypes = [WNDENUMPROC, wintypes.LPARAM]
    _user32.EnumWindows.restype = wintypes.BOOL

    _user32.IsWindow.argtypes = [wintypes.HWND]
    _user32.IsWindow.restype = wintypes.BOOL

    _user32.IsWindowVisible.argtypes = [wintypes.HWND]
    _user32.IsWindowVisible.restype = wintypes.BOOL

    _user32.IsIconic.argtypes = [wintypes.HWND]
    _user32.IsIconic.restype = wintypes.BOOL

    _user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    _user32.GetWindowTextLengthW.restype = ctypes.c_int

    _user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    _user32.GetWindowTextW.restype = ctypes.c_int

    _user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    _user32.GetWindowThreadProcessId.restype = wintypes.DWORD

    _user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    _user32.GetWindowRect.restype = wintypes.BOOL

    _user32.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    _user32.GetClientRect.restype = wintypes.BOOL

    _user32.ClientToScreen.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
    _user32.ClientToScreen.restype = wintypes.BOOL

    _user32.GetDC.argtypes = [wintypes.HWND]
    _user32.GetDC.restype = wintypes.HDC

    _user32.GetWindowDC.argtypes = [wintypes.HWND]
    _user32.GetWindowDC.restype = wintypes.HDC

    _user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
    _user32.ReleaseDC.restype = ctypes.c_int

    _user32.PrintWindow.argtypes = [wintypes.HWND, wintypes.HDC, wintypes.UINT]
    _user32.PrintWindow.restype = wintypes.BOOL

    _gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
    _gdi32.CreateCompatibleDC.restype = wintypes.HDC

    _gdi32.DeleteDC.argtypes = [wintypes.HDC]
    _gdi32.DeleteDC.restype = wintypes.BOOL

    _gdi32.CreateCompatibleBitmap.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
    _gdi32.CreateCompatibleBitmap.restype = wintypes.HBITMAP

    _gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
    _gdi32.SelectObject.restype = wintypes.HGDIOBJ

    _gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
    _gdi32.DeleteObject.restype = wintypes.BOOL

    _gdi32.BitBlt.argtypes = [
        wintypes.HDC,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.HDC,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.DWORD,
    ]
    _gdi32.BitBlt.restype = wintypes.BOOL

    _gdi32.GetDIBits.argtypes = [
        wintypes.HDC,
        wintypes.HBITMAP,
        wintypes.UINT,
        wintypes.UINT,
        ctypes.c_void_p,
        ctypes.POINTER(BITMAPINFO),
        wintypes.UINT,
    ]
    _gdi32.GetDIBits.restype = ctypes.c_int

    _kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _kernel32.OpenProcess.restype = wintypes.HANDLE

    _kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    _kernel32.CloseHandle.restype = wintypes.BOOL

    _kernel32.QueryFullProcessImageNameW.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.LPWSTR,
        ctypes.POINTER(wintypes.DWORD),
    ]
    _kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL

    if hasattr(_user32, "SetProcessDpiAwarenessContext"):
        _user32.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
        _user32.SetProcessDpiAwarenessContext.restype = wintypes.BOOL

    if hasattr(_user32, "SetProcessDPIAware"):
        _user32.SetProcessDPIAware.argtypes = []
        _user32.SetProcessDPIAware.restype = wintypes.BOOL

    if _shcore is not None and hasattr(_shcore, "SetProcessDpiAwareness"):
        _shcore.SetProcessDpiAwareness.argtypes = [ctypes.c_int]
        _shcore.SetProcessDpiAwareness.restype = ctypes.c_long
else:
    _user32 = None
    _gdi32 = None
    _kernel32 = None
    _shcore = None


def enable_dpi_awareness() -> str:
    """Enable Per-Monitor V2 DPI awareness with graceful fallbacks."""
    if not IS_WINDOWS or _user32 is None:
        return "UNSUPPORTED"

    if hasattr(_user32, "SetProcessDpiAwarenessContext"):
        try:
            if _user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
                return "PER_MONITOR_V2"
        except Exception:
            pass

    if _shcore is not None and hasattr(_shcore, "SetProcessDpiAwareness"):
        try:
            hr = _shcore.SetProcessDpiAwareness(2)
            if hr == 0:
                return "PER_MONITOR"
        except Exception:
            pass

    if hasattr(_user32, "SetProcessDPIAware"):
        try:
            if _user32.SetProcessDPIAware():
                return "SYSTEM_AWARE"
        except Exception:
            pass

    return "UNCHANGED"


def _get_process_basename(hwnd: int) -> str:
    if not IS_WINDOWS or _user32 is None or _kernel32 is None:
        return ""
    pid = wintypes.DWORD(0)
    _user32.GetWindowThreadProcessId(wintypes.HWND(hwnd), ctypes.byref(pid))
    if not pid.value:
        return ""
    handle = _kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
    if not handle:
        return ""
    try:
        buf_len = wintypes.DWORD(1024)
        buf = ctypes.create_unicode_buffer(buf_len.value)
        if _kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(buf_len)):
            return os.path.basename(buf.value)
    finally:
        _kernel32.CloseHandle(handle)
    return ""


def _get_window_title(hwnd: int) -> str:
    if not IS_WINDOWS or _user32 is None:
        return ""
    length = _user32.GetWindowTextLengthW(wintypes.HWND(hwnd))
    if length <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(length + 1)
    _user32.GetWindowTextW(wintypes.HWND(hwnd), buf, length + 1)
    return buf.value


def list_roblox_windows() -> list[dict[str, Any]]:
    """Enumerate visible top-level windows matching Roblox title or RobloxPlayerBeta.exe."""
    if not IS_WINDOWS or _user32 is None:
        return []

    results: list[dict[str, Any]] = []

    @WNDENUMPROC
    def _enum_cb(hwnd: int, _lparam: int) -> bool:
        if not _user32.IsWindowVisible(hwnd):
            return True
        title = _get_window_title(hwnd)
        proc_name = _get_process_basename(hwnd)
        is_roblox_title = "roblox" in title.lower()
        is_roblox_exe = proc_name.lower() == "robloxplayerbeta.exe"
        if is_roblox_title or is_roblox_exe:
            rect = wintypes.RECT()
            width, height = 0, 0
            if _user32.GetClientRect(hwnd, ctypes.byref(rect)):
                width = max(0, int(rect.right - rect.left))
                height = max(0, int(rect.bottom - rect.top))
            results.append(
                {
                    "hwnd": int(hwnd),
                    "title": title or proc_name or f"HWND {hwnd}",
                    "process_name": proc_name,
                    "width": width,
                    "height": height,
                    "minimized": bool(_user32.IsIconic(hwnd)),
                }
            )
        return True

    _user32.EnumWindows(_enum_cb, 0)
    return results


def _read_dib_bgr(mem_dc: int, bitmap: int, width: int, height: int) -> np.ndarray | None:
    """Read 32-bit top-down BGRA DIB bits and convert to contiguous BGR uint8 array."""
    if width <= 0 or height <= 0 or _gdi32 is None:
        return None
    bmi = BITMAPINFO()
    bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
    bmi.bmiHeader.biWidth = width
    bmi.bmiHeader.biHeight = -height  # top-down DIB
    bmi.bmiHeader.biPlanes = 1
    bmi.bmiHeader.biBitCount = 32
    bmi.bmiHeader.biCompression = BI_RGB
    bmi.bmiHeader.biSizeImage = width * height * 4

    buf_size = width * height * 4
    buffer = getattr(_DIB_TLS, "buffer", None)
    if buffer is None or getattr(_DIB_TLS, "size", 0) != buf_size:
        buffer = (ctypes.c_ubyte * buf_size)()
        _DIB_TLS.buffer = buffer
        _DIB_TLS.size = buf_size
    scanlines = _gdi32.GetDIBits(
        mem_dc,
        bitmap,
        0,
        height,
        ctypes.byref(buffer),
        ctypes.byref(bmi),
        DIB_RGB_COLORS,
    )
    if scanlines != height:
        return None

    arr = np.frombuffer(buffer, dtype=np.uint8).reshape((height, width, 4))
    return np.ascontiguousarray(arr[:, :, :3])


def _capture_with_print_window(hwnd: int, win_w: int, win_h: int) -> np.ndarray | None:
    wnd_dc = _user32.GetWindowDC(hwnd)
    if not wnd_dc:
        return None
    mem_dc = None
    bmp = None
    old_obj = None
    try:
        mem_dc = _gdi32.CreateCompatibleDC(wnd_dc)
        if not mem_dc:
            return None
        bmp = _gdi32.CreateCompatibleBitmap(wnd_dc, win_w, win_h)
        if not bmp:
            return None
        old_obj = _gdi32.SelectObject(mem_dc, bmp)
        ok = bool(_user32.PrintWindow(hwnd, mem_dc, PW_RENDERFULLCONTENT))
        if not ok:
            return None
        return _read_dib_bgr(mem_dc, bmp, win_w, win_h)
    finally:
        if mem_dc and old_obj:
            _gdi32.SelectObject(mem_dc, old_obj)
        if bmp:
            _gdi32.DeleteObject(bmp)
        if mem_dc:
            _gdi32.DeleteDC(mem_dc)
        _user32.ReleaseDC(hwnd, wnd_dc)


def _capture_with_bitblt(hwnd: int, cli_w: int, cli_h: int) -> np.ndarray | None:
    cli_dc = _user32.GetDC(hwnd)
    if not cli_dc:
        return None
    mem_dc = None
    bmp = None
    old_obj = None
    try:
        mem_dc = _gdi32.CreateCompatibleDC(cli_dc)
        if not mem_dc:
            return None
        bmp = _gdi32.CreateCompatibleBitmap(cli_dc, cli_w, cli_h)
        if not bmp:
            return None
        old_obj = _gdi32.SelectObject(mem_dc, bmp)
        ok = bool(_gdi32.BitBlt(mem_dc, 0, 0, cli_w, cli_h, cli_dc, 0, 0, SRCCOPY))
        if not ok:
            return None
        return _read_dib_bgr(mem_dc, bmp, cli_w, cli_h)
    finally:
        if mem_dc and old_obj:
            _gdi32.SelectObject(mem_dc, old_obj)
        if bmp:
            _gdi32.DeleteObject(bmp)
        if mem_dc:
            _gdi32.DeleteDC(mem_dc)
        _user32.ReleaseDC(hwnd, cli_dc)


def capture_window_bgr(hwnd: int) -> tuple[np.ndarray | None, str]:
    """Capture a window's client area as contiguous BGR uint8 image.

    Returns ``(frame_bgr, status)`` where status is one of:
    ``"OK"``, ``"WINDOW_MINIMIZED"``, ``"INVALID_HWND"``, ``"CAPTURE_FAILED"``.
    """
    if not IS_WINDOWS or _user32 is None or _gdi32 is None:
        return None, "CAPTURE_FAILED"

    if not hwnd or not _user32.IsWindow(wintypes.HWND(hwnd)):
        return None, "INVALID_HWND"

    hwnd_t = wintypes.HWND(hwnd)
    if _user32.IsIconic(hwnd_t):
        return None, "WINDOW_MINIMIZED"

    cli_rect = wintypes.RECT()
    if not _user32.GetClientRect(hwnd_t, ctypes.byref(cli_rect)):
        return None, "CAPTURE_FAILED"
    cli_w = int(cli_rect.right - cli_rect.left)
    cli_h = int(cli_rect.bottom - cli_rect.top)
    if cli_w <= 0 or cli_h <= 0:
        return None, "CAPTURE_FAILED"

    win_rect = wintypes.RECT()
    if _user32.GetWindowRect(hwnd_t, ctypes.byref(win_rect)):
        win_w = int(win_rect.right - win_rect.left)
        win_h = int(win_rect.bottom - win_rect.top)
        pt = wintypes.POINT(0, 0)
        if _user32.ClientToScreen(hwnd_t, ctypes.byref(pt)) and win_w > 0 and win_h > 0:
            off_x = int(pt.x - win_rect.left)
            off_y = int(pt.y - win_rect.top)
            full_frame = _capture_with_print_window(hwnd_t, win_w, win_h)
            if full_frame is not None:
                if (
                    off_x == 0
                    and off_y == 0
                    and cli_w == win_w
                    and cli_h == win_h
                ):
                    if full_frame.size > 0 and np.any(full_frame[::16, ::16]):
                        return full_frame, "OK"
                elif (
                    0 <= off_x
                    and 0 <= off_y
                    and off_x + cli_w <= win_w
                    and off_y + cli_h <= win_h
                ):
                    cropped = full_frame[off_y : off_y + cli_h, off_x : off_x + cli_w]
                    if cropped.size > 0 and np.any(cropped[::16, ::16]):
                        return np.ascontiguousarray(cropped), "OK"

    bitblt_frame = _capture_with_bitblt(hwnd_t, cli_w, cli_h)
    if bitblt_frame is not None and bitblt_frame.size > 0:
        return bitblt_frame, "OK"

    return None, "CAPTURE_FAILED"


def get_client_size(hwnd: int) -> tuple[int, int]:
    """Return (width, height) of window client area, or (0, 0) if unavailable."""
    if not IS_WINDOWS or _user32 is None or not hwnd:
        return 0, 0
    rect = wintypes.RECT()
    if not _user32.GetClientRect(wintypes.HWND(hwnd), ctypes.byref(rect)):
        return 0, 0
    return max(0, int(rect.right - rect.left)), max(0, int(rect.bottom - rect.top))


def norm_to_client_px(rx: float, ry: float, width: int, height: int) -> tuple[int, int]:
    """Convert normalized client-relative [0..1] coordinates to integer client pixels."""
    if width <= 0 or height <= 0:
        return 0, 0
    cx = int(round(float(rx) * width))
    cy = int(round(float(ry) * height))
    cx = max(0, min(width - 1, cx))
    cy = max(0, min(height - 1, cy))
    return cx, cy


def client_to_screen_px(hwnd: int, cx: int, cy: int) -> tuple[int, int]:
    """Convert client coordinates (cx, cy) to virtual screen coordinates."""
    if not IS_WINDOWS or _user32 is None or not hwnd:
        return int(cx), int(cy)
    pt = wintypes.POINT(int(cx), int(cy))
    if not _user32.ClientToScreen(wintypes.HWND(hwnd), ctypes.byref(pt)):
        return int(cx), int(cy)
    return int(pt.x), int(pt.y)
