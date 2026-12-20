"""Stdlib ThreadingHTTPServer providing the CPMacro REST API and static WebUI."""

from __future__ import annotations

from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import mimetypes
import os
from pathlib import Path
import re
import select
import socket
import subprocess
import sys
import threading
import time
from typing import Any, Callable
from urllib.parse import parse_qs, urlparse

import cv2
import numpy as np
try:
    import psutil
except ImportError:
    psutil = None  # type: ignore[assignment]

IS_WINDOWS = sys.platform == "win32"

from cpmacro import __version__
from cpmacro.bg_worker import (
    clear_session_lease,
    get_bg_ipc_dir,
    get_session_lease_path,
    get_worker_snapshot_path,
    get_worker_status_path,
    is_session_lease_valid,
    read_worker_status,
    send_worker_command,
)
from cpmacro.child_session import (
    disable_background_worker_task,
    get_child_session_host_exe_path,
    get_child_session_status,
    start_seamless_background_mode,
    stop_seamless_background_mode,
)
from cpmacro.config_manager import ConfigManager, get_static_dir
from cpmacro.dpapi_auth import (
    clear_saved_credentials,
    get_bg_auth_path,
    has_saved_credentials,
    load_saved_credentials,
    verify_and_save_password,
)
from cpmacro.input_driver import InputDriver
from cpmacro.macro_engine import MacroEngine, MacroState
from cpmacro.resource_optimizer import (
    ResourceOptimizer,
    apply_roblox_fps_cap,
    clear_roblox_fps_cap,
)
from cpmacro.updater import AutoUpdater
from cpmacro.window_capture import capture_window_bgr, list_roblox_windows

SAFE_TEMPLATE_RE = re.compile(r"^[A-Za-z0-9_-]+(?:\.png)?$")


def _is_child_session_host_running() -> bool:
    """Return True if CpMacroChildSessionHost.exe is running (keeping Child Session Active)."""
    if not IS_WINDOWS or psutil is None:
        return True
    try:
        return any(
            (p.info.get("name") or "").lower() == "cpmacrochildsessionhost.exe"
            for p in psutil.process_iter(["name"])
        )
    except Exception:
        return True


def _reattach_child_session_host(
    width: int = 1920,
    height: int = 1080,
    ipc_dir: Path | None = None,
) -> tuple[bool, str]:
    """Reattach CpMacroChildSessionHost.exe to Session 2 without restarting the running Roblox process."""
    if not IS_WINDOWS:
        return False, "Chỉ hỗ trợ trên Windows."
    creds = load_saved_credentials()
    if not creds:
        return False, "NEED_PASSWORD"
    exe_path = get_child_session_host_exe_path()
    if not exe_path.is_file():
        return False, f"Không tìm thấy {exe_path}"
    status_path = get_worker_status_path(ipc_dir=ipc_dir)
    status_path.parent.mkdir(parents=True, exist_ok=True)
    w = max(800, int(width))
    h = max(600, int(height))
    creation_flags = getattr(subprocess, "DETACHED_PROCESS", 0x00000008) | getattr(
        subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200
    )
    try:
        cmd = [
            str(exe_path),
            "--stdin-creds",
            "--status-file",
            str(status_path),
            "--host-pid",
            str(os.getpid()),
        ]
        if is_session_lease_valid(ipc_dir=ipc_dir):
            cmd.extend(["--lease-file", str(get_session_lease_path(ipc_dir=ipc_dir))])
        cmd.extend([str(w), str(h)])
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=creation_flags,
        )
        assert proc.stdin is not None
        blob = f"{creds['user']}\n{creds.get('domain', '')}\n{creds['password']}\n".encode("utf-8")
        proc.stdin.write(blob)
        proc.stdin.flush()
        proc.stdin.close()
    except OSError as exc:
        return False, f"Không thể mở lại CpMacroChildSessionHost.exe: {exc}"
    return True, "Đã kết nối lại màn hình Child Session để giữ phiên Active."


class _AppContext:
    def __init__(
        self,
        config_manager: ConfigManager,
        engine: MacroEngine,
        input_driver: InputDriver,
        static_dir: Path,
        capture_fn: Callable[[int], tuple[np.ndarray | None, str]],
        list_windows_fn: Callable[[], list[dict[str, Any]]],
        background_status_fn: Callable[[], dict[str, Any]],
        launch_child_session_fn: Callable[[int, int], tuple[bool, str]] | None,
        stop_child_session_fn: Callable[[], tuple[bool, str]],
        verify_bg_auth_fn: Callable[[str, str | None], tuple[bool, str, str]],
        has_saved_auth_fn: Callable[[], tuple[bool, str]],
        bg_ipc_dir: Path,
        bg_auth_path: Path,
        updater: AutoUpdater | None = None,
        shutdown_event: threading.Event | None = None,
    ) -> None:
        self.config_manager = config_manager
        self.engine = engine
        self.input_driver = input_driver
        self.static_dir = static_dir
        self.capture_fn = capture_fn
        self.list_windows_fn = list_windows_fn
        self.background_status_fn = background_status_fn
        self.launch_child_session_fn = launch_child_session_fn
        self.stop_child_session_fn = stop_child_session_fn
        self.verify_bg_auth_fn = verify_bg_auth_fn
        self.has_saved_auth_fn = has_saved_auth_fn
        self.bg_ipc_dir = bg_ipc_dir
        self.bg_auth_path = bg_auth_path
        self.optimizer = ResourceOptimizer()
        self.shutdown_event = shutdown_event if shutdown_event is not None else threading.Event()
        self._ui_lock = threading.Lock()
        self._ui_clients = 0
        self._ui_ever_connected = False
        self._ui_last_disconnect_mono: float | None = None
        self._updating = False

        def _before_update_exit() -> None:
            self.mark_updating()
            try:
                worker_active, _ = read_worker_status(ipc_dir=self.bg_ipc_dir)
                if worker_active:
                    send_worker_command("shutdown_worker", wait_timeout_sec=2.5, ipc_dir=self.bg_ipc_dir)
                    time.sleep(0.3)
            except Exception:
                pass
            try:
                clear_session_lease(ipc_dir=self.bg_ipc_dir)
            except Exception:
                pass
            try:
                disable_background_worker_task()
            except Exception:
                pass
            engine.shutdown()

        self.updater = updater if updater is not None else AutoUpdater(on_before_exit=_before_update_exit)

    def mark_updating(self) -> None:
        with self._ui_lock:
            self._updating = True

    def is_updating(self) -> bool:
        with self._ui_lock:
            if self._updating:
                return True
        try:
            return self.updater.get_status().get("state") in ("downloading", "applying")
        except Exception:
            return False

    def register_ui_client(self) -> None:
        with self._ui_lock:
            self._ui_clients += 1
            self._ui_ever_connected = True
            self._ui_last_disconnect_mono = None

    def unregister_ui_client(self) -> None:
        with self._ui_lock:
            self._ui_clients = max(0, self._ui_clients - 1)
            if self._ui_clients == 0:
                self._ui_last_disconnect_mono = time.monotonic()

    def should_auto_exit(self, grace_sec: float = 3.5) -> bool:
        if self.is_updating():
            return False
        with self._ui_lock:
            if not self._ui_ever_connected or self._ui_clients > 0:
                return False
            if self._ui_last_disconnect_mono is None:
                return False
            return (time.monotonic() - self._ui_last_disconnect_mono) >= float(grace_sec)


def _make_handler(ctx: _AppContext) -> type[BaseHTTPRequestHandler]:
    class CpMacroRequestHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            # Silence default stderr access spam in production/tests
            return

        def _send_bytes(
            self,
            status: int,
            content_type: str,
            body: bytes,
            cache_control: str = "no-store",
        ) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", cache_control)
            self.end_headers()
            self.wfile.write(body)

        def _send_json(self, status: int, data: Any) -> None:
            raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
            self._send_bytes(status, "application/json; charset=utf-8", raw)

        def _read_json_body(self) -> dict[str, Any]:
            length_hdr = self.headers.get("Content-Length")
            if not length_hdr:
                return {}
            length = int(length_hdr)
            if length <= 0 or length > 2 * 1024 * 1024:
                raise ValueError("Invalid Content-Length")
            raw = self.rfile.read(length)
            parsed = json.loads(raw.decode("utf-8"))
            if not isinstance(parsed, dict):
                raise ValueError("Request body must be a JSON object")
            return parsed

        def _target_hwnd(self, body: dict[str, Any] | None = None, query: dict[str, list[str]] | None = None) -> int | None:
            if body and body.get("hwnd"):
                return int(body["hwnd"])
            if query and query.get("hwnd"):
                return int(query["hwnd"][0])
            return ctx.engine.get_status().get("attached_hwnd")

        def _templates_present(self) -> list[str]:
            t_dir = ctx.config_manager.templates_dir
            return sorted(p.name for p in t_dir.glob("*.png")) if t_dir.exists() else []

        def _build_background_status(self) -> dict[str, Any]:
            bg = dict(ctx.background_status_fn())
            worker_active, worker_status = read_worker_status(ipc_dir=ctx.bg_ipc_dir)
            has_auth, saved_user = ctx.has_saved_auth_fn()
            bg["has_saved_auth"] = bool(has_auth)
            bg["saved_user"] = str(saved_user)
            bg["bg_worker_active"] = bool(worker_active)
            bg["host_running"] = bool(_is_child_session_host_running())
            bg["roblox_ready"] = bool(
                worker_active and worker_status is not None and worker_status.get("roblox_ready")
            )
            bg.pop("password", None)
            return bg

        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            path = parsed.path
            query = parse_qs(parsed.query)

            if path == "/":
                index_file = ctx.static_dir / "index.html"
                if not index_file.is_file():
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": "index.html not found"})
                    return
                self._send_bytes(
                    HTTPStatus.OK,
                    "text/html; charset=utf-8",
                    index_file.read_bytes(),
                )
                return

            if path.startswith("/static/"):
                rel = path[len("/static/") :]
                candidate = (ctx.static_dir / rel).resolve()
                static_root = ctx.static_dir.resolve()
                if static_root not in candidate.parents or not candidate.is_file():
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": "Static asset not found"})
                    return
                ctype, _ = mimetypes.guess_type(str(candidate))
                self._send_bytes(
                    HTTPStatus.OK,
                    ctype or "application/octet-stream",
                    candidate.read_bytes(),
                )
                return

            if path == "/api/status":
                worker_active, worker_status = read_worker_status(ipc_dir=ctx.bg_ipc_dir)
                if worker_active and worker_status is not None:
                    status = dict(worker_status)
                    status["version"] = __version__
                    status["templates_present"] = self._templates_present()
                    status["bg_worker_active"] = True
                    self._send_json(HTTPStatus.OK, status)
                    return

                status = ctx.engine.get_status()
                status["version"] = __version__
                status["templates_present"] = self._templates_present()
                status["bg_worker_active"] = False
                local_hwnd = status.get("attached_hwnd")
                local_pid = ctx.optimizer.get_hwnd_pid(local_hwnd) if local_hwnd else None
                status["resources"] = ctx.optimizer.collect_telemetry(
                    local_pid, ctx.config_manager.get()
                )
                self._send_json(HTTPStatus.OK, status)
                return

            if path == "/api/update/status":
                self._send_json(HTTPStatus.OK, ctx.updater.get_status())
                return

            if path == "/api/windows":
                windows = ctx.list_windows_fn()
                self._send_json(HTTPStatus.OK, {"windows": windows})
                return

            if path == "/api/config":
                cfg = ctx.config_manager.get()
                cfg.pop("password", None)
                self._send_json(HTTPStatus.OK, cfg)
                return

            if path == "/api/background_status":
                self._send_json(HTTPStatus.OK, self._build_background_status())
                return

            if path == "/api/snapshot.png":
                worker_active, _ = read_worker_status(ipc_dir=ctx.bg_ipc_dir)
                if worker_active:
                    seq, ack = send_worker_command(
                        "capture_snapshot",
                        wait_timeout_sec=2.5,
                        ipc_dir=ctx.bg_ipc_dir,
                    )
                    if ack is not None and int(ack.get("last_cmd_seq", 0)) >= seq and not ack.get("last_cmd_ok", True):
                        err = str(ack.get("last_cmd_error") or "Worker capture failed")
                        self._send_json(HTTPStatus.CONFLICT, {"error": err})
                        return
                    snap_path = get_worker_snapshot_path(ctx.bg_ipc_dir)
                    if not snap_path.is_file():
                        self._send_json(HTTPStatus.CONFLICT, {"error": "Worker snapshot unavailable"})
                        return
                    self._send_bytes(HTTPStatus.OK, "image/png", snap_path.read_bytes())
                    return

                hwnd = self._target_hwnd(query=query)
                if not hwnd:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "No Roblox window attached"})
                    return
                frame, cap_status = ctx.capture_fn(hwnd)
                if cap_status != "OK" or frame is None:
                    self._send_json(
                        HTTPStatus.CONFLICT,
                        {"error": f"Capture failed: {cap_status}", "capture_status": cap_status},
                    )
                    return
                ok, encoded = cv2.imencode(".png", frame)
                if not ok:
                    self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": "PNG encode failed"})
                    return
                self._send_bytes(HTTPStatus.OK, "image/png", encoded.tobytes())
                return

            if path == "/api/app/events":
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "keep-alive")
                self.end_headers()
                ctx.register_ui_client()
                try:
                    self.wfile.write(b": connected\n\n")
                    self.wfile.flush()
                    last_ping = time.monotonic()
                    while not ctx.shutdown_event.is_set():
                        readable, _, _ = select.select([self.connection], [], [], 0.5)
                        if readable:
                            try:
                                peek = self.connection.recv(1, socket.MSG_PEEK)
                                if not peek:
                                    break
                                if not self.connection.recv(1024):
                                    break
                            except OSError:
                                break
                        if ctx.shutdown_event.is_set():
                            break
                        now_m = time.monotonic()
                        if now_m - last_ping >= 15.0:
                            last_ping = now_m
                            self.wfile.write(b": ping\n\n")
                            self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                    pass
                finally:
                    ctx.unregister_ui_client()
                self.close_connection = True
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"error": f"Unknown endpoint: {path}"})

        def do_POST(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            path = parsed.path

            if path == "/api/app/closing":
                length_hdr = self.headers.get("Content-Length")
                if length_hdr:
                    try:
                        length = int(length_hdr)
                        if 0 < length <= 65536:
                            self.rfile.read(length)
                    except (ValueError, OSError):
                        pass
                self._send_json(HTTPStatus.OK, {"ok": True})
                return

            try:
                body = self._read_json_body()
            except (ValueError, json.JSONDecodeError) as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return

            if path == "/api/attach":
                hwnd_val = body.get("hwnd")
                hwnd = int(hwnd_val) if hwnd_val else None
                ctx.engine.attach_window(hwnd)
                self._send_json(HTTPStatus.OK, {"ok": True, "status": ctx.engine.get_status()})
                return

            if path == "/api/control":
                action = body.get("action")
                if action not in (
                    "start",
                    "start_full_afk",
                    "pause",
                    "toggle",
                    "stop",
                    "purge_now",
                    "walk_to_cauldron",
                    "configure_aura_filter",
                ):
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": f"Unknown action '{action}'"})
                    return

                worker_active, _ = read_worker_status(ipc_dir=ctx.bg_ipc_dir)
                if worker_active:
                    if action in ("start", "start_full_afk", "walk_to_cauldron", "purge_now") and not _is_child_session_host_running():
                        re_ok, _ = _reattach_child_session_host(1920, 1080, ctx.bg_ipc_dir)
                        if re_ok:
                            time.sleep(1.5)
                    seq, ack = send_worker_command(
                        str(action),
                        wait_timeout_sec=1.5,
                        ipc_dir=ctx.bg_ipc_dir,
                    )
                    if ack is None:
                        _, ack = read_worker_status(ipc_dir=ctx.bg_ipc_dir)
                    ok = True
                    if ack is not None and int(ack.get("last_cmd_seq", 0)) >= seq:
                        ok = bool(ack.get("last_cmd_ok", True))
                    self._send_json(
                        HTTPStatus.OK if ok else HTTPStatus.CONFLICT,
                        {"ok": ok, "status": ack or {}},
                    )
                    return

                ok = True
                if action == "start":
                    ok = ctx.engine.start()
                elif action == "start_full_afk":
                    ok = ctx.engine.start_full_afk()
                elif action == "pause":
                    ctx.engine.pause()
                elif action == "toggle":
                    ctx.engine.toggle_start_pause()
                elif action == "stop":
                    ctx.engine.stop()
                elif action == "purge_now":
                    ok = ctx.engine.trigger_purge_now()
                elif action == "walk_to_cauldron":
                    ok = ctx.engine.trigger_walk_to_cauldron_now()
                elif action == "configure_aura_filter":
                    ok = ctx.engine.trigger_configure_aura_filter_now()
                status = ctx.engine.get_status()
                self._send_json(
                    HTTPStatus.OK if ok else HTTPStatus.CONFLICT,
                    {"ok": ok, "status": status},
                )
                return

            if path == "/api/optimize_now":
                worker_active, _ = read_worker_status(ipc_dir=ctx.bg_ipc_dir)
                if worker_active:
                    seq, ack = send_worker_command(
                        "optimize_now",
                        wait_timeout_sec=2.0,
                        ipc_dir=ctx.bg_ipc_dir,
                    )
                    if ack is None:
                        _, ack = read_worker_status(ipc_dir=ctx.bg_ipc_dir)
                    ok = True
                    if ack is not None and int(ack.get("last_cmd_seq", 0)) >= seq:
                        ok = bool(ack.get("last_cmd_ok", True))
                    self._send_json(
                        HTTPStatus.OK if ok else HTTPStatus.CONFLICT,
                        {"ok": ok, "status": ack or {}},
                    )
                    return

                local_status = ctx.engine.get_status()
                local_hwnd = local_status.get("attached_hwnd")
                cur_state = local_status.get("state")
                local_pid = ctx.optimizer.get_hwnd_pid(local_hwnd) if local_hwnd else None
                cfg = ctx.config_manager.get()
                if local_pid:
                    if cur_state in (MacroState.CAULDRON_SPAM, MacroState.SCHEDULED_PURGE):
                        limits_res = ctx.optimizer.apply_roblox_limits(local_pid, cfg, force=True)
                    else:
                        limits_res = ctx.optimizer.restore_roblox_defaults(local_pid)
                else:
                    limits_res = None
                trim_res = ctx.optimizer.trim_process_ram(local_pid, include_self=True)
                resources = ctx.optimizer.collect_telemetry(local_pid, cfg)
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "ok": True,
                        "limits": limits_res,
                        "trim": trim_res,
                        "resources": resources,
                    },
                )
                return

            if path == "/api/roblox_fps_cap":
                fps = body.get("fps")
                if isinstance(fps, bool) or not isinstance(fps, int):
                    self._send_json(
                        HTTPStatus.BAD_REQUEST,
                        {"error": "FPS cap phải là 0 (gỡ giới hạn) hoặc từ 10 đến 240."},
                    )
                    return
                if fps == 0:
                    res = clear_roblox_fps_cap()
                elif 10 <= fps <= 240:
                    res = apply_roblox_fps_cap(fps)
                else:
                    self._send_json(
                        HTTPStatus.BAD_REQUEST,
                        {"error": "FPS cap phải là 0 (gỡ giới hạn) hoặc từ 10 đến 240."},
                    )
                    return
                ctx.config_manager.update({"resource_opt": {"roblox_fps_cap": fps}})
                self._send_json(
                    HTTPStatus.OK,
                    {"ok": True, "fps": fps, "result": res},
                )
                return

            if path == "/api/config":
                try:
                    if body.get("reset") is True:
                        updated = ctx.config_manager.reset_to_defaults()
                    else:
                        updated = ctx.config_manager.update(body)
                except ValueError as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                    return
                updated.pop("password", None)
                self._send_json(HTTPStatus.OK, {"ok": True, "config": updated})
                return

            if path == "/api/calibrate_point":
                key = body.get("key")
                rx = body.get("rx")
                ry = body.get("ry")
                if not isinstance(key, str) or rx is None or ry is None:
                    self._send_json(
                        HTTPStatus.BAD_REQUEST,
                        {"error": "Expected 'key', 'rx', and 'ry'"},
                    )
                    return
                try:
                    updated = ctx.config_manager.set_coord(key, float(rx), float(ry))
                except ValueError as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                    return
                self._send_json(
                    HTTPStatus.OK,
                    {"ok": True, "key": key, "coord": updated["coords"][key], "config": updated},
                )
                return

            if path == "/api/crop_template":
                raw_name = body.get("name", "")
                if not isinstance(raw_name, str) or not SAFE_TEMPLATE_RE.match(raw_name.strip()):
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid template name"})
                    return
                name = raw_name.strip()
                if not name.endswith(".png"):
                    name += ".png"

                try:
                    rx = float(body["rx"])
                    ry = float(body["ry"])
                    rw = float(body["rw"])
                    rh = float(body["rh"])
                except (KeyError, TypeError, ValueError):
                    self._send_json(
                        HTTPStatus.BAD_REQUEST,
                        {"error": "Expected numeric rx, ry, rw, rh"},
                    )
                    return

                if not (0.0 <= rx <= 1.0 and 0.0 <= ry <= 1.0 and 0.0 < rw <= 1.0 and 0.0 < rh <= 1.0):
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "ROI values out of [0, 1]"})
                    return

                worker_active, _ = read_worker_status(ipc_dir=ctx.bg_ipc_dir)
                frame: np.ndarray | None = None
                if worker_active:
                    seq, ack = send_worker_command(
                        "capture_snapshot",
                        wait_timeout_sec=2.5,
                        ipc_dir=ctx.bg_ipc_dir,
                    )
                    if ack is not None and int(ack.get("last_cmd_seq", 0)) >= seq and not ack.get("last_cmd_ok", True):
                        err = str(ack.get("last_cmd_error") or "Worker capture failed")
                        self._send_json(HTTPStatus.CONFLICT, {"error": err})
                        return
                    snap_path = get_worker_snapshot_path(ctx.bg_ipc_dir)
                    if not snap_path.is_file():
                        self._send_json(HTTPStatus.CONFLICT, {"error": "Worker snapshot unavailable"})
                        return
                    arr = np.frombuffer(snap_path.read_bytes(), dtype=np.uint8)
                    frame = cv2.imdecode(arr, cv2.IMREAD_COLOR)
                    if frame is None:
                        self._send_json(HTTPStatus.CONFLICT, {"error": "Failed to decode worker snapshot"})
                        return
                else:
                    hwnd = self._target_hwnd(body=body)
                    if not hwnd:
                        self._send_json(HTTPStatus.BAD_REQUEST, {"error": "No Roblox window attached"})
                        return

                    frame, cap_status = ctx.capture_fn(hwnd)
                    if cap_status != "OK" or frame is None:
                        self._send_json(
                            HTTPStatus.CONFLICT,
                            {"error": f"Capture failed: {cap_status}", "capture_status": cap_status},
                        )
                        return

                fh, fw = frame.shape[:2]
                x1 = max(0, min(fw - 1, int(round(rx * fw))))
                y1 = max(0, min(fh - 1, int(round(ry * fh))))
                x2 = max(x1 + 2, min(fw, int(round((rx + rw) * fw))))
                y2 = max(y1 + 2, min(fh, int(round((ry + rh) * fh))))
                crop = frame[y1:y2, x1:x2]

                ctx.config_manager.templates_dir.mkdir(parents=True, exist_ok=True)
                out_path = ctx.config_manager.templates_dir / name
                if not cv2.imwrite(str(out_path), crop):
                    self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": "Failed to save template"})
                    return

                self._send_json(
                    HTTPStatus.OK,
                    {
                        "ok": True,
                        "name": name,
                        "size": [int(crop.shape[1]), int(crop.shape[0])],
                    },
                )
                return

            if path == "/api/test_click":
                cfg = ctx.config_manager.get()
                key = body.get("key")
                if key:
                    if key not in cfg["coords"] or cfg["coords"][key] is None:
                        self._send_json(HTTPStatus.BAD_REQUEST, {"error": f"Coordinate '{key}' not set"})
                        return
                    rx, ry = cfg["coords"][key]
                elif "rx" in body and "ry" in body:
                    rx, ry = float(body["rx"]), float(body["ry"])
                else:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Provide 'key' or 'rx'/'ry'"})
                    return

                worker_active, _ = read_worker_status(ipc_dir=ctx.bg_ipc_dir)
                if worker_active:
                    payload: dict[str, Any] = {"rx": float(rx), "ry": float(ry)}
                    if key:
                        payload["key"] = str(key)
                    seq, ack = send_worker_command(
                        "test_click",
                        payload=payload,
                        wait_timeout_sec=2.0,
                        ipc_dir=ctx.bg_ipc_dir,
                    )
                    clicked = bool(
                        ack is not None
                        and int(ack.get("last_cmd_seq", 0)) >= seq
                        and ack.get("last_cmd_ok", False)
                    )
                    self._send_json(HTTPStatus.OK, {"ok": clicked, "rx": rx, "ry": ry})
                    return

                hwnd = self._target_hwnd(body=body)
                if not hwnd:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "No Roblox window attached"})
                    return

                clicked = ctx.input_driver.click_norm(hwnd, float(rx), float(ry), config=cfg)
                self._send_json(HTTPStatus.OK, {"ok": bool(clicked), "rx": rx, "ry": ry})
                return

            if path == "/api/bg_auth":
                if body.get("clear") is True:
                    clear_saved_credentials(auth_path=ctx.bg_auth_path)
                    has_auth, saved_user = ctx.has_saved_auth_fn()
                    self._send_json(
                        HTTPStatus.OK,
                        {
                            "ok": True,
                            "has_saved_auth": bool(has_auth),
                            "saved_user": saved_user,
                            "message": "Đã xóa mật khẩu Windows đã lưu.",
                        },
                    )
                    return

                password = body.get("password")
                explicit_user = body.get("user")
                if not isinstance(password, str) or password == "":
                    self._send_json(
                        HTTPStatus.BAD_REQUEST,
                        {"ok": False, "error": "Vui lòng nhập mật khẩu Windows."},
                    )
                    return
                if explicit_user is not None and not isinstance(explicit_user, str):
                    self._send_json(
                        HTTPStatus.BAD_REQUEST,
                        {"ok": False, "error": "Invalid 'user' field"},
                    )
                    return

                ok, msg, display_user = ctx.verify_bg_auth_fn(password, explicit_user)
                if ok:
                    self._send_json(
                        HTTPStatus.OK,
                        {
                            "ok": True,
                            "message": msg,
                            "has_saved_auth": True,
                            "saved_user": display_user,
                        },
                    )
                else:
                    has_auth, saved_user = ctx.has_saved_auth_fn()
                    self._send_json(
                        HTTPStatus.BAD_REQUEST,
                        {
                            "ok": False,
                            "error": msg,
                            "has_saved_auth": bool(has_auth),
                            "saved_user": saved_user,
                        },
                    )
                return

            if path == "/api/launch_child_session":
                try:
                    width = int(body.get("width", 1920))
                    height = int(body.get("height", 1080))
                except (TypeError, ValueError):
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid width/height"})
                    return

                if ctx.launch_child_session_fn is not None:
                    ok, msg = ctx.launch_child_session_fn(width, height)
                else:
                    worker_active, _ = read_worker_status(ipc_dir=ctx.bg_ipc_dir)
                    if worker_active:
                        if body.get("reattach_host") and not _is_child_session_host_running():
                            ok, msg = _reattach_child_session_host(width, height, ctx.bg_ipc_dir)
                            if ok:
                                time.sleep(1.5)
                        else:
                            send_worker_command(
                                "relaunch_ps",
                                wait_timeout_sec=2.0,
                                ipc_dir=ctx.bg_ipc_dir,
                            )
                            ok = True
                            msg = "Roblox ngầm đang chạy — đã yêu cầu kết nối lại vào Private Server mới."
                    else:
                        close_local = body.get("close_local_roblox")
                        if close_local is None:
                            close_local = bool(ctx.config_manager.get().get("close_local_roblox_on_bg", True))
                        ok, msg = start_seamless_background_mode(
                            close_local_roblox=bool(close_local),
                            width=width,
                            height=height,
                        )

                bg_status = self._build_background_status()
                if ok:
                    self._send_json(
                        HTTPStatus.OK,
                        {"ok": True, "message": msg, "status": bg_status},
                    )
                else:
                    need_pw = msg == "NEED_PASSWORD"
                    err_text = (
                        "Chưa lưu mật khẩu Windows (DPAPI). Vui lòng nhập và kiểm tra mật khẩu trước."
                        if need_pw
                        else msg
                    )
                    self._send_json(
                        HTTPStatus.CONFLICT,
                        {
                            "ok": False,
                            "error": err_text,
                            "need_password": need_pw,
                            "status": bg_status,
                        },
                    )
                return

            if path == "/api/stop_child_session":
                ok, msg = ctx.stop_child_session_fn()
                bg_status = self._build_background_status()
                if ok:
                    self._send_json(
                        HTTPStatus.OK,
                        {"ok": True, "message": msg, "status": bg_status},
                    )
                else:
                    self._send_json(
                        HTTPStatus.CONFLICT,
                        {"ok": False, "error": msg, "status": bg_status},
                    )
                return

            if path == "/api/update/check":
                status = ctx.updater.check_for_update()
                self._send_json(HTTPStatus.OK, status)
                return

            if path == "/api/update/apply":
                ok, msg = ctx.updater.apply_update()
                status = ctx.updater.get_status()
                if ok:
                    self._send_json(
                        HTTPStatus.OK,
                        {"ok": True, "message": msg, "status": status},
                    )
                else:
                    self._send_json(
                        HTTPStatus.CONFLICT,
                        {"ok": False, "error": msg, "status": status},
                    )
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"error": f"Unknown endpoint: {path}"})

    return CpMacroRequestHandler


class WebServer:
    """Managed ThreadingHTTPServer for CPMacro."""

    def __init__(
        self,
        config_manager: ConfigManager,
        engine: MacroEngine,
        input_driver: InputDriver,
        host: str = "127.0.0.1",
        port: int = 8765,
        static_dir: Path | None = None,
        capture_fn: Callable[[int], tuple[np.ndarray | None, str]] = capture_window_bgr,
        list_windows_fn: Callable[[], list[dict[str, Any]]] = list_roblox_windows,
        background_status_fn: Callable[[], dict[str, Any]] = get_child_session_status,
        launch_child_session_fn: Callable[[int, int], tuple[bool, str]] | None = None,
        stop_child_session_fn: Callable[[], tuple[bool, str]] = stop_seamless_background_mode,
        verify_bg_auth_fn: Callable[[str, str | None], tuple[bool, str, str]] | None = None,
        has_saved_auth_fn: Callable[[], tuple[bool, str]] | None = None,
        bg_ipc_dir: Path | None = None,
        bg_auth_path: Path | None = None,
        updater: AutoUpdater | None = None,
        auto_check_updates_on_start: bool = True,
        shutdown_event: threading.Event | None = None,
    ) -> None:
        resolved_ipc_dir = Path(bg_ipc_dir) if bg_ipc_dir is not None else get_bg_ipc_dir()
        resolved_auth_path = Path(bg_auth_path) if bg_auth_path is not None else get_bg_auth_path()

        self.shutdown_event = shutdown_event if shutdown_event is not None else threading.Event()
        self._auto_check_updates_on_start = bool(auto_check_updates_on_start)
        self._ctx = _AppContext(
            config_manager=config_manager,
            engine=engine,
            input_driver=input_driver,
            static_dir=static_dir or get_static_dir(),
            capture_fn=capture_fn,
            list_windows_fn=list_windows_fn,
            background_status_fn=background_status_fn,
            launch_child_session_fn=launch_child_session_fn,
            stop_child_session_fn=stop_child_session_fn,
            verify_bg_auth_fn=verify_bg_auth_fn
            or (lambda pwd, usr: verify_and_save_password(pwd, usr, auth_path=resolved_auth_path)),
            has_saved_auth_fn=has_saved_auth_fn
            or (lambda: has_saved_credentials(auth_path=resolved_auth_path)),
            bg_ipc_dir=resolved_ipc_dir,
            bg_auth_path=resolved_auth_path,
            updater=updater,
            shutdown_event=self.shutdown_event,
        )
        handler_cls = _make_handler(self._ctx)
        self._httpd = ThreadingHTTPServer((host, port), handler_cls)
        self._httpd.daemon_threads = True
        self.host = host
        self.port = int(self._httpd.server_address[1])
        self._thread: threading.Thread | None = None

    @property
    def url(self) -> str:
        return f"http://{self.host}:{self.port}"

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._thread = threading.Thread(
            target=self._httpd.serve_forever,
            name="CpMacroWebServer",
            daemon=True,
        )
        self._thread.start()
        if (
            self._auto_check_updates_on_start
            and self._ctx.config_manager.get().get("auto_check_updates", True)
        ):
            self._ctx.updater.start_background_check(delay_sec=2.0)

    def serve_forever(self) -> None:
        self._httpd.serve_forever()

    def should_auto_exit(self, grace_sec: float = 3.5) -> bool:
        return self._ctx.should_auto_exit(grace_sec=grace_sec)

    def is_updating(self) -> bool:
        return self._ctx.is_updating()

    def shutdown(self) -> None:
        self.shutdown_event.set()
        self._httpd.shutdown()
        self._httpd.server_close()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=1.5)
        self._ctx.optimizer.close()
