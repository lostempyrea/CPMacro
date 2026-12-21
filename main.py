"""Entrypoint for CPMacro (Instant Rage Potion Crafter for Sol's RNG)."""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser

from cpmacro.bg_worker import (
    is_bg_worker_active,
    read_session_lease,
    run_bg_worker,
    send_worker_command,
)
from cpmacro.child_session import (
    disable_background_worker_task,
    stop_seamless_background_mode,
)
from cpmacro.config_manager import ConfigManager
from cpmacro.discord_notifier import DiscordNotifier
from cpmacro.fps_sync import sync_roblox_fps_cap
from cpmacro.input_driver import GlobalHotkeyPoller, InputDriver
from cpmacro.macro_engine import MacroEngine
from cpmacro.web_server import WebServer
from cpmacro.window_capture import enable_dpi_awareness


def _open_app_browser(url: str) -> None:
    """Open Edge or Chrome in --app mode when available, falling back to default browser."""
    candidates = [
        shutil.which("msedge"),
        shutil.which("chrome"),
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        os.path.join(os.environ.get("LOCALAPPDATA", ""), r"Google\Chrome\Application\chrome.exe"),
    ]
    for exe in candidates:
        if exe and Path(exe).is_file():
            try:
                subprocess.Popen(
                    [exe, f"--app={url}", "--window-size=1180,820"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                return
            except OSError:
                continue
    webbrowser.open(url)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="CPMacro - Instant Rage Potion Crafter")
    parser.add_argument("--port", type=int, default=8765, help="WebUI HTTP port (default: 8765)")
    parser.add_argument("--no-browser", action="store_true", help="Do not launch browser on startup")
    parser.add_argument(
        "--bg-worker",
        action="store_true",
        help="Run headless macro worker inside Windows Child Session",
    )
    return parser.parse_args(argv)


def _is_cpmacro_running(port: int, timeout: float = 0.5) -> bool:
    """Return True if an existing CPMacro WebUI instance responds 200 on /api/status."""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/status", timeout=timeout) as resp:
            return resp.status == 200
    except Exception:
        return False


def main(argv: list[str] | None = None) -> int:
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")

    args = parse_args(argv)
    if args.bg_worker:
        return run_bg_worker()

    if _is_cpmacro_running(args.port):
        if not args.no_browser:
            _open_app_browser(f"http://127.0.0.1:{args.port}")
        return 0

    dpi_mode = enable_dpi_awareness()

    config_manager = ConfigManager()
    try:
        sync_roblox_fps_cap(config_manager.get())
    except Exception:
        pass
    input_driver = InputDriver(config_getter=config_manager.get)
    discord = DiscordNotifier(
        webhook_getter=lambda: config_manager.get().get("discord_webhook_url", "")
    )
    engine = MacroEngine(
        config_manager=config_manager,
        input_driver=input_driver,
        discord_notifier=discord,
    )

    def _on_f1_toggle() -> None:
        if is_bg_worker_active():
            send_worker_command("toggle")
        else:
            engine.toggle_start_pause()

    def _on_f3_stop() -> None:
        if is_bg_worker_active():
            send_worker_command("stop")
        else:
            engine.stop()

    hotkeys = GlobalHotkeyPoller(
        on_toggle=_on_f1_toggle,
        on_emergency_stop=_on_f3_stop,
    )
    shutdown_event = threading.Event()
    try:
        web = WebServer(
            config_manager=config_manager,
            engine=engine,
            input_driver=input_driver,
            host="127.0.0.1",
            port=args.port,
            shutdown_event=shutdown_event,
        )
        web.start()
    except OSError:
        if _is_cpmacro_running(args.port, timeout=1.5):
            if not args.no_browser:
                _open_app_browser(f"http://127.0.0.1:{args.port}")
            engine.shutdown()
            discord.stop()
            return 0
        engine.shutdown()
        discord.stop()
        raise

    hotkeys.start()

    def _on_signal(_signum: int, _frame: object) -> None:
        shutdown_event.set()

    for _sig_name in ("SIGINT", "SIGTERM", "SIGBREAK"):
        _sig = getattr(signal, _sig_name, None)
        if _sig is not None:
            try:
                signal.signal(_sig, _on_signal)
            except (ValueError, OSError):
                pass

    print("=" * 60)
    print("  CPMacro - Instant Rage Potion Crafter (Sol's RNG)")
    print(f"  DPI Awareness : {dpi_mode}")
    print(f"  WebUI URL     : {web.url}")
    print("  Hotkeys       : F1 = Start/Pause | F3 = Emergency Stop")
    print("=" * 60)

    if not args.no_browser:
        _open_app_browser(web.url)

    try:
        while not shutdown_event.wait(1.0):
            if not args.no_browser and web.should_auto_exit(grace_sec=3.5):
                break
    except KeyboardInterrupt:
        print("\n[CPMacro] Shutting down...")
    finally:
        shutdown_event.set()
        if not web.is_updating():
            try:
                if read_session_lease() is not None or is_bg_worker_active():
                    stop_seamless_background_mode()
            except Exception:
                pass
            try:
                disable_background_worker_task()
            except Exception:
                pass
        hotkeys.stop()
        engine.shutdown()
        discord.stop()
        web.shutdown()

    return 0


if __name__ == "__main__":
    sys.exit(main())
