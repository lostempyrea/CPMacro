"""Pure ctypes Windows external CPU & RAM optimizer and live process telemetry."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import gc
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
from typing import Any

from cpmacro.child_session import is_running_in_child_session

IS_WINDOWS = sys.platform == "win32"

NORMAL_PRIORITY_CLASS = 0x00000020
BELOW_NORMAL_PRIORITY_CLASS = 0x00004000
IDLE_PRIORITY_CLASS = 0x00000040

PRIORITY_CLASS_MAP: dict[str, int] = {
    "normal": NORMAL_PRIORITY_CLASS,
    "below_normal": BELOW_NORMAL_PRIORITY_CLASS,
    "idle": IDLE_PRIORITY_CLASS,
}

PROCESS_TERMINATE = 0x0001
PROCESS_SET_QUOTA = 0x0100
PROCESS_SET_INFORMATION = 0x0200
PROCESS_QUERY_INFORMATION = 0x0400
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

TH32CS_SNAPPROCESS = 0x00000002
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

JobObjectCpuRateControlInformation = 15
JOB_OBJECT_CPU_RATE_CONTROL_ENABLE = 0x1
JOB_OBJECT_CPU_RATE_CONTROL_HARD_CAP = 0x4


class FILETIME(ctypes.Structure):
    """Win32 64-bit file time structure (100-nanosecond intervals)."""

    _fields_ = [
        ("dwLowDateTime", wintypes.DWORD),
        ("dwHighDateTime", wintypes.DWORD),
    ]


class PROCESS_MEMORY_COUNTERS_EX(ctypes.Structure):
    """Win32 extended process memory counters structure (64-bit safe)."""

    _fields_ = [
        ("cb", wintypes.DWORD),
        ("PageFaultCount", wintypes.DWORD),
        ("PeakWorkingSetSize", ctypes.c_size_t),
        ("WorkingSetSize", ctypes.c_size_t),
        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
        ("PagefileUsage", ctypes.c_size_t),
        ("PeakPagefileUsage", ctypes.c_size_t),
        ("PrivateUsage", ctypes.c_size_t),
    ]


class _CPU_RATE_MIN_MAX(ctypes.Structure):
    _fields_ = [
        ("MinRate", wintypes.WORD),
        ("MaxRate", wintypes.WORD),
    ]


class _CPU_RATE_UNION(ctypes.Union):
    _anonymous_ = ("_min_max",)
    _fields_ = [
        ("CpuRate", wintypes.DWORD),
        ("Weight", wintypes.DWORD),
        ("_min_max", _CPU_RATE_MIN_MAX),
    ]


class JOBOBJECT_CPU_RATE_CONTROL_INFORMATION(ctypes.Structure):
    """Win32 Job Object CPU rate control structure (info class 15)."""

    _anonymous_ = ("_u",)
    _fields_ = [
        ("ControlFlags", wintypes.DWORD),
        ("_u", _CPU_RATE_UNION),
    ]


class PROCESSENTRY32W(ctypes.Structure):
    """Win32 Toolhelp process entry structure."""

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


if IS_WINDOWS:
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    try:
        _psapi: Any = ctypes.WinDLL("psapi", use_last_error=True)
    except OSError:
        _psapi = None

    _kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _kernel32.OpenProcess.restype = wintypes.HANDLE

    _kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    _kernel32.CloseHandle.restype = wintypes.BOOL

    _kernel32.GetCurrentProcess.argtypes = []
    _kernel32.GetCurrentProcess.restype = wintypes.HANDLE

    _kernel32.GetCurrentProcessId.argtypes = []
    _kernel32.GetCurrentProcessId.restype = wintypes.DWORD

    _kernel32.SetPriorityClass.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    _kernel32.SetPriorityClass.restype = wintypes.BOOL

    _kernel32.SetProcessAffinityMask.argtypes = [wintypes.HANDLE, ctypes.c_size_t]
    _kernel32.SetProcessAffinityMask.restype = wintypes.BOOL

    _kernel32.GetProcessTimes.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(FILETIME),
        ctypes.POINTER(FILETIME),
        ctypes.POINTER(FILETIME),
        ctypes.POINTER(FILETIME),
    ]
    _kernel32.GetProcessTimes.restype = wintypes.BOOL

    _kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    _kernel32.CreateJobObjectW.restype = wintypes.HANDLE

    _kernel32.SetInformationJobObject.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
    ]
    _kernel32.SetInformationJobObject.restype = wintypes.BOOL

    _kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    _kernel32.AssignProcessToJobObject.restype = wintypes.BOOL

    _kernel32.SetProcessWorkingSetSizeEx.argtypes = [
        wintypes.HANDLE,
        ctypes.c_size_t,
        ctypes.c_size_t,
        wintypes.DWORD,
    ]
    _kernel32.SetProcessWorkingSetSizeEx.restype = wintypes.BOOL

    _kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    _kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE

    _kernel32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    _kernel32.Process32FirstW.restype = wintypes.BOOL

    _kernel32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    _kernel32.Process32NextW.restype = wintypes.BOOL

    _kernel32.ProcessIdToSessionId.argtypes = [wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    _kernel32.ProcessIdToSessionId.restype = wintypes.BOOL

    _kernel32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
    _kernel32.TerminateProcess.restype = wintypes.BOOL

    _kernel32.WTSGetActiveConsoleSessionId.argtypes = []
    _kernel32.WTSGetActiveConsoleSessionId.restype = wintypes.DWORD

    _kernel32.QueryFullProcessImageNameW.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.LPWSTR,
        ctypes.POINTER(wintypes.DWORD),
    ]
    _kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL

    _user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    _user32.GetWindowThreadProcessId.restype = wintypes.DWORD

    if _psapi is not None:
        if hasattr(_psapi, "EmptyWorkingSet"):
            _psapi.EmptyWorkingSet.argtypes = [wintypes.HANDLE]
            _psapi.EmptyWorkingSet.restype = wintypes.BOOL
        if hasattr(_psapi, "GetProcessMemoryInfo"):
            _psapi.GetProcessMemoryInfo.argtypes = [
                wintypes.HANDLE,
                ctypes.POINTER(PROCESS_MEMORY_COUNTERS_EX),
                wintypes.DWORD,
            ]
            _psapi.GetProcessMemoryInfo.restype = wintypes.BOOL

    if hasattr(_kernel32, "K32EmptyWorkingSet"):
        _kernel32.K32EmptyWorkingSet.argtypes = [wintypes.HANDLE]
        _kernel32.K32EmptyWorkingSet.restype = wintypes.BOOL
        _EmptyWorkingSet = _kernel32.K32EmptyWorkingSet
    elif _psapi is not None and hasattr(_psapi, "EmptyWorkingSet"):
        _EmptyWorkingSet = _psapi.EmptyWorkingSet
    else:
        _EmptyWorkingSet = None

    if hasattr(_kernel32, "K32GetProcessMemoryInfo"):
        _kernel32.K32GetProcessMemoryInfo.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(PROCESS_MEMORY_COUNTERS_EX),
            wintypes.DWORD,
        ]
        _kernel32.K32GetProcessMemoryInfo.restype = wintypes.BOOL
        _GetProcessMemoryInfo = _kernel32.K32GetProcessMemoryInfo
    elif _psapi is not None and hasattr(_psapi, "GetProcessMemoryInfo"):
        _GetProcessMemoryInfo = _psapi.GetProcessMemoryInfo
    else:
        _GetProcessMemoryInfo = None
else:
    _kernel32 = None
    _user32 = None
    _psapi = None
    _EmptyWorkingSet = None
    _GetProcessMemoryInfo = None


def _filetime_to_seconds(ft: FILETIME) -> float:
    ticks = (int(ft.dwHighDateTime) << 32) | int(ft.dwLowDateTime)
    return ticks / 10_000_000.0


def compute_last_n_cores_mask(max_cores: int, total_cores: int | None = None) -> int:
    """Compute a CPU affinity bitmask pinning to the last ``max_cores`` logical CPUs.

    Leaves Core 0 free for the user's desktop when ``0 < max_cores < total_cores``.
    Returns a mask covering all logical CPUs when ``max_cores <= 0`` or ``>= total_cores``.
    """
    total = max(1, int(os.cpu_count() or 1) if total_cores is None else int(total_cores))
    n = int(max_cores)
    if n <= 0 or n >= total:
        return (1 << total) - 1
    return ((1 << n) - 1) << (total - n)


def _open_process_with_fallback(pid: int, desired_rights: tuple[int, ...]) -> Any:
    if not IS_WINDOWS or _kernel32 is None or pid <= 0:
        return None
    for rights in desired_rights:
        handle = _kernel32.OpenProcess(rights, False, int(pid))
        if handle:
            return handle
    return None


def cleanup_session_webview2(session_id: int | None = None) -> int:
    """Terminate orphaned ``msedgewebview2.exe`` processes only inside ``session_id``."""
    if not IS_WINDOWS or _kernel32 is None:
        return 0

    if session_id is None:
        if not is_running_in_child_session():
            return 0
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
            if name == "msedgewebview2.exe" and pid > 0:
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


CHILD_SESSION_ALLOWED_EXES: frozenset[str] = frozenset(
    {
        "csrss.exe",
        "winlogon.exe",
        "dwm.exe",
        "fontdrvhost.exe",
        "sihost.exe",
        "taskhostw.exe",
        "explorer.exe",
        "ctfmon.exe",
        "rdpclip.exe",
        "tstheme.exe",
        "conhost.exe",
        "svchost.exe",
        "dllhost.exe",
        "runtimebroker.exe",
        "searchhost.exe",
        "startmenuexperiencehost.exe",
        "shellexperiencehost.exe",
        "textinputhost.exe",
        "applicationframehost.exe",
        "systemsettings.exe",
        "audiodg.exe",
        "smss.exe",
        "lsass.exe",
        "services.exe",
        "robloxplayerbeta.exe",
        "robloxplayerlauncher.exe",
        "bloxstrap.exe",
        "fishstrap.exe",
        "cpmacro.exe",
    }
)

CHILD_SESSION_FORCE_KILL_EXES: frozenset[str] = frozenset(
    {
        "unikeynt.exe",
        "unikey.exe",
        "evkey64.exe",
        "evkey32.exe",
        "evkey.exe",
        "openkey64.exe",
        "openkey32.exe",
        "openkey.exe",
        "gotv.exe",
        "vietkey.exe",
        "msedgewebview2.exe",
        "widgetservice.exe",
        "widgets.exe",
    }
)


def _is_child_session_process_allowed(
    exe_name_lower: str,
    image_path: str,
    pid: int,
    protected_pids: set[int],
    windir_lower: str,
    cpmacro_roots_lower: tuple[str, ...],
) -> bool:
    """Return True if a process inside the Child Session is essential and must be kept alive."""
    if pid in protected_pids:
        return True
    if exe_name_lower.startswith("mmacro"):
        return True
    if exe_name_lower in CHILD_SESSION_FORCE_KILL_EXES:
        return False
    if exe_name_lower in CHILD_SESSION_ALLOWED_EXES:
        return True
    if image_path:
        norm_path = image_path.replace("/", "\\").lower()
        w_dir = windir_lower.rstrip("\\")
        if w_dir:
            if norm_path == f"{w_dir}\\explorer.exe" or norm_path.startswith(
                (
                    f"{w_dir}\\system32\\",
                    f"{w_dir}\\syswow64\\",
                    f"{w_dir}\\systemapps\\",
                    f"{w_dir}\\immersivecontrolpanel\\",
                    f"{w_dir}\\winsxs\\",
                )
            ):
                return True
        for root in cpmacro_roots_lower:
            norm_root = root.rstrip("\\").lower()
            if norm_root and (norm_path == norm_root or norm_path.startswith(f"{norm_root}\\")):
                return True
    return False


def cleanup_child_session_startup_apps(session_id: int | None = None) -> int:
    """Terminate unwanted user startup apps (Discord, Steam, Zalo, IMEs, etc.) inside Child Session."""
    if not IS_WINDOWS or _kernel32 is None:
        return 0

    console_sid = int(_kernel32.WTSGetActiveConsoleSessionId())
    if console_sid == 0xFFFFFFFF:
        return 0

    if session_id is None:
        if not is_running_in_child_session():
            return 0
        cur_sid = wintypes.DWORD(0)
        if not _kernel32.ProcessIdToSessionId(
            _kernel32.GetCurrentProcessId(), ctypes.byref(cur_sid)
        ):
            return 0
        target_sid = int(cur_sid.value)
    else:
        target_sid = int(session_id)

    if target_sid <= 0 or target_sid == console_sid:
        return 0

    snap = _kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if not snap or snap == INVALID_HANDLE_VALUE:
        return 0

    procs: list[tuple[int, int, str]] = []
    ppid_map: dict[int, int] = {}
    try:
        pe = PROCESSENTRY32W()
        pe.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        if not _kernel32.Process32FirstW(snap, ctypes.byref(pe)):
            return 0
        while True:
            pid = int(pe.th32ProcessID)
            ppid = int(pe.th32ParentProcessID)
            name = (pe.szExeFile or "").lower()
            if pid > 0:
                procs.append((pid, ppid, name))
                ppid_map[pid] = ppid
            if not _kernel32.Process32NextW(snap, ctypes.byref(pe)):
                break
    finally:
        _kernel32.CloseHandle(snap)

    cur_pid = int(_kernel32.GetCurrentProcessId())
    protected_pids: set[int] = {cur_pid}
    walk_pid = cur_pid
    visited: set[int] = set()
    while walk_pid > 0 and walk_pid not in visited:
        visited.add(walk_pid)
        protected_pids.add(walk_pid)
        walk_pid = ppid_map.get(walk_pid, 0)
    for pid, ppid, _name in procs:
        if ppid == cur_pid:
            protected_pids.add(pid)

    windir_lower = os.environ.get("WINDIR", r"C:\Windows").rstrip("\\").lower()
    roots: list[str] = []
    for candidate in (Path(sys.executable).resolve().parent, Path(__file__).resolve().parent.parent):
        c_str = str(candidate).rstrip("\\").lower()
        if c_str and c_str not in roots:
            roots.append(c_str)
    cpmacro_roots_lower = tuple(roots)

    killed = 0
    for pid, _ppid, name in procs:
        sid = wintypes.DWORD(0)
        if not _kernel32.ProcessIdToSessionId(pid, ctypes.byref(sid)):
            continue
        if int(sid.value) != target_sid:
            continue
        if pid in protected_pids:
            continue
        if name not in CHILD_SESSION_FORCE_KILL_EXES and name in CHILD_SESSION_ALLOWED_EXES:
            continue

        image_path = ""
        q_handle = _kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not q_handle:
            if name not in CHILD_SESSION_FORCE_KILL_EXES:
                continue
        else:
            try:
                buf_len = wintypes.DWORD(1024)
                buf = ctypes.create_unicode_buffer(1024)
                if _kernel32.QueryFullProcessImageNameW(q_handle, 0, buf, ctypes.byref(buf_len)):
                    image_path = buf.value
            finally:
                _kernel32.CloseHandle(q_handle)

        if _is_child_session_process_allowed(
            name, image_path, pid, protected_pids, windir_lower, cpmacro_roots_lower
        ):
            continue

        term_handle = _kernel32.OpenProcess(PROCESS_TERMINATE, False, pid)
        if term_handle:
            try:
                if _kernel32.TerminateProcess(term_handle, 0):
                    killed += 1
            finally:
                _kernel32.CloseHandle(term_handle)

    return killed


class ResourceOptimizer:
    """External Win32 CPU priority, affinity, Job Object CPU cap, and RAM trimmer."""

    def __init__(self, clock_fn=time.monotonic) -> None:
        self._clock_fn = clock_fn
        self._lock = threading.RLock()
        self._job_handle: Any = None
        self._job_pid: int | None = None
        self._last_applied_spec: dict[int, tuple[bool, str, int, int]] = {}
        self._affinity_restricted_pids: set[int] = set()
        self._cpu_samples: dict[int, tuple[float, float]] = {}
        self._last_trim_mono: float = 0.0
        self._has_trimmed: bool = False
        self._boost_active: bool = False
        self._webview2_cleaned_total: int = 0
        self._last_webview2_cleanup_mono: float = 0.0
        self._startup_apps_killed_total: int = 0
        self._last_startup_cleanup_mono: float = -1e9

    def get_hwnd_pid(self, hwnd: int) -> int | None:
        """Resolve the owning process ID for a Win32 window handle."""
        if not IS_WINDOWS or _user32 is None or not hwnd:
            return None
        pid = wintypes.DWORD(0)
        _user32.GetWindowThreadProcessId(wintypes.HWND(int(hwnd)), ctypes.byref(pid))
        return int(pid.value) if pid.value > 0 else None

    def apply_self_low_priority(self) -> bool:
        """Lower the current CPMacro process priority to BELOW_NORMAL_PRIORITY_CLASS."""
        if not IS_WINDOWS or _kernel32 is None:
            return False
        proc = _kernel32.GetCurrentProcess()
        return bool(_kernel32.SetPriorityClass(proc, BELOW_NORMAL_PRIORITY_CLASS))

    def _close_job_handle_unlocked(self) -> None:
        if self._job_handle is not None and IS_WINDOWS and _kernel32 is not None:
            try:
                _kernel32.CloseHandle(self._job_handle)
            except Exception:
                pass
        self._job_handle = None
        self._job_pid = None

    def apply_roblox_limits(
        self,
        pid: int,
        cfg: dict[str, Any],
        force: bool = False,
    ) -> dict[str, Any]:
        """Apply (or clear when disabled) priority, affinity, and Job CPU cap to Roblox."""
        if not pid or int(pid) <= 0:
            return {"applied": False, "reason": "invalid_pid"}
        pid = int(pid)

        ro_cfg = cfg.get("resource_opt") if isinstance(cfg, dict) else None
        if not isinstance(ro_cfg, dict):
            ro_cfg = {}

        enabled = bool(ro_cfg.get("enabled", False))
        if enabled:
            prio_raw = str(
                ro_cfg.get("roblox_priority", ro_cfg.get("priority", "below_normal"))
            ).lower().strip()
            priority_key = prio_raw if prio_raw in PRIORITY_CLASS_MAP else "below_normal"
            cpu_cap = int(
                ro_cfg.get("roblox_cpu_cap_percent", ro_cfg.get("cpu_cap_percent", 100))
            )
            max_cores = int(
                ro_cfg.get("roblox_max_cpu_cores", ro_cfg.get("max_cpu_cores", 0))
            )
            spec = (True, priority_key, cpu_cap, max_cores)
        else:
            priority_key = "normal"
            cpu_cap = 100
            max_cores = 0
            spec = (False, "normal", 100, 0)

        with self._lock:
            if not force and self._last_applied_spec.get(pid) == spec:
                return {"applied": False, "skipped": True, "pid": pid}

            if not IS_WINDOWS or _kernel32 is None:
                return {"applied": False, "reason": "unsupported", "pid": pid}

            handle = _open_process_with_fallback(
                pid,
                (
                    PROCESS_SET_INFORMATION
                    | PROCESS_SET_QUOTA
                    | PROCESS_TERMINATE
                    | PROCESS_QUERY_LIMITED_INFORMATION,
                    PROCESS_SET_INFORMATION
                    | PROCESS_SET_QUOTA
                    | PROCESS_QUERY_LIMITED_INFORMATION,
                    PROCESS_SET_INFORMATION | PROCESS_QUERY_LIMITED_INFORMATION,
                ),
            )
            if not handle:
                return {
                    "applied": False,
                    "reason": "open_process_failed",
                    "pid": pid,
                    "error": ctypes.get_last_error(),
                }

            prio_ok = False
            aff_ok = True
            job_ok = True
            try:
                prio_val = PRIORITY_CLASS_MAP[priority_key]
                prio_ok = bool(_kernel32.SetPriorityClass(handle, prio_val))

                if enabled and max_cores > 0:
                    mask = compute_last_n_cores_mask(max_cores)
                    aff_ok = bool(_kernel32.SetProcessAffinityMask(handle, mask))
                    if aff_ok:
                        self._affinity_restricted_pids.add(pid)
                elif pid in self._affinity_restricted_pids:
                    full_mask = compute_last_n_cores_mask(0)
                    aff_ok = bool(_kernel32.SetProcessAffinityMask(handle, full_mask))
                    if aff_ok:
                        self._affinity_restricted_pids.discard(pid)

                if enabled and cpu_cap < 100:
                    clamped_cap = max(5, min(100, cpu_cap))
                    if self._job_handle is not None and self._job_pid != pid:
                        self._close_job_handle_unlocked()
                    if self._job_handle is None:
                        job = _kernel32.CreateJobObjectW(None, None)
                        if job:
                            if _kernel32.AssignProcessToJobObject(job, handle):
                                self._job_handle = job
                                self._job_pid = pid
                            else:
                                _kernel32.CloseHandle(job)
                                job_ok = False
                        else:
                            job_ok = False

                    if self._job_handle is not None and self._job_pid == pid:
                        info = JOBOBJECT_CPU_RATE_CONTROL_INFORMATION()
                        info.ControlFlags = (
                            JOB_OBJECT_CPU_RATE_CONTROL_ENABLE
                            | JOB_OBJECT_CPU_RATE_CONTROL_HARD_CAP
                        )
                        info.CpuRate = clamped_cap * 100
                        job_ok = bool(
                            _kernel32.SetInformationJobObject(
                                self._job_handle,
                                JobObjectCpuRateControlInformation,
                                ctypes.byref(info),
                                ctypes.sizeof(info),
                            )
                        )
                elif self._job_handle is not None and (not enabled or self._job_pid == pid):
                    info = JOBOBJECT_CPU_RATE_CONTROL_INFORMATION()
                    info.ControlFlags = 0
                    info.CpuRate = 0
                    job_ok = bool(
                        _kernel32.SetInformationJobObject(
                            self._job_handle,
                            JobObjectCpuRateControlInformation,
                            ctypes.byref(info),
                            ctypes.sizeof(info),
                        )
                    )
            finally:
                _kernel32.CloseHandle(handle)

            self._last_applied_spec[pid] = spec
            return {
                "applied": True,
                "pid": pid,
                "enabled": enabled,
                "priority": priority_key,
                "priority_ok": prio_ok,
                "affinity_ok": aff_ok,
                "job_ok": job_ok,
            }

    def restore_roblox_defaults(self, pid: int) -> dict[str, Any]:
        """Restore Roblox process to normal priority, all CPU cores, and no Job CPU cap."""
        return self.apply_roblox_limits(pid, {"resource_opt": {"enabled": False}}, force=True)

    def set_boost_mode(
        self,
        pid: int,
        active: bool,
        cfg: dict[str, Any],
    ) -> dict[str, Any]:
        """Temporarily unthrottle Roblox during join/walk boost, or restore configured limits."""
        with self._lock:
            prev_boost = self._boost_active
            if active:
                self._boost_active = True
                res = self.apply_roblox_limits(
                    pid,
                    {"resource_opt": {"enabled": False}},
                    force=(not prev_boost) or (int(pid) not in self._last_applied_spec),
                )
            else:
                self._boost_active = False
                res = self.apply_roblox_limits(
                    pid,
                    cfg,
                    force=prev_boost,
                )
            out = dict(res)
            out["boost_mode"] = self._boost_active
            return out

    def _trim_handle(self, handle: Any) -> bool:
        if not IS_WINDOWS or _kernel32 is None or not handle:
            return False
        if _EmptyWorkingSet is not None:
            try:
                if _EmptyWorkingSet(handle):
                    return True
            except Exception:
                pass
        try:
            neg_one = ctypes.c_size_t(-1).value
            return bool(_kernel32.SetProcessWorkingSetSizeEx(handle, neg_one, neg_one, 0))
        except Exception:
            return False

    def trim_process_ram(
        self,
        pid: int | None = None,
        include_self: bool = True,
    ) -> dict[str, Any]:
        """Trim working set memory of target PID and/or self, then run gc.collect()."""
        roblox_trimmed = False
        self_trimmed = False

        with self._lock:
            if IS_WINDOWS and _kernel32 is not None:
                if pid is not None and int(pid) > 0:
                    handle = _open_process_with_fallback(
                        int(pid),
                        (
                            PROCESS_SET_QUOTA | PROCESS_QUERY_LIMITED_INFORMATION,
                            PROCESS_SET_QUOTA,
                        ),
                    )
                    if handle:
                        try:
                            roblox_trimmed = self._trim_handle(handle)
                        finally:
                            _kernel32.CloseHandle(handle)

                if include_self:
                    self_trimmed = self._trim_handle(_kernel32.GetCurrentProcess())

            gc_collected = gc.collect()
            self._last_trim_mono = float(self._clock_fn())
            self._has_trimmed = True

        return {
            "roblox_trimmed": roblox_trimmed,
            "self_trimmed": self_trimmed,
            "gc_collected": gc_collected,
        }

    def maybe_periodic_trim(
        self,
        pid: int | None,
        cfg: dict[str, Any],
        now_mono: float | None = None,
    ) -> bool:
        """Trigger a RAM trim if enabled and ``ram_trim_interval_sec`` has elapsed."""
        ro_cfg = cfg.get("resource_opt") if isinstance(cfg, dict) else None
        if not isinstance(ro_cfg, dict) or not ro_cfg.get("enabled", False):
            return False

        interval = float(ro_cfg.get("ram_trim_interval_sec", 0) or 0)
        if interval <= 0.0:
            return False

        with self._lock:
            now = float(self._clock_fn() if now_mono is None else now_mono)
            if (now - self._last_trim_mono) < interval:
                return False
            self.trim_process_ram(pid=pid, include_self=True)
            if now_mono is not None:
                self._last_trim_mono = now
            return True

    def maybe_cleanup_webview2(
        self,
        session_id: int | None,
        cfg: dict[str, Any],
        now_mono: float | None = None,
        interval_sec: float = 120.0,
        force: bool = False,
    ) -> int:
        """Periodically clean orphaned msedgewebview2.exe processes inside ``session_id``."""
        ro_cfg = cfg.get("resource_opt") if isinstance(cfg, dict) else None
        if not isinstance(ro_cfg, dict):
            ro_cfg = {}
        if not ro_cfg.get("cleanup_webview2", True):
            return 0

        with self._lock:
            now = float(self._clock_fn() if now_mono is None else now_mono)
            if not force and (now - self._last_webview2_cleanup_mono) < float(interval_sec):
                return 0
            cleaned = int(cleanup_session_webview2(session_id))
            self._webview2_cleaned_total += cleaned
            self._last_webview2_cleanup_mono = now
            return cleaned

    def maybe_cleanup_startup_apps(
        self,
        session_id: int | None,
        cfg: dict[str, Any],
        now_mono: float | None = None,
        interval_sec: float = 30.0,
        force: bool = False,
    ) -> int:
        """Periodically terminate unwanted user startup apps inside ``session_id``."""
        ro_cfg = cfg.get("resource_opt") if isinstance(cfg, dict) else None
        if not isinstance(ro_cfg, dict):
            ro_cfg = {}
        if not ro_cfg.get("kill_child_startup_apps", True):
            return 0

        with self._lock:
            now = float(self._clock_fn() if now_mono is None else now_mono)
            if not force and (now - self._last_startup_cleanup_mono) < float(interval_sec):
                return 0
            killed = int(cleanup_child_session_startup_apps(session_id))
            self._startup_apps_killed_total += killed
            self._last_startup_cleanup_mono = now
            return killed

    def get_process_telemetry(self, pid: int) -> dict[str, Any]:
        """Read CPU% (delta across calls) and working-set/private MB for ``pid``."""
        if not pid or int(pid) <= 0 or not IS_WINDOWS or _kernel32 is None:
            return {"pid": pid, "cpu_pct": None, "ram_mb": None, "private_mb": None}

        pid = int(pid)
        is_self = pid == os.getpid()
        handle = None
        should_close = False

        with self._lock:
            if is_self:
                handle = _kernel32.GetCurrentProcess()
            else:
                handle = _open_process_with_fallback(
                    pid,
                    (PROCESS_QUERY_LIMITED_INFORMATION, PROCESS_QUERY_INFORMATION),
                )
                should_close = True

            if not handle:
                return {"pid": pid, "cpu_pct": None, "ram_mb": None, "private_mb": None}

            cpu_pct: float | None = None
            ram_mb: float | None = None
            private_mb: float | None = None
            try:
                now = float(self._clock_fn())
                creation_ft = FILETIME()
                exit_ft = FILETIME()
                kernel_ft = FILETIME()
                user_ft = FILETIME()
                if _kernel32.GetProcessTimes(
                    handle,
                    ctypes.byref(creation_ft),
                    ctypes.byref(exit_ft),
                    ctypes.byref(kernel_ft),
                    ctypes.byref(user_ft),
                ):
                    proc_cpu = _filetime_to_seconds(kernel_ft) + _filetime_to_seconds(user_ft)
                    prev = self._cpu_samples.get(pid)
                    if prev is not None:
                        prev_wall, prev_cpu = prev
                        dt = now - prev_wall
                        d_cpu = proc_cpu - prev_cpu
                        if dt > 0.0 and d_cpu >= 0.0:
                            cpus = max(1, int(os.cpu_count() or 1))
                            raw_pct = (d_cpu / (dt * cpus)) * 100.0
                            cpu_pct = round(max(0.0, min(100.0, raw_pct)), 2)
                        else:
                            cpu_pct = 0.0
                    else:
                        cpu_pct = 0.0
                    self._cpu_samples[pid] = (now, proc_cpu)

                if _GetProcessMemoryInfo is not None:
                    pmc = PROCESS_MEMORY_COUNTERS_EX()
                    pmc.cb = ctypes.sizeof(PROCESS_MEMORY_COUNTERS_EX)
                    if _GetProcessMemoryInfo(handle, ctypes.byref(pmc), pmc.cb):
                        ram_mb = round(pmc.WorkingSetSize / 1048576.0, 2)
                        private_mb = round(pmc.PrivateUsage / 1048576.0, 2)
            finally:
                if should_close:
                    _kernel32.CloseHandle(handle)

            return {
                "pid": pid,
                "cpu_pct": cpu_pct,
                "ram_mb": ram_mb,
                "private_mb": private_mb,
            }

    def collect_telemetry(
        self,
        roblox_pid: int | None,
        cfg: dict[str, Any],
    ) -> dict[str, Any]:
        """Collect combined Roblox + CPMacro CPU/RAM telemetry and active limit settings."""
        ro_cfg = cfg.get("resource_opt") if isinstance(cfg, dict) else None
        if not isinstance(ro_cfg, dict):
            ro_cfg = {}

        cpmacro_pid = os.getpid()
        with self._lock:
            cpmacro_tel = self.get_process_telemetry(cpmacro_pid)
            if roblox_pid and int(roblox_pid) > 0:
                r_pid: int | None = int(roblox_pid)
                roblox_tel = self.get_process_telemetry(r_pid)
            else:
                r_pid = None
                roblox_tel = {"cpu_pct": None, "ram_mb": None, "private_mb": None}

            if self._has_trimmed or self._last_trim_mono > 0.0:
                last_trim_age_sec: float | None = round(
                    max(0.0, float(self._clock_fn()) - self._last_trim_mono), 2
                )
            else:
                last_trim_age_sec = None

            boost_mode = self._boost_active
            webview2_cleaned = self._webview2_cleaned_total
            startup_apps_killed = self._startup_apps_killed_total

        return {
            "roblox_pid": r_pid,
            "roblox_cpu_pct": roblox_tel["cpu_pct"],
            "roblox_ram_mb": roblox_tel["ram_mb"],
            "roblox_private_mb": roblox_tel["private_mb"],
            "cpmacro_pid": cpmacro_pid,
            "cpmacro_cpu_pct": cpmacro_tel["cpu_pct"],
            "cpmacro_ram_mb": cpmacro_tel["ram_mb"],
            "limits": {
                "enabled": bool(ro_cfg.get("enabled", False)),
                "cpu_cap_percent": int(
                    ro_cfg.get("roblox_cpu_cap_percent", ro_cfg.get("cpu_cap_percent", 100))
                ),
                "priority": str(
                    ro_cfg.get("roblox_priority", ro_cfg.get("priority", "below_normal"))
                ),
                "max_cpu_cores": int(
                    ro_cfg.get("roblox_max_cpu_cores", ro_cfg.get("max_cpu_cores", 0))
                ),
                "ram_trim_interval_sec": float(
                    ro_cfg.get("ram_trim_interval_sec", 0.0) or 0.0
                ),
            },
            "last_trim_age_sec": last_trim_age_sec,
            "boost_mode": boost_mode,
            "webview2_cleaned": webview2_cleaned,
            "startup_apps_killed": startup_apps_killed,
        }

    def close(self) -> None:
        """Restore tracked processes to defaults and close any open Job Object handle."""
        with self._lock:
            pids = set(self._last_applied_spec.keys()) | set(self._affinity_restricted_pids)
            if self._job_pid is not None:
                pids.add(self._job_pid)
        for pid in pids:
            try:
                self.apply_roblox_limits(pid, {"resource_opt": {"enabled": False}}, force=True)
            except Exception:
                pass
        with self._lock:
            self._close_job_handle_unlocked()


def _resolve_local_appdata(local_appdata: Path | None = None) -> Path | None:
    if local_appdata is not None:
        return Path(local_appdata)
    env_val = os.environ.get("LOCALAPPDATA", "").strip()
    if not env_val:
        return None
    return Path(env_val)


def find_roblox_client_settings_dirs(local_appdata: Path | None = None) -> list[Path]:
    """Locate ClientSettings directories for latest Roblox version and Bloxstrap."""
    base = _resolve_local_appdata(local_appdata)
    if base is None:
        return []

    dirs: list[Path] = []
    versions_dir = base / "Roblox" / "Versions"
    if versions_dir.is_dir():
        candidates: list[tuple[float, str, Path]] = []
        for entry in versions_dir.iterdir():
            if not entry.is_dir() or not entry.name.startswith("version-"):
                continue
            if (entry / "RobloxPlayerBeta.exe").is_file():
                try:
                    mtime = entry.stat().st_mtime
                except OSError:
                    mtime = 0.0
                candidates.append((mtime, entry.name, entry))
        if candidates:
            candidates.sort(key=lambda item: (item[0], item[1]), reverse=True)
            dirs.append(candidates[0][2] / "ClientSettings")

    bloxstrap_mods = base / "Bloxstrap" / "Modifications"
    if bloxstrap_mods.is_dir():
        dirs.append(bloxstrap_mods / "ClientSettings")

    return dirs


def _atomic_write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=".ClientAppSettings_",
            suffix=".tmp",
            delete=False,
        ) as tmp:
            tmp_path = Path(tmp.name)
            json.dump(data, tmp, indent=2)
            tmp.write("\n")
            tmp.flush()
            os.fsync(tmp.fileno())
        os.replace(tmp_path, path)
    except Exception:
        if tmp_path is not None and tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        raise


def _load_json_dict(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    raw = path.read_text(encoding="utf-8").strip()
    if not raw:
        return {}
    parsed = json.loads(raw)
    if not isinstance(parsed, dict):
        raise ValueError(f"Expected JSON object in {path}")
    return parsed


def apply_roblox_fps_cap(
    fps: int,
    local_appdata: Path | None = None,
) -> dict[str, Any]:
    """Write/merge ``DFIntTaskSchedulerTargetFps`` into Roblox ClientAppSettings.json."""
    if isinstance(fps, bool) or not isinstance(fps, int):
        raise ValueError(f"FPS cap must be an integer, got {fps!r}")
    if not (10 <= fps <= 240):
        raise ValueError(f"FPS cap must be in [10, 240], got {fps}")

    dirs = find_roblox_client_settings_dirs(local_appdata=local_appdata)
    updated_files: list[str] = []
    for cs_dir in dirs:
        json_path = cs_dir / "ClientAppSettings.json"
        data = _load_json_dict(json_path)
        data["DFIntTaskSchedulerTargetFps"] = int(fps)
        _atomic_write_json(json_path, data)
        updated_files.append(str(json_path))

    return {
        "fps": int(fps),
        "updated_files": updated_files,
        "found_dirs": len(dirs),
    }


def clear_roblox_fps_cap(local_appdata: Path | None = None) -> dict[str, Any]:
    """Remove ``DFIntTaskSchedulerTargetFps`` from Roblox ClientAppSettings.json."""
    dirs = find_roblox_client_settings_dirs(local_appdata=local_appdata)
    modified_files: list[str] = []
    deleted_files: list[str] = []

    for cs_dir in dirs:
        json_path = cs_dir / "ClientAppSettings.json"
        if not json_path.is_file():
            continue
        data = _load_json_dict(json_path)
        if "DFIntTaskSchedulerTargetFps" not in data:
            continue
        del data["DFIntTaskSchedulerTargetFps"]
        if not data:
            json_path.unlink()
            deleted_files.append(str(json_path))
        else:
            _atomic_write_json(json_path, data)
            modified_files.append(str(json_path))

    return {
        "cleared": True,
        "modified_files": modified_files,
        "deleted_files": deleted_files,
        "found_dirs": len(dirs),
    }
