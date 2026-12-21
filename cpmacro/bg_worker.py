"""Child Session background worker (--bg-worker) and file-based IPC helpers."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
from typing import Any

import cv2

from cpmacro.child_session import (
    build_roblox_deeplink,
    disable_background_worker_task,
    is_running_in_child_session,
    logoff_child_session,
)
from cpmacro.config_manager import ConfigManager, get_mutable_root
from cpmacro.discord_notifier import DiscordNotifier
from cpmacro.input_driver import InputDriver, ensure_english_keyboard_layout
from cpmacro.macro_engine import MacroEngine, MacroState
from cpmacro.mmacro_join import (
    CLOSED_SETTLE_SEC,
    RobloxLogWatcher,
    close_session_roblox_processes,
    launch_roblox_clean_env,
)
from cpmacro.resource_optimizer import ResourceOptimizer
from cpmacro.window_capture import (
    capture_window_bgr,
    enable_dpi_awareness,
    get_client_size,
    list_roblox_windows,
)

IS_WINDOWS = sys.platform == "win32"

SYNCHRONIZE = 0x00100000
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
STILL_ACTIVE = 259

WORKER_HEARTBEAT_MAX_AGE_SEC = 5.0
ROBLOX_LAUNCH_COOLDOWN_SEC = 25.0
TIDY_INTERVAL_BOOT_SEC = 0.8
TIDY_INTERVAL_STEADY_SEC = 4.0
TIDY_INTERVAL_SEC = TIDY_INTERVAL_BOOT_SEC
STATUS_INTERVAL_SEC = 1.0

GWL_STYLE = -16
STYLE_STRIP_MASK = 0x00C40000 | 0x01000000
SWP_FRAMECHANGED_SHOW = 0x0060  # SWP_FRAMECHANGED (0x0020) | SWP_SHOWWINDOW (0x0040)
SW_HIDE = 0
SW_SHOW = 5
SW_MINIMIZE = 6

SHELL_CLASSES = frozenset(
    {
        "Shell_TrayWnd",
        "Shell_SecondaryTrayWnd",
        "Progman",
        "WorkerW",
        "DV2ControlHost",
        "Windows.UI.Core.CoreWindow",
    }
)

_cmd_write_lock = threading.Lock()

if IS_WINDOWS:
    import winreg

    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    _user32.EnumWindows.argtypes = [WNDENUMPROC, wintypes.LPARAM]
    _user32.EnumWindows.restype = wintypes.BOOL

    _user32.IsWindowVisible.argtypes = [wintypes.HWND]
    _user32.IsWindowVisible.restype = wintypes.BOOL

    _user32.IsIconic.argtypes = [wintypes.HWND]
    _user32.IsIconic.restype = wintypes.BOOL

    _user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    _user32.GetClassNameW.restype = ctypes.c_int

    _user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    _user32.GetWindowTextLengthW.restype = ctypes.c_int

    _user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    _user32.GetWindowTextW.restype = ctypes.c_int

    _user32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
    _user32.FindWindowW.restype = wintypes.HWND

    _user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    _user32.ShowWindow.restype = wintypes.BOOL

    _user32.GetSystemMetrics.argtypes = [ctypes.c_int]
    _user32.GetSystemMetrics.restype = ctypes.c_int

    _user32.SetWindowPos.argtypes = [
        wintypes.HWND,
        wintypes.HWND,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.UINT,
    ]
    _user32.SetWindowPos.restype = wintypes.BOOL

    if hasattr(_user32, "GetWindowLongPtrW"):
        _user32.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
        _user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
        _user32.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
        _user32.SetWindowLongPtrW.restype = ctypes.c_ssize_t
        _get_window_long = _user32.GetWindowLongPtrW
        _set_window_long = _user32.SetWindowLongPtrW
    else:
        _user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
        _user32.GetWindowLongW.restype = wintypes.LONG
        _user32.SetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.LONG]
        _user32.SetWindowLongW.restype = wintypes.LONG
        _get_window_long = _user32.GetWindowLongW
        _set_window_long = _user32.SetWindowLongW

    _kernel32.GetCurrentProcessId.argtypes = []
    _kernel32.GetCurrentProcessId.restype = wintypes.DWORD

    _kernel32.ProcessIdToSessionId.argtypes = [wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    _kernel32.ProcessIdToSessionId.restype = wintypes.BOOL

    _kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _kernel32.OpenProcess.restype = wintypes.HANDLE

    _kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    _kernel32.GetExitCodeProcess.restype = wintypes.BOOL

    _kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    _kernel32.CloseHandle.restype = wintypes.BOOL
else:
    winreg = None  # type: ignore[assignment]
    _user32 = None
    _kernel32 = None
    _get_window_long = None
    _set_window_long = None


def get_bg_ipc_dir() -> Path:
    """Return path to config/bg_ipc directory."""
    return get_mutable_root() / "config" / "bg_ipc"


def get_worker_status_path(ipc_dir: Path | None = None) -> Path:
    return (ipc_dir or get_bg_ipc_dir()) / "worker_status.json"


def get_worker_cmd_path(ipc_dir: Path | None = None) -> Path:
    return (ipc_dir or get_bg_ipc_dir()) / "worker_cmd.json"


def get_worker_snapshot_path(ipc_dir: Path | None = None) -> Path:
    return (ipc_dir or get_bg_ipc_dir()) / "snapshot.png"


def get_session_lease_path(ipc_dir: Path | None = None) -> Path:
    return (ipc_dir or get_bg_ipc_dir()) / "session_lease.json"


def is_process_alive(pid: int) -> bool:
    """Return True if the process with the given PID is currently running."""
    try:
        target_pid = int(pid)
    except (TypeError, ValueError):
        return False
    if target_pid <= 0:
        return False

    if IS_WINDOWS and _kernel32 is not None:
        handle = _kernel32.OpenProcess(
            SYNCHRONIZE | PROCESS_QUERY_LIMITED_INFORMATION,
            False,
            target_pid,
        )
        if not handle:
            return ctypes.get_last_error() == 5
        try:
            exit_code = wintypes.DWORD(0)
            if not _kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                return False
            return int(exit_code.value) == STILL_ACTIVE
        finally:
            _kernel32.CloseHandle(handle)

    try:
        os.kill(target_pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def write_session_lease(host_pid: int | None = None, ipc_dir: Path | None = None) -> Path:
    """Atomically write session_lease.json claiming ownership of the Child Session."""
    lease_path = get_session_lease_path(ipc_dir)
    payload = {
        "owner": "cpmacro",
        "host_pid": int(host_pid or os.getpid()),
        "created_at": time.time(),
    }
    _atomic_write_json(lease_path, payload)
    return lease_path


def read_session_lease(ipc_dir: Path | None = None) -> dict[str, Any] | None:
    """Read session_lease.json if present and valid JSON."""
    return _read_json_safe(get_session_lease_path(ipc_dir))


def clear_session_lease(ipc_dir: Path | None = None) -> None:
    """Remove session_lease.json if it exists."""
    lease_path = get_session_lease_path(ipc_dir)
    try:
        if lease_path.exists():
            lease_path.unlink()
    except OSError:
        pass


def is_session_lease_valid(ipc_dir: Path | None = None) -> bool:
    """Return True if session_lease.json exists, is owned by cpmacro, and host_pid is alive."""
    lease = read_session_lease(ipc_dir)
    if not lease or lease.get("owner") != "cpmacro":
        return False
    try:
        host_pid = int(lease.get("host_pid", 0))
    except (TypeError, ValueError):
        return False
    if host_pid <= 0:
        return False
    return is_process_alive(host_pid)


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{path.name}_",
        suffix=".tmp",
        dir=str(path.parent),
    )
    try:
        with os.fdopen(fd, "wb") as tmp_file:
            tmp_file.write(data)
            tmp_file.flush()
        for attempt in range(6):
            try:
                os.replace(tmp_name, path)
                break
            except (PermissionError, OSError):
                if attempt >= 5:
                    raise
                time.sleep(0.015 * (attempt + 1))
    except Exception:
        if os.path.exists(tmp_name):
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
        raise


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    encoded = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    _atomic_write_bytes(path, encoded)


def _read_json_safe(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, json.JSONDecodeError, ValueError):
        return None


def clear_bg_ipc_files(ipc_dir: Path | None = None) -> None:
    """Remove stale IPC files before starting or after stopping background mode."""
    for path in (
        get_worker_status_path(ipc_dir),
        get_worker_cmd_path(ipc_dir),
        get_worker_snapshot_path(ipc_dir),
    ):
        try:
            if path.exists():
                path.unlink()
        except OSError:
            pass


def read_worker_status(
    max_age_sec: float = WORKER_HEARTBEAT_MAX_AGE_SEC,
    ipc_dir: Path | None = None,
) -> tuple[bool, dict[str, Any] | None]:
    """Read worker_status.json and return ``(is_active, status_dict)``."""
    data = _read_json_safe(get_worker_status_path(ipc_dir))
    if not data:
        return False, None
    try:
        ts = float(data.get("timestamp", 0.0))
    except (TypeError, ValueError):
        return False, None
    if ts <= 0.0:
        return False, data
    age = time.time() - ts
    is_active = age < max_age_sec
    return is_active, data


def is_bg_worker_active(
    max_age_sec: float = WORKER_HEARTBEAT_MAX_AGE_SEC,
    ipc_dir: Path | None = None,
) -> bool:
    """Return True if worker_status.json has a fresh heartbeat (< max_age_sec)."""
    active, _ = read_worker_status(max_age_sec=max_age_sec, ipc_dir=ipc_dir)
    return active


def send_worker_command(
    action: str,
    payload: dict[str, Any] | None = None,
    wait_timeout_sec: float = 2.5,
    ipc_dir: Path | None = None,
) -> tuple[int, dict[str, Any] | None]:
    """Write an incremented seq command to worker_cmd.json and optionally wait for ack."""
    cmd_path = get_worker_cmd_path(ipc_dir)
    status_path = get_worker_status_path(ipc_dir)

    with _cmd_write_lock:
        cur_cmd = _read_json_safe(cmd_path) or {}
        cur_status = _read_json_safe(status_path) or {}
        try:
            cmd_seq = int(cur_cmd.get("seq", 0))
        except (TypeError, ValueError):
            cmd_seq = 0
        try:
            status_seq = int(cur_status.get("last_cmd_seq", 0))
        except (TypeError, ValueError):
            status_seq = 0
        next_seq = max(cmd_seq, status_seq) + 1
        cmd_obj: dict[str, Any] = {
            "seq": next_seq,
            "action": action,
            "timestamp": time.time(),
        }
        if payload:
            cmd_obj.update(payload)
        _atomic_write_json(cmd_path, cmd_obj)

    if wait_timeout_sec <= 0.0:
        return next_seq, _read_json_safe(status_path)

    deadline = time.monotonic() + wait_timeout_sec
    latest_status: dict[str, Any] | None = None
    while time.monotonic() < deadline:
        latest_status = _read_json_safe(status_path)
        if latest_status is not None:
            try:
                if int(latest_status.get("last_cmd_seq", 0)) >= next_seq:
                    return next_seq, latest_status
            except (TypeError, ValueError):
                pass
        time.sleep(0.04)
    return next_seq, latest_status


def quiet_startup(session_id: int) -> bool:
    """Suppress Windows Explorer startup apps/first-run noise inside the Child Session."""
    if not IS_WINDOWS or winreg is None or session_id <= 0:
        return False
    subkey = rf"Software\Microsoft\Windows\CurrentVersion\Explorer\SessionInfo\{int(session_id)}\Startup"
    try:
        with winreg.CreateKeyEx(
            winreg.HKEY_CURRENT_USER,
            subkey,
            0,
            winreg.KEY_SET_VALUE,
        ) as key:
            winreg.SetValueEx(key, "RunStuffHasBeenRun", 0, winreg.REG_DWORD, 1)
            winreg.SetValueEx(key, "StartupHasBeenRun", 0, winreg.REG_DWORD, 1)
            return True
    except OSError:
        return False


def _get_window_class(hwnd: int) -> str:
    if not IS_WINDOWS or _user32 is None:
        return ""
    buf = ctypes.create_unicode_buffer(256)
    n = _user32.GetClassNameW(wintypes.HWND(hwnd), buf, 256)
    return buf.value[:n] if n > 0 else ""


def _get_window_title(hwnd: int) -> str:
    if not IS_WINDOWS or _user32 is None:
        return ""
    length = _user32.GetWindowTextLengthW(wintypes.HWND(hwnd))
    if length <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(length + 1)
    _user32.GetWindowTextW(wintypes.HWND(hwnd), buf, length + 1)
    return buf.value


def _set_tray_visibility(visible: bool) -> None:
    if not IS_WINDOWS or _user32 is None:
        return
    tray = _user32.FindWindowW("Shell_TrayWnd", None)
    if tray:
        _user32.ShowWindow(wintypes.HWND(tray), SW_SHOW if visible else SW_HIDE)


def tidy_session_windows() -> int | None:
    """Make Roblox borderless fullscreen in the Child Session, minimize clutter, hide taskbar."""
    if not IS_WINDOWS or _user32 is None or _get_window_long is None or _set_window_long is None:
        return None

    roblox_windows = list_roblox_windows()
    roblox_hwnds = {int(w["hwnd"]) for w in roblox_windows}
    primary_roblox_hwnd = int(roblox_windows[0]["hwnd"]) if roblox_windows else None

    sw = _user32.GetSystemMetrics(0) or 1920
    sh = _user32.GetSystemMetrics(1) or 1080

    for hwnd in roblox_hwnds:
        hwnd_t = wintypes.HWND(hwnd)
        style = _get_window_long(hwnd_t, GWL_STYLE)
        new_style = style & ~STYLE_STRIP_MASK
        cw, ch = get_client_size(hwnd)
        if new_style != style:
            _set_window_long(hwnd_t, GWL_STYLE, new_style)
        if new_style != style or (cw, ch) != (sw, sh):
            _user32.SetWindowPos(hwnd_t, 0, 0, 0, sw, sh, SWP_FRAMECHANGED_SHOW)

    @WNDENUMPROC
    def _minimize_non_roblox(hwnd: int, _lparam: int) -> bool:
        if hwnd in roblox_hwnds:
            return True
        if not _user32.IsWindowVisible(hwnd):
            return True
        cls = _get_window_class(hwnd)
        if cls in SHELL_CLASSES:
            return True
        title = _get_window_title(hwnd)
        if not title:
            return True
        if not _user32.IsIconic(hwnd):
            _user32.ShowWindow(wintypes.HWND(hwnd), SW_MINIMIZE)
        return True

    _user32.EnumWindows(_minimize_non_roblox, 0)
    _set_tray_visibility(False)
    return primary_roblox_hwnd


def _get_current_session_id() -> int:
    if not IS_WINDOWS or _kernel32 is None:
        return 0
    pid = _kernel32.GetCurrentProcessId()
    sid = wintypes.DWORD(0)
    if _kernel32.ProcessIdToSessionId(pid, ctypes.byref(sid)):
        return int(sid.value)
    return 0


def run_bg_worker(ipc_dir: Path | None = None) -> int:
    """Entrypoint for --bg-worker inside Windows Child Session."""
    if not is_running_in_child_session():
        return 0
    if not is_session_lease_valid(ipc_dir=ipc_dir):
        return 0

    enable_dpi_awareness()
    boot_mono = time.monotonic()
    session_id = _get_current_session_id()
    quiet_startup_ok = quiet_startup(session_id)
    ensure_english_keyboard_layout(None)

    optimizer = ResourceOptimizer()

    config_manager = ConfigManager()
    optimizer.maybe_cleanup_startup_apps(
        session_id, config_manager.get(), now_mono=boot_mono, force=True
    )
    input_driver = InputDriver(config_getter=config_manager.get)
    discord = DiscordNotifier(
        webhook_getter=lambda: config_manager.get().get("discord_webhook_url", "")
    )

    status_path = get_worker_status_path(ipc_dir)
    cmd_path = get_worker_cmd_path(ipc_dir)
    snapshot_path = get_worker_snapshot_path(ipc_dir)
    status_path.parent.mkdir(parents=True, exist_ok=True)

    start_wall = time.time()
    last_cfg_mtime = 0.0
    if config_manager.user_path.is_file():
        last_cfg_mtime = config_manager.user_path.stat().st_mtime

    last_tidy_mono = 0.0
    last_status_mono = 0.0
    last_launch_mono = -ROBLOX_LAUNCH_COOLDOWN_SEC
    launch_lock = threading.Lock()
    roblox_ready = False
    roblox_pid: int | None = None
    last_telemetry_mono = 0.0
    roblox_attached_mono = 0.0
    resources_telemetry: dict[str, Any] = {}

    last_seq = 0
    last_cmd_seq = 0
    last_cmd_action = ""
    last_cmd_ok = True
    last_cmd_error = ""

    log_watcher = RobloxLogWatcher()
    log_watcher.reset(seek_to_end=True)

    def _launch_roblox_deeplink(force: bool = False) -> bool:
        nonlocal last_launch_mono, last_cmd_error
        cooldown = 8.0 if force else ROBLOX_LAUNCH_COOLDOWN_SEC
        with launch_lock:
            now_m = time.monotonic()
            if now_m - last_launch_mono < cooldown:
                return False
            last_launch_mono = now_m
        closed = close_session_roblox_processes(session_id)
        if closed > 0:
            engine.attach_window(None)
            time.sleep(CLOSED_SETTLE_SEC)
        try:
            config_manager.reload()
        except Exception:
            pass
        cfg = config_manager.get()
        try:
            from cpmacro.fps_sync import sync_roblox_fps_cap

            sync_roblox_fps_cap(cfg)
        except Exception:
            pass
        deeplink = build_roblox_deeplink(cfg.get("private_server_link", ""))
        ok = launch_roblox_clean_env(deeplink)
        if not ok:
            last_cmd_error = "Không thể mở Roblox deeplink"
        return ok

    engine = MacroEngine(
        config_manager=config_manager,
        input_driver=input_driver,
        discord_notifier=discord,
        reconnect_fn=lambda: _launch_roblox_deeplink(force=True),
        log_watcher=log_watcher,
    )

    def _write_status() -> None:
        engine_status = engine.get_status()
        t_dir = config_manager.templates_dir
        templates = sorted(p.name for p in t_dir.glob("*.png")) if t_dir.exists() else []
        payload: dict[str, Any] = {
            **engine_status,
            "timestamp": time.time(),
            "session_id": session_id,
            "roblox_ready": roblox_ready,
            "attached_hwnd": engine_status.get("attached_hwnd"),
            "templates_present": templates,
            "resources": resources_telemetry,
            "last_cmd_seq": last_cmd_seq,
            "last_cmd_action": last_cmd_action,
            "last_cmd_ok": last_cmd_ok,
            "last_cmd_error": last_cmd_error,
        }
        _atomic_write_json(status_path, payload)

    def _has_pending_shutdown_cmd() -> dict[str, Any] | None:
        pending = _read_json_safe(cmd_path)
        if not pending or str(pending.get("action") or "") != "shutdown_worker":
            return None
        try:
            p_seq = int(pending.get("seq", 0))
            p_ts = float(pending.get("timestamp", 0.0))
        except (TypeError, ValueError):
            return None
        if p_seq > last_seq and (p_ts == 0.0 or p_ts >= start_wall - 2.0):
            return pending
        return None

    orphan_logoff = False
    try:
        while True:
            shutdown_cmd = _has_pending_shutdown_cmd()
            if shutdown_cmd is not None:
                last_seq = int(shutdown_cmd.get("seq", last_seq))
                last_cmd_seq = last_seq
                last_cmd_action = "shutdown_worker"
                last_cmd_ok = True
                last_cmd_error = ""
                engine.stop()
                _write_status()
                break

            if not is_session_lease_valid(ipc_dir=ipc_dir):
                shutdown_cmd = _has_pending_shutdown_cmd()
                if shutdown_cmd is not None:
                    last_seq = int(shutdown_cmd.get("seq", last_seq))
                    last_cmd_seq = last_seq
                    last_cmd_action = "shutdown_worker"
                    last_cmd_ok = True
                    last_cmd_error = ""
                    engine.stop()
                    _write_status()
                    break
                orphan_logoff = True
                engine.stop()
                break

            now_mono = time.monotonic()

            if not quiet_startup_ok and (now_mono - boot_mono) <= 5.0:
                quiet_startup_ok = quiet_startup(session_id)

            # Sync settings edited from Console WebUI
            try:
                if config_manager.user_path.is_file():
                    mtime = config_manager.user_path.stat().st_mtime
                    if mtime != last_cfg_mtime:
                        config_manager.reload()
                        last_cfg_mtime = mtime
            except OSError:
                pass

            startup_sweep_interval = 2.5 if (now_mono - boot_mono) <= 45.0 else 30.0
            optimizer.maybe_cleanup_startup_apps(
                session_id,
                config_manager.get(),
                now_mono=now_mono,
                interval_sec=startup_sweep_interval,
            )

            tidy_interval = TIDY_INTERVAL_STEADY_SEC if roblox_ready else TIDY_INTERVAL_BOOT_SEC
            pid_changed_this_tick = False
            if now_mono - last_tidy_mono >= tidy_interval:
                last_tidy_mono = now_mono
                roblox_hwnd = tidy_session_windows()
                if roblox_hwnd:
                    cw, _ch = get_client_size(roblox_hwnd)
                    if cw >= 800:
                        roblox_ready = True
                        newly_attached = engine.get_status().get("attached_hwnd") != roblox_hwnd
                        if newly_attached:
                            engine.attach_window(roblox_hwnd)
                        new_pid = optimizer.get_hwnd_pid(roblox_hwnd)
                        pid_changed = new_pid != roblox_pid
                        roblox_pid = new_pid
                        if newly_attached or pid_changed:
                            roblox_attached_mono = now_mono
                            ensure_english_keyboard_layout(roblox_hwnd)
                            fg_ok = input_driver.force_foreground_window(roblox_hwnd)
                            engine._log_join_trace(
                                f"bg_worker attach hwnd={roblox_hwnd} pid={roblox_pid} "
                                f"newly={newly_attached} pid_changed={pid_changed} fg_ok={fg_ok}"
                            )
                        if pid_changed:
                            pid_changed_this_tick = True
                            if not roblox_pid:
                                resources_telemetry = optimizer.collect_telemetry(
                                    None, config_manager.get()
                                )
                                last_telemetry_mono = now_mono
                    else:
                        roblox_ready = False
                else:
                    roblox_ready = False
                    if roblox_pid is not None:
                        roblox_pid = None
                        roblox_attached_mono = 0.0
                        resources_telemetry = optimizer.collect_telemetry(None, config_manager.get())
                        last_telemetry_mono = now_mono
                    if engine.get_status().get("attached_hwnd") is not None:
                        engine.attach_window(None)
                    _launch_roblox_deeplink()

            if roblox_pid:
                cfg_cur = config_manager.get()
                state = engine.get_status().get("state")
                boost_enabled = bool(
                    cfg_cur.get("resource_opt", {}).get("boost_during_join_and_walk", True)
                )
                in_idle_state = state in (
                    MacroState.STOPPED,
                    MacroState.PAUSED,
                    MacroState.RARE_AURA_PAUSED,
                    MacroState.OUT_OF_POTIONS,
                )
                in_active_afk_craft = state in (
                    MacroState.CAULDRON_SPAM,
                    MacroState.SCHEDULED_PURGE,
                )
                boot_grace_active = (
                    roblox_attached_mono > 0.0 and (now_mono - roblox_attached_mono) < 60.0
                )
                if in_idle_state:
                    need_boost = True
                else:
                    need_boost = boost_enabled and (
                        (not in_active_afk_craft) or boot_grace_active
                    )
                optimizer.set_boost_mode(roblox_pid, need_boost, cfg_cur)
                if pid_changed_this_tick:
                    resources_telemetry = optimizer.collect_telemetry(roblox_pid, cfg_cur)
                    last_telemetry_mono = now_mono
                if not need_boost and not in_idle_state:
                    optimizer.maybe_periodic_trim(roblox_pid, cfg_cur, now_mono)
                    optimizer.maybe_cleanup_webview2(session_id, cfg_cur, now_mono=now_mono)

            if now_mono - last_telemetry_mono >= 2.0:
                last_telemetry_mono = now_mono
                resources_telemetry = optimizer.collect_telemetry(roblox_pid, config_manager.get())

            cmd = _read_json_safe(cmd_path)
            if cmd:
                try:
                    seq = int(cmd.get("seq", 0))
                    cmd_ts = float(cmd.get("timestamp", 0.0))
                except (TypeError, ValueError):
                    seq = 0
                    cmd_ts = 0.0

                if seq > last_seq and (cmd_ts == 0.0 or cmd_ts >= start_wall - 2.0):
                    last_seq = seq
                    action = str(cmd.get("action") or "")
                    last_cmd_seq = seq
                    last_cmd_action = action
                    last_cmd_ok = True
                    last_cmd_error = ""

                    if action == "start":
                        last_cmd_ok = engine.start()
                        if not last_cmd_ok:
                            last_cmd_error = engine.get_status().get("last_error", "")
                    elif action == "start_full_afk":
                        last_cmd_ok = engine.start_full_afk()
                        if not last_cmd_ok:
                            last_cmd_error = engine.get_status().get("last_error", "")
                    elif action == "pause":
                        engine.pause()
                    elif action == "toggle":
                        engine.toggle_start_pause()
                    elif action == "stop":
                        engine.stop()
                    elif action == "purge_now":
                        last_cmd_ok = engine.trigger_purge_now()
                        if not last_cmd_ok:
                            last_cmd_error = engine.get_status().get("last_error", "")
                    elif action == "walk_to_cauldron":
                        last_cmd_ok = engine.trigger_walk_to_cauldron_now()
                        if not last_cmd_ok:
                            last_cmd_error = engine.get_status().get("last_error", "")
                    elif action == "configure_aura_filter":
                        last_cmd_ok = engine.trigger_configure_aura_filter_now()
                        if not last_cmd_ok:
                            last_cmd_error = engine.get_status().get("last_error", "")
                    elif action == "relaunch_ps":
                        last_cmd_ok = _launch_roblox_deeplink(force=True)
                        if not last_cmd_ok and not last_cmd_error:
                            last_cmd_error = "Đang trong thời gian chờ khởi chạy lại Roblox"
                    elif action == "optimize_now":
                        cfg_cur = config_manager.get()
                        cur_state = engine.get_status().get("state")
                        if roblox_pid:
                            if cur_state in (MacroState.CAULDRON_SPAM, MacroState.SCHEDULED_PURGE):
                                optimizer.apply_roblox_limits(roblox_pid, cfg_cur, force=True)
                            else:
                                optimizer.restore_roblox_defaults(roblox_pid)
                        optimizer.trim_process_ram(roblox_pid, include_self=True)
                        optimizer.maybe_cleanup_webview2(
                            session_id, cfg_cur, now_mono=now_mono, force=True
                        )
                        optimizer.maybe_cleanup_startup_apps(
                            session_id, cfg_cur, now_mono=now_mono, force=True
                        )
                        resources_telemetry = optimizer.collect_telemetry(roblox_pid, cfg_cur)
                        last_telemetry_mono = now_mono
                    elif action == "capture_snapshot":
                        hwnd = engine.get_status().get("attached_hwnd")
                        if not hwnd:
                            last_cmd_ok = False
                            last_cmd_error = "No Roblox window attached"
                        else:
                            frame, cap_status = capture_window_bgr(int(hwnd))
                            if cap_status != "OK" or frame is None:
                                last_cmd_ok = False
                                last_cmd_error = f"Capture failed: {cap_status}"
                            else:
                                ok_enc, encoded = cv2.imencode(".png", frame)
                                if not ok_enc:
                                    last_cmd_ok = False
                                    last_cmd_error = "PNG encode failed"
                                else:
                                    _atomic_write_bytes(snapshot_path, encoded.tobytes())
                    elif action == "test_click":
                        hwnd = engine.get_status().get("attached_hwnd")
                        if not hwnd:
                            last_cmd_ok = False
                            last_cmd_error = "No Roblox window attached"
                        else:
                            cfg = config_manager.get()
                            key = cmd.get("key")
                            rx = cmd.get("rx")
                            ry = cmd.get("ry")
                            if key and key in cfg.get("coords", {}) and cfg["coords"][key] is not None:
                                rx, ry = cfg["coords"][key]
                            if rx is None or ry is None:
                                last_cmd_ok = False
                                last_cmd_error = "Missing coordinates"
                            else:
                                last_cmd_ok = bool(
                                    input_driver.click_norm(int(hwnd), float(rx), float(ry), config=cfg)
                                )
                    elif action == "shutdown_worker":
                        engine.stop()
                        _write_status()
                        break
                    else:
                        last_cmd_ok = False
                        last_cmd_error = f"Unknown action '{action}'"

                    _write_status()
                    last_status_mono = now_mono

            if now_mono - last_status_mono >= STATUS_INTERVAL_SEC:
                last_status_mono = now_mono
                _write_status()

            time.sleep(1.0 if roblox_ready else 0.35)
    finally:
        _set_tray_visibility(True)
        optimizer.close()
        engine.shutdown()
        discord.stop()
        try:
            if status_path.exists():
                status_path.unlink()
        except OSError:
            pass
        if orphan_logoff and _has_pending_shutdown_cmd() is None:
            try:
                close_session_roblox_processes(session_id)
                disable_background_worker_task()
                clear_session_lease(ipc_dir=ipc_dir)
                logoff_child_session(session_id)
            except Exception:
                pass

    return 0
