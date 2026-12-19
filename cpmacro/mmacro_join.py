"""MMacro-faithful Roblox log watcher and clean-environment launch/rejoin helpers."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import os
from pathlib import Path
import re
import subprocess
import sys
import threading
import time
from typing import Any, Callable

IS_WINDOWS = sys.platform == "win32"

LOST_LOG_MARKERS: tuple[str, ...] = (
    "Lost connection with reason",
    "Client has been disconnected with reason",
    "Disconnection Notification",
    "ID_CONNECTION_LOST",
    "leaveUGCGameInternal",
    "Failed to connect to the Game",
)
JOINED_LOG_MARKERS: tuple[str, ...] = (
    "Connection accepted from",
    "Replicator created for player",
)

REJOIN_GRACE_SEC = 5.0
CLOSED_SETTLE_SEC = 2.0
PLAY_PRESSES = 8
PLAY_SETTLE_MS = 1200

JOIN_TIMEOUT_SEC = 150.0
START_TIMEOUT_SEC = 60.0
LOAD_TIMEOUT_SEC = 300.0
JOIN_SETTLE_SEC = 8.0
SKIP_LOADING_MAX_SEC = 90.0
SKIP_EVERY_SEC = 0.5
PLAY_RETRY_SEC = 8.0
PLAY_SETTLE_SEC = 5.0
OPEN_LATE_SEC = 2.0
RESET_ESC_WAIT_MS = 1250
RESET_R_WAIT_MS = 750
RPC_MARKER = "[BloxstrapRPC]"

TH32CS_SNAPPROCESS = 0x00000002
PROCESS_TERMINATE = 0x0001
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
_PYINSTALLER_ENV_VARS = ("_MEIPASS", "_MEIPASS2", "TCL_LIBRARY", "TK_LIBRARY")
_ENV_LAUNCH_LOCK = threading.Lock()

if IS_WINDOWS:
    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.c_size_t),
            ("th32ModuleID", wintypes.DWORD),
            ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", wintypes.LONG),
            ("dwFlags", wintypes.DWORD),
            ("szExeFile", wintypes.WCHAR * 260),
        ]

    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _kernel32.GetCurrentProcessId.argtypes = []
    _kernel32.GetCurrentProcessId.restype = wintypes.DWORD

    _kernel32.ProcessIdToSessionId.argtypes = [
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
    ]
    _kernel32.ProcessIdToSessionId.restype = wintypes.BOOL

    _kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    _kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE

    _kernel32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    _kernel32.Process32FirstW.restype = wintypes.BOOL

    _kernel32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    _kernel32.Process32NextW.restype = wintypes.BOOL

    _kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _kernel32.OpenProcess.restype = wintypes.HANDLE

    _kernel32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
    _kernel32.TerminateProcess.restype = wintypes.BOOL

    _kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    _kernel32.CloseHandle.restype = wintypes.BOOL
else:
    _kernel32 = None


def get_default_roblox_log_dir() -> Path:
    """Return the default Roblox player log directory."""
    base = os.getenv("LOCALAPPDATA")
    root = Path(base) if base else Path.home()
    return root / "Roblox" / "logs"


def find_newest_player_log(log_dir: Path | str | None = None) -> Path | None:
    """Return the newest ``*_Player_*.log`` file (excluding ``CrashHandler``), or ``None``."""
    target_dir = Path(log_dir) if log_dir is not None else get_default_roblox_log_dir()
    if not target_dir.is_dir():
        return None

    max_mtime = time.time() + 60.0
    newest_path: Path | None = None
    newest_mtime = float("-inf")

    try:
        entries = list(target_dir.iterdir())
    except OSError:
        return None

    for entry in entries:
        try:
            if not entry.is_file():
                continue
            name = entry.name
            if not name.endswith(".log") or "_Player_" not in name or "CrashHandler" in name:
                continue
            mtime = entry.stat().st_mtime
            if mtime > max_mtime:
                continue
            if newest_path is None or mtime > newest_mtime:
                newest_mtime = mtime
                newest_path = entry
        except OSError:
            continue

    return newest_path


class RobloxLogWatcher:
    """Tail the active Roblox player log for join and disconnect markers."""

    def __init__(self, log_dir: Path | str | None = None) -> None:
        self.log_dir: Path = Path(log_dir) if log_dir is not None else get_default_roblox_log_dir()
        self._current_path: Path | None = None
        self._offset: int = 0
        self.joined: bool = False
        self.lost: bool = False
        self.in_menu: bool = False
        self.in_game: bool = False
        self.why: str = ""
        self.last_event: str = ""

    def reset(self, seek_to_end: bool = True) -> None:
        """Bind to the newest player log and reset join/disconnect flags."""
        self.joined = False
        self.lost = False
        self.in_menu = False
        self.in_game = False
        self.why = ""
        self.last_event = ""

        newest = find_newest_player_log(self.log_dir)
        self._current_path = newest
        if newest is not None and seek_to_end:
            try:
                self._offset = int(newest.stat().st_size)
            except OSError:
                self._offset = 0
        else:
            self._offset = 0

    def poll(self) -> dict[str, Any]:
        """Read newly appended log lines and return current watcher state."""
        newest = find_newest_player_log(self.log_dir)
        if newest is not None and (self._current_path is None or newest != self._current_path):
            self._current_path = newest
            self._offset = 0
            self.lost = False
            self.joined = False
            self.in_menu = False
            self.in_game = False
            self.why = ""
            self.last_event = ""

        if self._current_path is not None:
            try:
                size = int(self._current_path.stat().st_size)
                if size < self._offset:
                    self._offset = 0
                if size > self._offset:
                    with open(self._current_path, "rb") as handle:
                        handle.seek(self._offset)
                        chunk = handle.read()
                        self._offset = int(handle.tell())
                    text = chunk.decode("utf-8", errors="replace")
                    for line in text.splitlines():
                        if any(marker in line for marker in JOINED_LOG_MARKERS):
                            self.joined = True
                            self.lost = False
                            self.why = ""
                            self.last_event = "joined"
                            if "Replicator created for player" in line:
                                self.in_game = True
                        if RPC_MARKER in line:
                            self.lost = False
                            self.why = ""
                            low = line.lower()
                            if "menu" in low or "title" in low:
                                self.in_menu = True
                            else:
                                self.in_game = True
                                self.in_menu = False
                        matched_lost = next((m for m in LOST_LOG_MARKERS if m in line), "")
                        if matched_lost:
                            self.why = matched_lost
                            self.lost = True
                            self.in_game = False
                            self.last_event = "lost"
            except OSError:
                pass

        return {
            "log_file": str(self._current_path) if self._current_path else None,
            "joined": self.joined,
            "lost": self.lost,
            "in_menu": self.in_menu,
            "in_game": self.in_game,
            "why": self.why,
            "last_event": self.last_event,
        }


def wait_came_back(
    log_watcher: RobloxLogWatcher,
    grace_sec: float,
    sleep_ms_fn: Callable[[float], bool],
    is_active_fn: Callable[[], bool] | None,
    stop_event: threading.Event | None,
    clock_fn: Callable[[], float] = time.monotonic,
) -> bool:
    """Poll ``log_watcher`` every 1s up to ``grace_sec`` for a clean rejoin."""
    deadline = clock_fn() + max(0.0, float(grace_sec))
    while True:
        if stop_event is not None and stop_event.is_set():
            return False
        if is_active_fn is not None and not is_active_fn():
            return False
        res = log_watcher.poll()
        if res.get("joined") and not res.get("lost"):
            return True
        if clock_fn() >= deadline:
            return False
        if not sleep_ms_fn(1000):
            return False


def skip_loading_click_if_due(
    hwnd: int,
    input_driver: Any,
    frame_bgr: Any,
    vision: Any,
    log_watcher: RobloxLogWatcher | None,
    since_ts: float,
    last_skip_ts: float,
    last_play_try_ts: float,
    cfg: dict[str, Any] | None,
    stop_event: threading.Event | None,
    clock_fn: Callable[[], float] = time.monotonic,
) -> tuple[bool, float, float]:
    """Click loading screen or menu Play button when due, skipping if Play is visible."""
    now = clock_fn()
    if now - since_ts > SKIP_LOADING_MAX_SEC or now - last_skip_ts < SKIP_EVERY_SEC:
        return (False, last_skip_ts, last_play_try_ts)

    if (
        vision is not None
        and hasattr(vision, "find_play_button_mmacro")
        and frame_bgr is not None
        and vision.find_play_button_mmacro(frame_bgr, cfg) is not None
    ):
        return (False, last_skip_ts, last_play_try_ts)

    if log_watcher is not None and getattr(log_watcher, "in_menu", False):
        if now - last_play_try_ts < PLAY_RETRY_SEC:
            return (False, last_skip_ts, last_play_try_ts)
        coords = (cfg or {}).get("coords", {})
        px, py = coords.get("play_btn", [0.138, 0.9255])
        if input_driver.click_norm(hwnd, float(px), float(py), stop_event=stop_event, config=cfg):
            return (True, now, now)
        return (False, last_skip_ts, last_play_try_ts)

    if input_driver.click_norm(hwnd, 0.5, 0.5, stop_event=stop_event, config=cfg):
        return (True, now, last_play_try_ts)
    return (False, last_skip_ts, last_play_try_ts)


def _resolve_roblox_protocol_command(scheme: str = "roblox") -> str | None:
    """Resolve the Windows protocol handler executable for ``roblox`` / ``roblox-player``."""
    if not IS_WINDOWS:
        return None
    try:
        import winreg
    except ImportError:
        return None

    candidates = (
        (winreg.HKEY_CURRENT_USER, rf"Software\Classes\{scheme}\shell\open\command"),
        (winreg.HKEY_CLASSES_ROOT, rf"{scheme}\shell\open\command"),
    )
    for root, subkey in candidates:
        try:
            with winreg.OpenKey(root, subkey) as key:
                val, _ = winreg.QueryValueEx(key, "")
        except OSError:
            continue
        raw_cmd = str(val or "").strip()
        if not raw_cmd:
            continue
        if raw_cmd.startswith('"'):
            end_q = raw_cmd.find('"', 1)
            exe_path = raw_cmd[1:end_q] if end_q > 1 else raw_cmd.strip('"')
        else:
            cleaned = re.sub(r'\s+(?:%\d+|%\*|"%1"|"\*%")', "", raw_cmd).strip()
            m_exe = re.match(r"^(.+?\.exe)\b", cleaned, re.IGNORECASE)
            exe_path = m_exe.group(1) if m_exe else cleaned.split()[0]
        exe_path = os.path.expandvars(exe_path.strip().strip('"'))
        if exe_path and Path(exe_path).is_file():
            return exe_path
    return None


def launch_roblox_clean_env(deeplink: str) -> bool:
    """Launch a ``roblox://`` deeplink with PyInstaller environment variables stripped."""
    target = (deeplink or "").strip()
    if not target or not IS_WINDOWS:
        return False

    lower = target.lower()
    protocol_scheme: str | None = None
    if lower.startswith("roblox-player:"):
        protocol_scheme = "roblox-player"
    elif lower.startswith("roblox://"):
        protocol_scheme = "roblox"

    with _ENV_LAUNCH_LOCK:
        saved: dict[str, str] = {}
        for var in _PYINSTALLER_ENV_VARS:
            val = os.environ.pop(var, None)
            if val is not None:
                saved[var] = val
        try:
            if protocol_scheme is not None:
                exe_path = _resolve_roblox_protocol_command(protocol_scheme)
                if exe_path:
                    try:
                        subprocess.Popen([exe_path, target], close_fds=True)
                        return True
                    except Exception:
                        pass
            try:
                os.startfile(target)  # type: ignore[attr-defined]
                return True
            except Exception:
                pass
            try:
                res = ctypes.windll.shell32.ShellExecuteW(None, "open", target, None, None, 1)
                return int(res) > 32
            except Exception:
                return False
        finally:
            for var, val in saved.items():
                os.environ[var] = val


def close_session_roblox_processes(session_id: int | None = None) -> int:
    """Terminate hung ``RobloxPlayerBeta.exe`` processes only in ``session_id``."""
    if not IS_WINDOWS or _kernel32 is None:
        return 0

    if session_id is None:
        cur_sid = wintypes.DWORD(0)
        if not _kernel32.ProcessIdToSessionId(
            _kernel32.GetCurrentProcessId(), ctypes.byref(cur_sid)
        ):
            return 0
        target_sid = int(cur_sid.value)
    else:
        target_sid = int(session_id)

    snap = _kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if not snap or snap == INVALID_HANDLE_VALUE:
        return 0

    killed = 0
    try:
        pe = PROCESSENTRY32W()
        pe.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        if not _kernel32.Process32FirstW(snap, ctypes.byref(pe)):
            return 0
        while True:
            name = (pe.szExeFile or "").lower()
            pid = int(pe.th32ProcessID)
            if name == "robloxplayerbeta.exe" and pid > 0:
                sid = wintypes.DWORD(0)
                if (
                    _kernel32.ProcessIdToSessionId(pid, ctypes.byref(sid))
                    and int(sid.value) == target_sid
                ):
                    proc_h = _kernel32.OpenProcess(PROCESS_TERMINATE, False, pid)
                    if proc_h:
                        try:
                            if _kernel32.TerminateProcess(proc_h, 0):
                                killed += 1
                        finally:
                            _kernel32.CloseHandle(proc_h)
            if not _kernel32.Process32NextW(snap, ctypes.byref(pe)):
                break
    finally:
        _kernel32.CloseHandle(snap)

    return killed
