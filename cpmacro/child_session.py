"""Windows 11 Pro Child Session detection, enablement, Task Scheduler arming, and seamless host launcher."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
from typing import Any
from urllib.parse import parse_qs, urlparse
from xml.sax.saxutils import escape as xml_escape

from cpmacro.config_manager import get_bundle_root, get_mutable_root, get_project_root
from cpmacro.dpapi_auth import has_saved_credentials, load_saved_credentials

IS_WINDOWS = sys.platform == "win32"

DEFAULT_SOLS_RNG_PLACE_ID = "15532962292"

TH32CS_SNAPPROCESS = 0x00000002
PROCESS_TERMINATE = 0x0001
CREATE_NO_WINDOW = 0x08000000
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

CSC_CANDIDATES = (
    Path(r"C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe"),
    Path(r"C:\Windows\Microsoft.NET\Framework\v4.0.30319\csc.exe"),
)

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

    _kernel32.WTSGetActiveConsoleSessionId.argtypes = []
    _kernel32.WTSGetActiveConsoleSessionId.restype = wintypes.DWORD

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

    try:
        _wtsapi32 = ctypes.WinDLL("wtsapi32", use_last_error=True)
        _wtsapi32.WTSIsChildSessionsEnabled.argtypes = [ctypes.POINTER(wintypes.BOOL)]
        _wtsapi32.WTSIsChildSessionsEnabled.restype = wintypes.BOOL
        _wtsapi32.WTSEnableChildSessions.argtypes = [wintypes.BOOL]
        _wtsapi32.WTSEnableChildSessions.restype = wintypes.BOOL
        _wtsapi32.WTSLogoffSession.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.BOOL]
        _wtsapi32.WTSLogoffSession.restype = wintypes.BOOL
    except OSError:
        _wtsapi32 = None

    try:
        _secur32 = ctypes.WinDLL("secur32", use_last_error=True)
        _secur32.GetUserNameExW.argtypes = [
            ctypes.c_int,
            wintypes.LPWSTR,
            ctypes.POINTER(wintypes.ULONG),
        ]
        _secur32.GetUserNameExW.restype = wintypes.BOOL
    except OSError:
        _secur32 = None
else:
    _kernel32 = None
    _wtsapi32 = None
    _secur32 = None


def get_child_session_host_exe_path() -> Path:
    """Return expected path to bin/CpMacroChildSessionHost.exe (extracting to mutable root when frozen)."""
    mutable_exe = get_mutable_root() / "bin" / "CpMacroChildSessionHost.exe"
    bundle_exe = get_bundle_root() / "bin" / "CpMacroChildSessionHost.exe"
    if getattr(sys, "frozen", False) and bundle_exe.is_file():
        mutable_exe.parent.mkdir(parents=True, exist_ok=True)
        if (
            not mutable_exe.is_file()
            or mutable_exe.stat().st_size != bundle_exe.stat().st_size
            or int(bundle_exe.stat().st_mtime) > int(mutable_exe.stat().st_mtime)
        ):
            try:
                shutil.copy2(bundle_exe, mutable_exe)
            except OSError:
                pass
        if mutable_exe.is_file():
            return mutable_exe
    if mutable_exe.is_file():
        return mutable_exe
    if bundle_exe.is_file():
        return bundle_exe
    return mutable_exe


def is_running_in_child_session() -> bool:
    """Return True if current process runs in a non-console session (e.g. Windows Child Session / RDP)."""
    if not IS_WINDOWS or _kernel32 is None:
        return False
    try:
        pid = _kernel32.GetCurrentProcessId()
        cur_sid = wintypes.DWORD(0)
        if not _kernel32.ProcessIdToSessionId(pid, ctypes.byref(cur_sid)):
            return False
        console_sid = _kernel32.WTSGetActiveConsoleSessionId()
        if console_sid == 0xFFFFFFFF:
            return False
        return int(cur_sid.value) != int(console_sid)
    except Exception:
        return False


def get_child_session_status() -> dict[str, Any]:
    """Read-only status check of Child Session support, host EXE, DPAPI auth, and worker IPC."""
    in_child = is_running_in_child_session()
    child_enabled = False
    if IS_WINDOWS and _wtsapi32 is not None:
        try:
            enabled = wintypes.BOOL(False)
            if _wtsapi32.WTSIsChildSessionsEnabled(ctypes.byref(enabled)):
                child_enabled = bool(enabled.value)
        except Exception:
            child_enabled = False

    exe_path = get_child_session_host_exe_path()
    has_auth, saved_user = has_saved_credentials()

    from cpmacro.bg_worker import read_worker_status

    worker_active, worker_status = read_worker_status()
    roblox_ready = bool(worker_active and worker_status and worker_status.get("roblox_ready"))

    return {
        "is_in_child_session": bool(in_child),
        "child_sessions_enabled": bool(child_enabled),
        "host_exe_ready": bool(exe_path.is_file()),
        "host_exe_path": str(exe_path),
        "has_saved_auth": bool(has_auth),
        "saved_user": saved_user,
        "bg_worker_active": bool(worker_active),
        "roblox_ready": bool(roblox_ready),
    }


def ensure_child_session_enabled() -> tuple[bool, str]:
    """Ensure Windows Child Sessions are enabled (calls WTSEnableChildSessions if needed)."""
    if not IS_WINDOWS or _wtsapi32 is None:
        return False, "Windows Child Session chỉ hỗ trợ trên hệ điều hành Windows."

    try:
        enabled = wintypes.BOOL(False)
        if _wtsapi32.WTSIsChildSessionsEnabled(ctypes.byref(enabled)) and enabled.value:
            return True, "Child Sessions đã được bật sẵn."
    except Exception as exc:
        return False, f"Không thể kiểm tra WTSIsChildSessionsEnabled: {exc}"

    try:
        ok = bool(_wtsapi32.WTSEnableChildSessions(wintypes.BOOL(True)))
        if ok:
            return True, "Đã bật Windows Child Sessions thành công."
        err = ctypes.get_last_error()
        return (
            False,
            f"Không thể bật Child Sessions (Win32 error {err}). "
            "Hãy chạy CPMacro bằng quyền Administrator một lần để bật tính năng này.",
        )
    except Exception as exc:
        return False, f"Lỗi khi gọi WTSEnableChildSessions: {exc}"


def _find_csc() -> Path | None:
    for candidate in CSC_CANDIDATES:
        if candidate.is_file():
            return candidate
    return None


def compile_child_session_host() -> tuple[bool, str]:
    """Compile tools/CpMacroChildSessionHost.cs to bin/CpMacroChildSessionHost.exe."""
    if not IS_WINDOWS:
        return False, "Chỉ hỗ trợ biên dịch CpMacroChildSessionHost trên Windows."

    cs_path = get_project_root() / "tools" / "CpMacroChildSessionHost.cs"
    if not cs_path.is_file():
        return False, f"Không tìm thấy mã nguồn host: {cs_path}"

    csc = _find_csc()
    if csc is None:
        return False, "Không tìm thấy csc.exe (.NET Framework 4.x)."

    out_exe = get_mutable_root() / "bin" / "CpMacroChildSessionHost.exe"
    out_exe.parent.mkdir(parents=True, exist_ok=True)

    cmd = [
        str(csc),
        "/nologo",
        "/target:winexe",
        "/r:System.Windows.Forms.dll",
        "/r:System.Drawing.dll",
        f"/out:{out_exe}",
        str(cs_path),
    ]
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
            creationflags=CREATE_NO_WINDOW,
        )
    except Exception as exc:
        return False, f"Lỗi khi chạy csc.exe: {exc}"

    if proc.returncode != 0 or not out_exe.is_file():
        details = (proc.stderr or proc.stdout or "").strip()
        return False, f"Biên dịch CpMacroChildSessionHost thất bại (code {proc.returncode}): {details}"

    return True, str(out_exe)


def build_roblox_deeplink(raw_link: str) -> str:
    """Convert a Roblox URL / private server link / share link into a direct roblox:// URI."""
    link = (raw_link or "").strip().strip("\"'<>")
    if not link:
        return f"roblox://placeId={DEFAULT_SOLS_RNG_PLACE_ID}"

    lower = link.lower()
    if lower.startswith("roblox://") or lower.startswith("roblox-player:"):
        return link

    if link.isdigit():
        return f"roblox://placeId={link}"

    # Extract embedded http(s) or roblox.com URL if pasted with surrounding junk text
    m_url = re.search(r"https?://[^\s<>\"']+", link, re.IGNORECASE)
    if m_url:
        link = m_url.group(0).rstrip(".,;:!?)]}'\"")
    else:
        m_domain = re.search(r"(?:www\.)?roblox\.com/[^\s<>\"']+", link, re.IGNORECASE)
        if m_domain:
            link = "https://" + m_domain.group(0).rstrip(".,;:!?)]}'\"")

    parsed = urlparse(link)
    qs = parse_qs(parsed.query)
    qs_lower = {k.lower(): v for k, v in qs.items()}

    # Share URL: https://www.roblox.com/share?code=<code>&type=Server (or /share-links, /share_links)
    clean_path = parsed.path.rstrip("/").lower()
    if clean_path in ("/share", "/share-links", "/share_links") and "code" in qs_lower:
        raw_code = (qs_lower["code"][0] or "").strip()
        code = re.sub(r"[^A-Za-z0-9]+$", "", raw_code)
        raw_type = (qs_lower.get("type", ["Server"])[0] or "Server").strip()
        raw_type = re.sub(r"[^A-Za-z0-9_-]+$", "", raw_type) or "Server"
        share_type = "Server" if raw_type.lower() == "server" else raw_type
        if code:
            return f"roblox://navigation/share_links?code={code}&type={share_type}"

    # Extract placeId from /games/<id>/..., /game-places/<id>/..., or query ?placeId=...
    place_id = DEFAULT_SOLS_RNG_PLACE_ID
    m = re.search(r"/(?:games|game-places)/(\d+)", parsed.path, re.IGNORECASE)
    if m:
        place_id = m.group(1)
    elif "placeid" in qs_lower and qs_lower["placeid"][0].strip().isdigit():
        place_id = qs_lower["placeid"][0].strip()

    # Private server linkCode or privateServerLinkCode
    for key in ("privateserverlinkcode", "linkcode"):
        vals = qs_lower.get(key)
        if vals and vals[0].strip():
            raw_code = vals[0].strip()
            if key == "privateserverlinkcode":
                m_dig = re.match(r"^(\d+)", raw_code)
                cleaned_code = (
                    m_dig.group(1) if m_dig else re.sub(r"[^A-Za-z0-9]+$", "", raw_code)
                )
            else:
                m_alnum = re.match(r"^([A-Za-z0-9_-]+)", raw_code)
                cleaned_code = (
                    m_alnum.group(1) if m_alnum else re.sub(r"[^A-Za-z0-9]+$", "", raw_code)
                )
            if cleaned_code:
                return f"roblox://placeId={place_id}&linkCode={cleaned_code}"

    if m or "placeid" in qs_lower:
        return f"roblox://placeId={place_id}"

    return f"roblox://placeId={DEFAULT_SOLS_RNG_PLACE_ID}"


def _get_current_domain_user() -> str:
    """Return current Windows identity in DOMAIN\\USER format."""
    if not IS_WINDOWS:
        return os.environ.get("USERNAME", "")

    if _secur32 is not None:
        try:
            size = wintypes.ULONG(256)
            buf = ctypes.create_unicode_buffer(size.value)
            if _secur32.GetUserNameExW(2, buf, ctypes.byref(size)) and buf.value:
                return buf.value.strip()
        except Exception:
            pass

    try:
        proc = subprocess.run(
            ["whoami"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
            creationflags=CREATE_NO_WINDOW,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            return proc.stdout.strip()
    except Exception:
        pass

    user = os.environ.get("USERNAME", "").strip()
    domain = os.environ.get("USERDOMAIN", "").strip()
    if domain and user:
        return f"{domain}\\{user}"
    return user


def _build_worker_task_xml(
    domain_user: str,
    command: str,
    arguments: str,
    working_dir: str,
    include_session_trigger: bool,
) -> str:
    user_esc = xml_escape(domain_user)
    cmd_esc = xml_escape(command)
    args_esc = xml_escape(arguments)
    wd_esc = xml_escape(working_dir)

    session_trigger_xml = ""
    if include_session_trigger:
        session_trigger_xml = (
            "    <SessionStateChangeTrigger>\n"
            "      <Enabled>true</Enabled>\n"
            f"      <UserId>{user_esc}</UserId>\n"
            "      <StateChange>RemoteConnect</StateChange>\n"
            "    </SessionStateChangeTrigger>\n"
        )

    return (
        '<?xml version="1.0" encoding="UTF-16"?>\n'
        '<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">\n'
        "  <Triggers>\n"
        "    <LogonTrigger>\n"
        "      <Enabled>true</Enabled>\n"
        f"      <UserId>{user_esc}</UserId>\n"
        "    </LogonTrigger>\n"
        f"{session_trigger_xml}"
        "  </Triggers>\n"
        "  <Principals>\n"
        '    <Principal id="Author">\n'
        f"      <UserId>{user_esc}</UserId>\n"
        "      <LogonType>InteractiveToken</LogonType>\n"
        "      <RunLevel>LeastPrivilege</RunLevel>\n"
        "    </Principal>\n"
        "  </Principals>\n"
        "  <Settings>\n"
        "    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>\n"
        "    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>\n"
        "    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>\n"
        "    <AllowHardTerminate>true</AllowHardTerminate>\n"
        "    <StartWhenAvailable>false</StartWhenAvailable>\n"
        "    <RunOnlyIfNetworkAvailable>false</RunOnlyIfNetworkAvailable>\n"
        "    <IdleSettings>\n"
        "      <StopOnIdleEnd>false</StopOnIdleEnd>\n"
        "      <RestartOnIdle>false</RestartOnIdle>\n"
        "    </IdleSettings>\n"
        "    <AllowStartOnDemand>true</AllowStartOnDemand>\n"
        "    <Enabled>true</Enabled>\n"
        "    <Hidden>false</Hidden>\n"
        "    <RunOnlyIfIdle>false</RunOnlyIfIdle>\n"
        "    <WakeToRun>false</WakeToRun>\n"
        "    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>\n"
        "    <Priority>5</Priority>\n"
        "  </Settings>\n"
        '  <Actions Context="Author">\n'
        "    <Exec>\n"
        f"      <Command>{cmd_esc}</Command>\n"
        f"      <Arguments>{args_esc}</Arguments>\n"
        f"      <WorkingDirectory>{wd_esc}</WorkingDirectory>\n"
        "    </Exec>\n"
        "  </Actions>\n"
        "</Task>\n"
    )


def get_background_worker_task_name() -> str | None:
    """Return Scheduled Task name 'CPMacro Background <short_user>' for current Windows user."""
    domain_user = _get_current_domain_user()
    if not domain_user:
        return None
    short_user = re.sub(r'[\\/:*?"<>|]+', "_", domain_user.split("\\")[-1]).strip() or "User"
    return f"CPMacro Background {short_user}"


def disable_background_worker_task() -> tuple[bool, str]:
    """Disable Scheduled Task 'CPMacro Background <USER>' so other RDP/Child sessions do not auto-spawn worker."""
    if not IS_WINDOWS:
        return False, "Task Scheduler chỉ hỗ trợ trên Windows."

    task_name = get_background_worker_task_name()
    if not task_name:
        return False, "Không xác định được tài khoản Windows (DOMAIN\\USER)."

    try:
        proc = subprocess.run(
            ["schtasks", "/change", "/tn", task_name, "/disable"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
            creationflags=CREATE_NO_WINDOW,
        )
        if proc.returncode == 0:
            return True, task_name
        out = (proc.stderr or proc.stdout or "").strip()
        low = out.lower()
        if any(
            marker in low
            for marker in (
                "cannot find",
                "does not exist",
                "không tìm thấy",
                "system cannot find",
            )
        ):
            return True, task_name
        return False, out or f"exit {proc.returncode}"
    except Exception as exc:
        return False, str(exc)


def logoff_child_session(session_id: int | None) -> bool:
    """Log off the given non-console Windows session via WTSLogoffSession."""
    if not IS_WINDOWS or _wtsapi32 is None or _kernel32 is None:
        return False
    if not isinstance(session_id, int) or isinstance(session_id, bool) or session_id <= 0:
        return False
    console_sid = int(_kernel32.WTSGetActiveConsoleSessionId())
    if console_sid == 0xFFFFFFFF or session_id == console_sid:
        return False
    try:
        return bool(_wtsapi32.WTSLogoffSession(0, int(session_id), False))
    except Exception:
        return False


def arm_background_worker_task() -> tuple[bool, str]:
    """Register Scheduled Task 'CPMacro Background <USER>' to start --bg-worker on session connect."""
    if not IS_WINDOWS:
        return False, "Task Scheduler chỉ hỗ trợ trên Windows."

    domain_user = _get_current_domain_user()
    if not domain_user:
        return False, "Không xác định được tài khoản Windows (DOMAIN\\USER)."

    task_name = get_background_worker_task_name()
    if not task_name:
        return False, "Không xác định được tên Task Scheduler."

    if getattr(sys, "frozen", False):
        mutable_root = get_mutable_root()
        mutable_root.mkdir(parents=True, exist_ok=True)
        command = sys.executable
        arguments = "--bg-worker"
        working_dir = str(mutable_root)
    else:
        py_exe = Path(sys.executable)
        pythonw = py_exe.with_name("pythonw.exe")
        command = str(pythonw if pythonw.is_file() else py_exe)
        main_py = get_project_root() / "main.py"
        arguments = f'"{main_py}" --bg-worker'
        working_dir = str(get_project_root())

    last_err = ""
    for include_session_trigger in (True, False):
        xml_text = _build_worker_task_xml(
            domain_user=domain_user,
            command=command,
            arguments=arguments,
            working_dir=working_dir,
            include_session_trigger=include_session_trigger,
        )
        fd, tmp_path = tempfile.mkstemp(prefix="cpmacro_bgtask_", suffix=".xml")
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(xml_text.encode("utf-16"))
            proc = subprocess.run(
                ["schtasks", "/create", "/tn", task_name, "/xml", tmp_path, "/f"],
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
                creationflags=CREATE_NO_WINDOW,
            )
            if proc.returncode == 0:
                return True, task_name
            last_err = (proc.stderr or proc.stdout or f"exit {proc.returncode}").strip()
        except Exception as exc:
            last_err = str(exc)
        finally:
            if os.path.exists(tmp_path):
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass

    return False, f"Không thể đăng ký Task Scheduler '{task_name}': {last_err}"


def _terminate_matching_processes(
    exe_name_lower: str,
    session_filter: str | None = None,
    target_session_id: int | None = None,
) -> int:
    """Terminate processes matching exe_name_lower.

    session_filter:
      - None: terminate in any session
      - 'console': terminate only if ProcessIdToSessionId(pid) == console_sid
      - 'non_console': terminate only if ProcessIdToSessionId(pid) != console_sid
    target_session_id:
      - If provided, terminate only processes in that exact Windows session ID.
    """
    if not IS_WINDOWS or _kernel32 is None:
        return 0

    console_sid = _kernel32.WTSGetActiveConsoleSessionId()
    if session_filter is not None and console_sid == 0xFFFFFFFF:
        return 0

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
            if name == exe_name_lower and pid > 0:
                match = True
                if target_session_id is not None or session_filter is not None:
                    sid = wintypes.DWORD(0)
                    if not _kernel32.ProcessIdToSessionId(pid, ctypes.byref(sid)):
                        match = False
                    elif target_session_id is not None:
                        match = int(sid.value) == int(target_session_id)
                    elif session_filter == "console":
                        match = int(sid.value) == int(console_sid)
                    elif session_filter == "non_console":
                        match = int(sid.value) != int(console_sid)
                if match:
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


def _has_mmacro_in_non_console_session() -> bool:
    """Return True if any MMacro*.exe process is running in a non-console session."""
    if not IS_WINDOWS or _kernel32 is None:
        return False

    console_sid = _kernel32.WTSGetActiveConsoleSessionId()
    if console_sid == 0xFFFFFFFF:
        return False

    snap = _kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if not snap or snap == INVALID_HANDLE_VALUE:
        return False

    try:
        pe = PROCESSENTRY32W()
        pe.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        if not _kernel32.Process32FirstW(snap, ctypes.byref(pe)):
            return False
        while True:
            name = (pe.szExeFile or "").lower()
            pid = int(pe.th32ProcessID)
            if pid > 0 and name.startswith("mmacro") and name.endswith(".exe"):
                sid = wintypes.DWORD(0)
                if _kernel32.ProcessIdToSessionId(pid, ctypes.byref(sid)):
                    if int(sid.value) != int(console_sid):
                        return True
            if not _kernel32.Process32NextW(snap, ctypes.byref(pe)):
                break
    finally:
        _kernel32.CloseHandle(snap)
    return False


def start_seamless_background_mode(
    close_local_roblox: bool = True,
    width: int = 1920,
    height: int = 1080,
) -> tuple[bool, str]:
    """Arm worker task, verify DPAPI creds, and launch seamless Roblox-only Child Session."""
    if not IS_WINDOWS:
        return False, "Windows Child Session chỉ hỗ trợ trên Windows."

    enabled_ok, enabled_msg = ensure_child_session_enabled()
    if not enabled_ok:
        return False, enabled_msg

    creds = load_saved_credentials()
    if not creds:
        return False, "NEED_PASSWORD"

    exe_path = get_child_session_host_exe_path()
    if not exe_path.is_file():
        compiled_ok, compile_msg = compile_child_session_host()
        if not compiled_ok:
            return False, compile_msg
        exe_path = Path(compile_msg)

    task_ok, task_msg = arm_background_worker_task()
    if not task_ok:
        return False, task_msg

    if close_local_roblox:
        _terminate_matching_processes("robloxplayerbeta.exe", session_filter="console")
    if not _has_mmacro_in_non_console_session():
        _terminate_matching_processes("robloxplayerbeta.exe", session_filter="non_console")

    from cpmacro.bg_worker import (
        clear_bg_ipc_files,
        clear_session_lease,
        get_worker_status_path,
        write_session_lease,
    )

    clear_bg_ipc_files()
    lease_path = write_session_lease(host_pid=os.getpid())
    status_path = get_worker_status_path()
    status_path.parent.mkdir(parents=True, exist_ok=True)

    w = max(800, int(width))
    h = max(600, int(height))

    creation_flags = getattr(subprocess, "DETACHED_PROCESS", 0x00000008) | getattr(
        subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200
    )
    try:
        proc = subprocess.Popen(
            [
                str(exe_path),
                "--stdin-creds",
                "--status-file",
                str(status_path),
                "--host-pid",
                str(os.getpid()),
                "--lease-file",
                str(lease_path),
                str(w),
                str(h),
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=creation_flags,
        )
        assert proc.stdin is not None
        creds_blob = f"{creds['user']}\n{creds.get('domain', '')}\n{creds['password']}\n".encode("utf-8")
        proc.stdin.write(creds_blob)
        proc.stdin.flush()
        proc.stdin.close()
    except OSError as exc:
        clear_session_lease()
        disable_background_worker_task()
        return False, f"Không thể khởi chạy CpMacroChildSessionHost.exe: {exc}"

    return True, f"Đã khởi chạy Roblox chạy ngầm ({w}x{h}) qua tài khoản {creds['user']}."


def stop_seamless_background_mode() -> tuple[bool, str]:
    """Gracefully shut down background worker, close Child Session host, and stop bg Roblox."""
    if not IS_WINDOWS:
        return False, "Windows Child Session chỉ hỗ trợ trên Windows."

    from cpmacro.bg_worker import (
        clear_bg_ipc_files,
        clear_session_lease,
        read_session_lease,
        read_worker_status,
        send_worker_command,
    )

    worker_active, worker_status = read_worker_status()
    worker_sid = worker_status.get("session_id") if isinstance(worker_status, dict) else None
    had_lease = read_session_lease() is not None

    clear_session_lease()
    disable_background_worker_task()

    if worker_active:
        send_worker_command("shutdown_worker", wait_timeout_sec=2.5)
        time.sleep(0.25)

    _terminate_matching_processes("cpmacrochildsessionhost.exe", session_filter=None)
    _terminate_matching_processes("cpmacro.exe", session_filter="non_console")

    console_sid = int(_kernel32.WTSGetActiveConsoleSessionId()) if _kernel32 is not None else 0xFFFFFFFF
    valid_worker_sid = (
        (worker_active or had_lease)
        and isinstance(worker_sid, int)
        and not isinstance(worker_sid, bool)
        and worker_sid > 0
        and console_sid != 0xFFFFFFFF
        and worker_sid != console_sid
    )
    if valid_worker_sid:
        _terminate_matching_processes("robloxplayerbeta.exe", target_session_id=worker_sid)
        logoff_child_session(worker_sid)
    elif had_lease:
        _terminate_matching_processes("robloxplayerbeta.exe", session_filter="non_console")

    clear_bg_ipc_files()
    return True, "Đã đóng phiên Roblox chạy ngầm."


def launch_child_session_window(width: int = 1920, height: int = 1080) -> tuple[bool, str]:
    """Compatibility wrapper: launch seamless background mode when credentials exist."""
    return start_seamless_background_mode(close_local_roblox=True, width=width, height=height)
