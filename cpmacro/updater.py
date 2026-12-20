"""GitHub Releases auto-updater for CPMacro."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any, Callable
import urllib.error
import urllib.parse
import urllib.request

from cpmacro import __version__

GITHUB_REPO = "lostempyrea/CPMacro"
GITHUB_LATEST_RELEASE_API = "https://api.github.com/repos/lostempyrea/CPMacro/releases/latest"
EXPECTED_ASSET_NAME = "CPMacro.exe"
ALLOWED_DOWNLOAD_HOSTS = frozenset(
    {
        "github.com",
        "objects.githubusercontent.com",
        "release-assets.githubusercontent.com",
        "github-releases.githubusercontent.com",
    }
)

_SEMVER_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")
_CHUNK_SIZE = 65536


def parse_semver(tag: str) -> tuple[int, int, int]:
    """Parse a semantic version tag into a (major, minor, patch) tuple."""
    if not isinstance(tag, str):
        return (0, 0, 0)
    cleaned = tag.strip()
    if cleaned.startswith(("v", "V")):
        cleaned = cleaned[1:]
    core = re.split(r"[-+]", cleaned, maxsplit=1)[0].strip()
    match = _SEMVER_RE.match(core)
    if not match:
        return (0, 0, 0)
    return (int(match.group(1)), int(match.group(2)), int(match.group(3)))


def is_newer_version(latest_tag: str, current_version: str) -> bool:
    """Return True if latest_tag represents a strictly newer version than current_version."""
    return parse_semver(latest_tag) > parse_semver(current_version)


def _is_allowed_download_url(url: str) -> bool:
    """Verify that the download URL uses HTTPS and points to an allowed GitHub host."""
    if not isinstance(url, str) or not url.strip():
        return False
    try:
        parsed = urllib.parse.urlparse(url.strip())
    except ValueError:
        return False
    if parsed.scheme.lower() != "https":
        return False
    host = (parsed.hostname or "").lower()
    if not host:
        return False
    return (
        host in ALLOWED_DOWNLOAD_HOSTS
        or host.endswith(".githubusercontent.com")
        or host.endswith(".github.com")
    )


_UNSAFE_CMD_CHARS = ('"', "\r", "\n", "\x00", "%")


def _validate_cmd_path(path: Path, label: str) -> str:
    raw = str(path)
    if any(ch in raw for ch in _UNSAFE_CMD_CHARS):
        raise ValueError(f"Unsafe character in {label}: {raw!r}")
    return raw


def build_windows_updater_script(pid: int, new_exe: Path, target_exe: Path) -> str:
    """Build a Windows .cmd script that waits for pid, replaces target_exe, relaunches, and self-deletes."""
    new_exe_str = _validate_cmd_path(new_exe, "new_exe")
    target_exe_str = _validate_cmd_path(target_exe, "target_exe")
    target_name = _validate_cmd_path(Path(target_exe.name), "target_exe.name")
    return (
        "@echo off\r\n"
        "chcp 65001 >nul\r\n"
        "setlocal\r\n"
        'set "_MEIPASS2="\r\n'
        'set "_PYI_APPLICATION_HOME_DIR="\r\n'
        'set "_PYI_ARCHIVE_FILE="\r\n'
        'set "_PYI_PARENT_PROCESS_LEVEL="\r\n'
        'set "_PYI_SPLASH_IPC="\r\n'
        f'set "PID={int(pid)}"\r\n'
        f'set "NEW_EXE={new_exe_str}"\r\n'
        f'set "TARGET_EXE={target_exe_str}"\r\n'
        f'set "TARGET_NAME={target_name}"\r\n'
        "set /a TRIES=0\r\n"
        ":wait_pid\r\n"
        'tasklist /FI "PID eq %PID%" 2>nul | find /I "%PID%" >nul\r\n'
        "if errorlevel 1 goto replace_exe\r\n"
        "set /a TRIES+=1\r\n"
        "if %TRIES% GEQ 10 goto replace_exe\r\n"
        "ping -n 2 127.0.0.1 >nul\r\n"
        "goto wait_pid\r\n"
        ":replace_exe\r\n"
        "set /a MOVES=0\r\n"
        ":move_loop\r\n"
        'move /y "%NEW_EXE%" "%TARGET_EXE%" >nul 2>&1\r\n'
        "if not errorlevel 1 goto launch_app\r\n"
        "set /a MOVES+=1\r\n"
        'if %MOVES% GEQ 2 taskkill /F /IM "%TARGET_NAME%" >nul 2>&1\r\n'
        "if %MOVES% GEQ 15 goto cleanup\r\n"
        "ping -n 2 127.0.0.1 >nul\r\n"
        "goto move_loop\r\n"
        ":launch_app\r\n"
        'start "" "%TARGET_EXE%"\r\n'
        ":cleanup\r\n"
        'del "%~f0" >nul 2>&1\r\n'
    )


def _build_clean_relaunch_env(base_env: dict[str, str] | None = None) -> dict[str, str]:
    """Return a copy of the environment stripped of PyInstaller bootstrap variables."""
    env = dict(os.environ) if base_env is None else dict(base_env)
    for key in [k for k in env if k.upper().startswith(("_MEI", "_PYI_"))]:
        del env[key]
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        norm_meipass = os.path.normcase(os.path.normpath(str(meipass)))
        for key in list(env):
            if key.upper() == "PATH":
                parts = [
                    p
                    for p in env[key].split(os.pathsep)
                    if not p or os.path.normcase(os.path.normpath(p)) != norm_meipass
                ]
                env[key] = os.pathsep.join(parts)
    return env


def _default_spawn(cmd: list[str]) -> Any:
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) | getattr(
        subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200
    )
    startupinfo = subprocess.STARTUPINFO()
    startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    startupinfo.wShowWindow = 0  # SW_HIDE
    return subprocess.Popen(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env=_build_clean_relaunch_env(),
        creationflags=creationflags,
        startupinfo=startupinfo,
        close_fds=True,
    )


def _default_exit() -> None:
    os._exit(0)


class AutoUpdater:
    """Thread-safe GitHub Releases auto-updater for frozen Windows builds."""

    def __init__(
        self,
        current_version: str = __version__,
        repo: str = GITHUB_REPO,
        api_url: str = GITHUB_LATEST_RELEASE_API,
        is_frozen: bool | None = None,
        current_exe: Path | None = None,
        on_before_exit: Callable[[], None] | None = None,
        opener: Callable[..., Any] | None = None,
        spawn_fn: Callable[[list[str]], Any] | None = None,
        exit_fn: Callable[[], None] | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self._current_version = str(current_version)
        self._repo = repo
        if repo != GITHUB_REPO and api_url == GITHUB_LATEST_RELEASE_API:
            self._api_url = f"https://api.github.com/repos/{repo}/releases/latest"
        else:
            self._api_url = api_url
        self._is_frozen = bool(getattr(sys, "frozen", False)) if is_frozen is None else bool(is_frozen)
        if current_exe is not None:
            self._current_exe = Path(current_exe)
        else:
            self._current_exe = Path(sys.executable)

        self._on_before_exit = on_before_exit
        self._opener = opener or urllib.request.urlopen
        self._spawn_fn = spawn_fn or _default_spawn
        self._exit_fn = exit_fn or _default_exit

        self._bg_thread: threading.Thread | None = None
        self._apply_thread: threading.Thread | None = None

        self._status: dict[str, Any] = {
            "state": "idle",
            "current_version": self._current_version,
            "latest_version": "",
            "has_update": False,
            "release_url": "",
            "release_notes": "",
            "asset_name": "",
            "asset_url": "",
            "asset_size": 0,
            "downloaded_bytes": 0,
            "progress_pct": 0,
            "is_frozen": self._is_frozen,
            "can_self_update": self._is_frozen,
            "checked_at": None,
            "error": "",
        }

    def get_status(self) -> dict[str, Any]:
        """Return a thread-safe snapshot of the updater state."""
        with self._lock:
            return dict(self._status)

    def check_for_update(self, timeout: float = 10.0) -> dict[str, Any]:
        """Query GitHub latest release API and update status."""
        with self._lock:
            if self._status["state"] in ("downloading", "applying"):
                return dict(self._status)
            self._status["state"] = "checking"
            self._status["error"] = ""

        req = urllib.request.Request(
            self._api_url,
            headers={
                "User-Agent": f"CPMacro/{self._current_version}",
                "Accept": "application/vnd.github+json",
            },
        )
        try:
            with self._opener(req, timeout=timeout) as resp:
                raw = resp.read()
            data = json.loads(raw.decode("utf-8"))
            if not isinstance(data, dict):
                raise ValueError("Invalid JSON object from GitHub API")
        except urllib.error.HTTPError as exc:
            if exc.code in (403, 429):
                err = "GitHub API đang giới hạn tốc độ (rate limit). Vui lòng thử lại sau."
            elif exc.code == 404:
                err = "Không tìm thấy bản phát hành nào trên GitHub (404)."
            else:
                err = f"Lỗi máy chủ GitHub khi kiểm tra cập nhật (HTTP {exc.code})."
            with self._lock:
                self._status["state"] = "error"
                self._status["error"] = err
                self._status["checked_at"] = time.time()
                return dict(self._status)
        except (urllib.error.URLError, TimeoutError, OSError):
            with self._lock:
                self._status["state"] = "error"
                self._status["error"] = "Không thể kết nối tới GitHub để kiểm tra cập nhật."
                self._status["checked_at"] = time.time()
                return dict(self._status)
        except (json.JSONDecodeError, UnicodeDecodeError, ValueError):
            with self._lock:
                self._status["state"] = "error"
                self._status["error"] = "Phản hồi từ GitHub API không hợp lệ."
                self._status["checked_at"] = time.time()
                return dict(self._status)

        tag_name = str(data.get("tag_name") or "").strip()
        latest_version = tag_name.lstrip("vV")
        raw_release_url = str(data.get("html_url") or "").strip()
        release_url = raw_release_url if _is_allowed_download_url(raw_release_url) else ""
        release_notes = str(data.get("body") or "")

        asset_name = ""
        asset_url = ""
        asset_size = 0
        assets = data.get("assets")
        if isinstance(assets, list):
            for item in assets:
                if isinstance(item, dict) and item.get("name") == EXPECTED_ASSET_NAME:
                    asset_name = str(item.get("name") or "")
                    asset_url = str(item.get("browser_download_url") or "")
                    try:
                        asset_size = int(item.get("size") or 0)
                    except (TypeError, ValueError):
                        asset_size = 0
                    break

        has_update = is_newer_version(tag_name, self._current_version)
        with self._lock:
            self._status["latest_version"] = latest_version
            self._status["has_update"] = has_update
            self._status["release_url"] = release_url
            self._status["release_notes"] = release_notes
            self._status["asset_name"] = asset_name
            self._status["asset_url"] = asset_url
            self._status["asset_size"] = asset_size
            self._status["downloaded_bytes"] = 0
            self._status["progress_pct"] = 0
            self._status["checked_at"] = time.time()
            self._status["error"] = ""
            self._status["state"] = "update_available" if has_update else "up_to_date"
            return dict(self._status)

    def start_background_check(self, delay_sec: float = 2.0) -> None:
        """Start a single non-blocking daemon thread to check for updates."""
        with self._lock:
            if self._bg_thread is not None and self._bg_thread.is_alive():
                return

            def _worker() -> None:
                if delay_sec > 0:
                    time.sleep(delay_sec)
                self.check_for_update()

            self._bg_thread = threading.Thread(
                target=_worker,
                name="CpMacroAutoUpdateCheck",
                daemon=True,
            )
            self._bg_thread.start()

    def apply_update(self) -> tuple[bool, str]:
        """Validate update preconditions and start streaming download + replacement."""
        with self._lock:
            if self._status["state"] in ("downloading", "applying"):
                return False, "Đang tiến hành tải và cài đặt bản cập nhật."
            if not self._status["has_update"]:
                return False, "Hiện không có bản cập nhật mới."
            asset_url = str(self._status["asset_url"] or "")
            asset_size = int(self._status["asset_size"] or 0)
            if not _is_allowed_download_url(asset_url):
                return False, "Không tìm thấy tệp CPMacro.exe hợp lệ từ GitHub để cập nhật."
            if not self._is_frozen:
                return (
                    False,
                    "Đang chạy từ mã nguồn Python — hãy dùng git pull hoặc tải CPMacro.exe mới tại trang Release.",
                )

            target_dir = self._current_exe.parent
            try:
                target_dir.mkdir(parents=True, exist_ok=True)
                probe = tempfile.NamedTemporaryFile(
                    dir=str(target_dir),
                    prefix=".cpmacro_write_test_",
                    delete=True,
                )
                probe.close()
            except OSError:
                return (
                    False,
                    f"Không có quyền ghi vào thư mục {target_dir}. Vui lòng chạy với quyền Administrator.",
                )

            self._status["state"] = "downloading"
            self._status["downloaded_bytes"] = 0
            self._status["progress_pct"] = 0
            self._status["error"] = ""

            self._apply_thread = threading.Thread(
                target=self._download_and_apply,
                args=(asset_url, asset_size),
                name="CpMacroAutoUpdateApply",
                daemon=True,
            )
            self._apply_thread.start()
            return True, "Đang tải bản cập nhật CPMacro.exe..."

    def _download_and_apply(self, asset_url: str, asset_size: int) -> None:
        new_exe = self._current_exe.parent / f"{EXPECTED_ASSET_NAME}.new"
        req = urllib.request.Request(
            asset_url,
            headers={"User-Agent": f"CPMacro/{self._current_version}"},
        )
        downloaded = 0
        try:
            with self._opener(req, timeout=60.0) as resp:
                if hasattr(resp, "geturl"):
                    final_url = resp.geturl()
                    if final_url and not _is_allowed_download_url(str(final_url)):
                        raise ValueError("URL chuyển hướng tải xuống không thuộc máy chủ GitHub được phép.")
                with new_exe.open("wb") as out_file:
                    while True:
                        chunk = resp.read(_CHUNK_SIZE)
                        if not chunk:
                            break
                        downloaded += len(chunk)
                        if asset_size > 0 and downloaded > asset_size:
                            raise ValueError(
                                f"Kích thước tệp tải về vượt quá giới hạn ({downloaded}/{asset_size} bytes)."
                            )
                        out_file.write(chunk)
                        with self._lock:
                            self._status["downloaded_bytes"] = downloaded
                            if asset_size > 0:
                                self._status["progress_pct"] = min(
                                    100, int((downloaded * 100) / asset_size)
                                )

            if asset_size > 0 and downloaded != asset_size:
                raise ValueError(
                    f"Kích thước tệp tải về không khớp ({downloaded}/{asset_size} bytes)."
                )

            with new_exe.open("rb") as f:
                magic = f.read(2)
            if magic != b"MZ":
                raise ValueError("Tệp tải về không phải tệp thực thi Windows hợp lệ (MZ).")

            with self._lock:
                self._status["state"] = "applying"
                self._status["progress_pct"] = 100

            if self._exit_fn is _default_exit:
                time.sleep(0.25)

            pid = os.getpid()
            script_path = Path(tempfile.gettempdir()) / f"cpmacro_update_{pid}.cmd"
            script_text = build_windows_updater_script(pid, new_exe, self._current_exe)
            with script_path.open("w", encoding="utf-8", newline="") as sf:
                sf.write(script_text)

            self._spawn_fn(["cmd.exe", "/c", str(script_path)])

            if self._on_before_exit is not None:
                try:
                    self._on_before_exit()
                except Exception:
                    pass
            self._exit_fn()
        except Exception as exc:
            try:
                new_exe.unlink(missing_ok=True)
            except OSError:
                pass
            with self._lock:
                self._status["state"] = "error"
                self._status["error"] = f"Cập nhật thất bại: {exc}"
