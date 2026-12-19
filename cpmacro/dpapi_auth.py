"""Windows DPAPI credential storage and LogonUserW verification for Seamless Child Session."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
import sys
import tempfile
from typing import Any

from cpmacro.config_manager import get_mutable_root

IS_WINDOWS = sys.platform == "win32"

LOGON32_LOGON_NETWORK = 3
LOGON32_PROVIDER_DEFAULT = 0
CRYPTPROTECT_UI_FORBIDDEN = 0x1

ERROR_LOGON_FAILURE = 1326

if IS_WINDOWS:
    import winreg

    class DATA_BLOB(ctypes.Structure):
        _fields_ = [
            ("cbData", wintypes.DWORD),
            ("pbData", ctypes.POINTER(ctypes.c_ubyte)),
        ]

    _advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    _advapi32.LogonUserW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.HANDLE),
    ]
    _advapi32.LogonUserW.restype = wintypes.BOOL

    _crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    _crypt32.CryptProtectData.argtypes = [
        ctypes.POINTER(DATA_BLOB),
        wintypes.LPCWSTR,
        ctypes.POINTER(DATA_BLOB),
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(DATA_BLOB),
    ]
    _crypt32.CryptProtectData.restype = wintypes.BOOL

    _crypt32.CryptUnprotectData.argtypes = [
        ctypes.POINTER(DATA_BLOB),
        ctypes.POINTER(wintypes.LPWSTR),
        ctypes.POINTER(DATA_BLOB),
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(DATA_BLOB),
    ]
    _crypt32.CryptUnprotectData.restype = wintypes.BOOL

    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    _kernel32.CloseHandle.restype = wintypes.BOOL

    _kernel32.LocalFree.argtypes = [wintypes.HLOCAL]
    _kernel32.LocalFree.restype = wintypes.HLOCAL
else:
    winreg = None  # type: ignore[assignment]
    _advapi32 = None
    _crypt32 = None
    _kernel32 = None


def get_bg_auth_path() -> Path:
    """Return path to DPAPI-encrypted background credential blob."""
    return get_mutable_root() / "config" / "bg_auth.dat"


def _parse_identity(raw: str) -> tuple[str, str | None] | None:
    """Normalize a Windows identity string into ``(user, domain)`` for LogonUserW."""
    text = (raw or "").strip()
    if not text:
        return None

    lower = text.lower()
    if lower.startswith("microsoftaccount\\"):
        user = text.split("\\", 1)[1].strip()
        if not user:
            return None
        return (user, None if "@" in user else ".")

    if "\\" in text:
        dom_part, user_part = text.split("\\", 1)
        dom_part = dom_part.strip()
        user_part = user_part.strip()
        if not user_part:
            return None
        if "@" in user_part:
            return (user_part, None)
        comp = os.environ.get("COMPUTERNAME", "").strip().lower()
        if dom_part in ("", ".") or (comp and dom_part.lower() == comp):
            return (user_part, ".")
        return (user_part, dom_part)

    return (text, None if "@" in text else ".")


def discover_candidate_identities() -> list[tuple[str, str | None]]:
    """Discover deduplicated candidate Windows ``(user, domain)`` tuples without UI prompts."""
    raw_candidates: list[str] = []

    if IS_WINDOWS and winreg is not None:
        logon_ui_path = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Authentication\LogonUI"
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, logon_ui_path) as key:
                for val_name in ("LastLoggedOnUser", "LastLoggedOnSAMUser"):
                    try:
                        val, _ = winreg.QueryValueEx(key, val_name)
                        if isinstance(val, str) and val.strip():
                            raw_candidates.append(val.strip())
                    except OSError:
                        pass
        except OSError:
            pass

    env_user = os.environ.get("USERNAME", "").strip()
    if env_user:
        raw_candidates.append(env_user)

    if IS_WINDOWS and winreg is not None:
        crl_path = r"Software\Microsoft\IdentityCRL\UserExtendedProperties"
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, crl_path) as key:
                idx = 0
                while True:
                    try:
                        subkey = winreg.EnumKey(key, idx)
                        idx += 1
                        if subkey and subkey.strip():
                            raw_candidates.append(subkey.strip())
                    except OSError:
                        break
        except OSError:
            pass

    results: list[tuple[str, str | None]] = []
    seen: set[tuple[str, str]] = set()
    for raw in raw_candidates:
        parsed = _parse_identity(raw)
        if parsed is None:
            continue
        user, domain = parsed
        dedup_key = (user.lower(), (domain or "").lower())
        if dedup_key in seen:
            continue
        seen.add(dedup_key)
        results.append((user, domain))
    return results


def _is_passwordless_windows_hello() -> bool:
    """Return True if DevicePasswordLessBuildVersion == 2 in HKLM."""
    if not IS_WINDOWS or winreg is None:
        return False
    reg_path = r"SOFTWARE\Microsoft\Windows NT\CurrentVersion\PasswordLess\Device"
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, reg_path) as key:
            val, _ = winreg.QueryValueEx(key, "DevicePasswordLessBuildVersion")
            return int(val) == 2
    except OSError:
        return False


def _dpapi_protect(plaintext: bytes) -> bytes:
    """Encrypt bytes for the current Windows user via CryptProtectData."""
    if not IS_WINDOWS or _crypt32 is None or _kernel32 is None:
        raise RuntimeError("DPAPI is only supported on Windows")

    buf = (ctypes.c_ubyte * len(plaintext)).from_buffer_copy(plaintext) if plaintext else (ctypes.c_ubyte * 1)()
    blob_in = DATA_BLOB(len(plaintext), buf)
    blob_out = DATA_BLOB()

    ok = bool(
        _crypt32.CryptProtectData(
            ctypes.byref(blob_in),
            "CPMacro Child Session Credentials",
            None,
            None,
            None,
            CRYPTPROTECT_UI_FORBIDDEN,
            ctypes.byref(blob_out),
        )
    )
    if not ok:
        err = ctypes.get_last_error()
        raise OSError(f"CryptProtectData failed with Win32 error {err}")

    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        if blob_out.pbData:
            _kernel32.LocalFree(ctypes.cast(blob_out.pbData, wintypes.HLOCAL))


def _dpapi_unprotect(ciphertext: bytes) -> bytes:
    """Decrypt bytes previously encrypted by _dpapi_protect."""
    if not IS_WINDOWS or _crypt32 is None or _kernel32 is None:
        raise RuntimeError("DPAPI is only supported on Windows")
    if not ciphertext:
        raise ValueError("Empty DPAPI blob")

    buf = (ctypes.c_ubyte * len(ciphertext)).from_buffer_copy(ciphertext)
    blob_in = DATA_BLOB(len(ciphertext), buf)
    blob_out = DATA_BLOB()

    ok = bool(
        _crypt32.CryptUnprotectData(
            ctypes.byref(blob_in),
            None,
            None,
            None,
            None,
            CRYPTPROTECT_UI_FORBIDDEN,
            ctypes.byref(blob_out),
        )
    )
    if not ok:
        err = ctypes.get_last_error()
        raise OSError(f"CryptUnprotectData failed with Win32 error {err}")

    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        if blob_out.pbData:
            _kernel32.LocalFree(ctypes.cast(blob_out.pbData, wintypes.HLOCAL))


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
            os.fsync(tmp_file.fileno())
        os.replace(tmp_name, path)
    except Exception:
        if os.path.exists(tmp_name):
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
        raise


def _format_display_user(user: str, domain: str | None) -> str:
    if not domain or domain == ".":
        return user
    return f"{domain}\\{user}"


def verify_and_save_password(
    password: str,
    explicit_user: str | None = None,
    auth_path: Path | None = None,
) -> tuple[bool, str, str]:
    """Verify Windows password via LogonUserW and persist DPAPI-encrypted blob."""
    if not IS_WINDOWS or _advapi32 is None or _kernel32 is None:
        return False, "Xác thực Windows DPAPI chỉ hỗ trợ trên Windows.", ""

    if not isinstance(password, str) or password == "":
        return False, "Vui lòng nhập mật khẩu Windows.", ""

    if explicit_user and explicit_user.strip():
        parsed = _parse_identity(explicit_user)
        candidates = [parsed] if parsed else []
    else:
        candidates = discover_candidate_identities()

    if not candidates:
        return False, "Không tìm thấy tài khoản Windows phù hợp để xác thực.", ""

    last_err = 0
    for user, domain in candidates:
        token = wintypes.HANDLE()
        ok = False
        try:
            ok = bool(
                _advapi32.LogonUserW(
                    user,
                    domain,
                    password,
                    LOGON32_LOGON_NETWORK,
                    LOGON32_PROVIDER_DEFAULT,
                    ctypes.byref(token),
                )
            )
            if not ok:
                last_err = ctypes.get_last_error()
        finally:
            if token.value:
                _kernel32.CloseHandle(token)

        if ok:
            payload = {
                "user": user,
                "domain": domain or "",
                "password": password,
            }
            plaintext = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            encrypted = _dpapi_protect(plaintext)
            target_path = auth_path or get_bg_auth_path()
            _atomic_write_bytes(target_path, encrypted)
            display_user = _format_display_user(user, domain)
            return True, f"Đã xác thực & lưu mật khẩu DPAPI cho {display_user}.", display_user

    if last_err == ERROR_LOGON_FAILURE and _is_passwordless_windows_hello():
        return (
            False,
            "Đăng nhập thất bại (lỗi 1326): Windows đang bật chế độ chỉ cho phép Windows Hello "
            "(DevicePasswordLessBuildVersion=2). Hãy vào Settings > Accounts > Sign-in options, "
            "tắt 'Only allow Windows Hello sign-in for Microsoft accounts' và đăng nhập bằng mật khẩu một lần.",
            "",
        )
    if last_err == ERROR_LOGON_FAILURE:
        return (
            False,
            "Mật khẩu Windows không đúng (Win32 error 1326). Hãy nhập đúng mật khẩu đăng nhập Windows "
            "(không phải mã PIN 4-6 số) hoặc mật khẩu tài khoản Microsoft.",
            "",
        )
    return False, f"Xác thực Windows thất bại (Win32 error {last_err}).", ""


def load_saved_credentials(auth_path: Path | None = None) -> dict[str, Any] | None:
    """Load and decrypt saved credentials from config/bg_auth.dat, or None if unavailable."""
    if not IS_WINDOWS:
        return None
    target_path = auth_path or get_bg_auth_path()
    if not target_path.is_file():
        return None
    try:
        raw = target_path.read_bytes()
        plaintext = _dpapi_unprotect(raw)
        data = json.loads(plaintext.decode("utf-8"))
        if isinstance(data, dict) and data.get("user") and isinstance(data.get("password"), str):
            return {
                "user": str(data["user"]),
                "domain": str(data.get("domain") or ""),
                "password": str(data["password"]),
            }
    except Exception:
        return None
    return None


def has_saved_credentials(auth_path: Path | None = None) -> tuple[bool, str]:
    """Check whether valid DPAPI credentials exist without exposing the password."""
    creds = load_saved_credentials(auth_path=auth_path)
    if not creds:
        return False, ""
    display_user = _format_display_user(creds["user"], creds.get("domain"))
    return True, display_user


def clear_saved_credentials(auth_path: Path | None = None) -> bool:
    """Delete saved DPAPI credentials file if present."""
    target_path = auth_path or get_bg_auth_path()
    try:
        if target_path.exists():
            target_path.unlink()
        return True
    except OSError:
        return False
