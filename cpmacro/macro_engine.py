"""MacroEngine state machine for Instant Rage Potion crafting, scheduled purge, and fail-closed recovery."""

from __future__ import annotations

import inspect
from pathlib import Path
import threading
import time
from typing import Any, Callable

import numpy as np

from cpmacro.aura_filter import AuraFilterController
from cpmacro.cauldron_probe import probe_standing_at_cauldron
from cpmacro.config_manager import ConfigManager, get_purge_slot_coord
from cpmacro.input_driver import InputDriver, VK_ESCAPE, VK_F, VK_RETURN, VK_SPACE
from cpmacro.mmacro_join import (
    PLAY_PRESSES,
    PLAY_SETTLE_MS,
    SKIP_EVERY_SEC,
    SKIP_LOADING_MAX_SEC,
    skip_loading_click_if_due,
    wait_came_back,
)
from cpmacro.pathing import walk_spawn_to_stella_cauldron
from cpmacro.potions import PotionCrafter, get_potion_recipe
from cpmacro.screen_classifier import (
    ScreenClassification,
    ScreenState,
    ScreenStateDebouncer,
    classify_screen,
)
from cpmacro import vision_detector
from cpmacro.window_capture import capture_window_bgr


class MacroState:
    STOPPED = "STOPPED"
    PAUSED = "PAUSED"
    CAULDRON_SPAM = "CAULDRON_SPAM"
    SCHEDULED_PURGE = "SCHEDULED_PURGE"
    EMERGENCY_FULL_HANDLER = "EMERGENCY_FULL_HANDLER"
    RARE_AURA_PAUSED = "RARE_AURA_PAUSED"
    JOIN_AND_PLAY = "JOIN_AND_PLAY"
    WALK_TO_CAULDRON = "WALK_TO_CAULDRON"
    DISCONNECT_RECOVERY = "DISCONNECT_RECOVERY"
    OUT_OF_POTION_CLEANUP = "OUT_OF_POTION_CLEANUP"
    OUT_OF_POTIONS = "OUT_OF_POTIONS"


_ACTIVE_STATES = frozenset(
    {
        MacroState.CAULDRON_SPAM,
        MacroState.SCHEDULED_PURGE,
        MacroState.EMERGENCY_FULL_HANDLER,
        MacroState.JOIN_AND_PLAY,
        MacroState.WALK_TO_CAULDRON,
        MacroState.DISCONNECT_RECOVERY,
        MacroState.OUT_OF_POTION_CLEANUP,
    }
)


CaptureFn = Callable[[int], tuple[np.ndarray | None, str]]


class MacroEngine:
    """Thread-safe daemon state machine automating Rage Potion crafting in Sol's RNG."""

    def __init__(
        self,
        config_manager: ConfigManager,
        input_driver: InputDriver,
        discord_notifier: Any,
        capture_fn: CaptureFn = capture_window_bgr,
        vision: Any = vision_detector,
        clock_fn: Callable[[], float] = time.monotonic,
        reconnect_fn: Callable[[], bool] | None = None,
        log_watcher: Any = None,
    ) -> None:
        self._config_manager = config_manager
        self._input = input_driver
        self._discord = discord_notifier
        self._capture = capture_fn
        self._vision = vision
        self._clock = clock_fn
        self._reconnect_fn = reconnect_fn
        self._log_watcher = log_watcher

        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._wake_event = threading.Event()

        self._state = MacroState.STOPPED
        self._attached_hwnd: int | None = None
        self._window_status = "DETACHED"
        self._last_error = ""
        self._crafts_triggered = 0
        self._purged_rage_count = 0
        self._reconnect_count = 0
        self._walk_count = 0
        self._started_ts: float | None = None
        self._last_purge_ts: float = self._clock()
        self._last_storage_full_check_ts: float = self._clock()
        self._last_anti_afk_ts: float = self._clock()
        self._last_disconnect_check_ts: float = 0.0
        self._cauldron_verified_on_start = False
        self._force_walk_after_join = False
        self._force_relaunch_on_recovery = False
        self._wait_initial_attach: bool = False
        self._just_joined_spawn = False
        self._pending_purge = False
        self._emergency_return_state: str | None = None
        self._last_frame_shape: tuple[int, int] | None = None
        self._walk_retries_used: int = 0
        self._last_frame_sig: bytes | None = None
        self._last_frame_change_ts: float = self._clock()
        self._freeze_elapsed_sec: float = 0.0
        self._consecutive_inactive_crafts: int = 0
        self._reopen_fail_streak: int = 0
        self._consecutive_loop_errors: int = 0
        self._disconnect_relaunch_cycles: int = 0
        self._last_reopen_failure: str = ""
        self._aura_filter_configured_this_session: bool = False
        self._pending_aura_filter: bool = False
        self._out_of_base_potion_name: str = ""
        self._pause_is_manual: bool = False
        self._auto_retry_at: float | None = None
        self._screen_state: str = ScreenState.UNKNOWN
        self._screen_reason: str = ""
        self._midrun_debouncer = ScreenStateDebouncer(required_frames=2)
        self._join_debouncer = ScreenStateDebouncer(required_frames=2)

        active_potion_id = "rage_potion"
        try:
            active_potion_id = str((config_manager.get() or {}).get("active_potion", "rage_potion"))
        except Exception:
            pass
        self._crafter = PotionCrafter(
            get_potion_recipe(active_potion_id),
            clock_fn=lambda: self._clock(),
            click_coord_fn=lambda h, k, c: self._click_coord(h, k, c),
            type_text_fn=lambda h, text, c: self._input.type_text(
                h, text, stop_event=self._stop_event, config=c
            ),
            capture_checked_fn=lambda h: self._capture_checked(h),
            sleep_ms_fn=lambda ms: self._sleep_ms(ms),
            is_active_fn=lambda: self._is_active(),
            check_popup_fn=lambda _f, _c: False,
            reopen_cauldron_fn=lambda h, c: self._reopen_cauldron(h, c),
            verify_or_rewalk_fn=lambda h, c: self._verify_or_rewalk_cauldron(h, c),
            on_craft_triggered_fn=self._on_potion_craft_triggered,
            on_pause_fn=lambda msg: self._set_state(MacroState.PAUSED, msg),
            on_out_of_base_potion_fn=self._on_out_of_base_potion,
            vision=self._vision,
            stop_event=self._stop_event,
        )

        self._thread = threading.Thread(target=self._run_loop, name="MacroEngine", daemon=True)
        self._thread.start()

    def _on_out_of_base_potion(self, base_name: str) -> None:
        with self._lock:
            self._out_of_base_potion_name = str(base_name or "Speed Potion")
            resolved_name = self._out_of_base_potion_name
        self._set_state(
            MacroState.OUT_OF_POTION_CLEANUP,
            f"Đã hết {resolved_name} — đang chuyển Skip và dọn túi.",
        )

    def _on_potion_craft_triggered(self, craft_active: bool, cfg: dict[str, Any]) -> None:
        if not craft_active:
            return
        notify_needed = False
        crafts = 0
        with self._lock:
            self._consecutive_inactive_crafts = 0
            self._crafts_triggered += 1
            crafts = self._crafts_triggered
            every_n = int(cfg.get("notify_every_n_crafts", 10))
            if every_n > 0 and crafts % every_n == 0:
                notify_needed = True
        if notify_needed:
            self._discord.send_status(
                "CPMacro Tiến Độ Chế Tạo",
                f"Đã kích hoạt chế tạo **{crafts}** {self._crafter.recipe.display_name} (Đã dọn: {self._purged_rage_count}).",
                color=0x10B981,
            )

    def attach_window(self, hwnd: int | None) -> None:
        with self._lock:
            self._attached_hwnd = int(hwnd) if hwnd else None
            self._window_status = "ATTACHED" if self._attached_hwnd else "DETACHED"
            self._last_error = ""

    def _release_movement_keys(self, hwnd: int | None) -> None:
        release_fn = getattr(self._input, "release_movement_keys", None)
        if callable(release_fn):
            release_fn(hwnd, self._config_manager.get())

    def _reset_freeze_watchdog(self, now: float | None = None) -> None:
        self._last_frame_sig = None
        self._freeze_elapsed_sec = 0.0
        self._last_frame_change_ts = self._clock() if now is None else now

    def _log_join_trace(self, msg: str) -> None:
        """Append a compact timestamped diagnostic line to logs/join_trace.log (<=100 KB)."""
        try:
            user_path = getattr(self._config_manager, "user_path", None)
            if not user_path:
                return
            log_path = Path(user_path).parent.parent / "logs" / "join_trace.log"
            log_path.parent.mkdir(parents=True, exist_ok=True)
            if log_path.exists() and log_path.stat().st_size > 102_400:
                log_path.write_text("", encoding="utf-8")
            ts = time.strftime("%Y-%m-%d %H:%M:%S")
            with log_path.open("a", encoding="utf-8") as fh:
                fh.write(f"[{ts}] {msg}\n")
        except Exception:
            pass

    def start(self) -> bool:
        with self._lock:
            now = self._clock()
            cfg = self._config_manager.get()
            afk = cfg.get("afk_automation", {})
            was_stopped = self._state in (MacroState.STOPPED, MacroState.OUT_OF_POTIONS)
            if was_stopped:
                self._out_of_base_potion_name = ""
                if hasattr(self._crafter, "reset_timers"):
                    self._crafter.reset_timers()
            self._pause_is_manual = False
            self._auto_retry_at = None
            self._just_joined_spawn = False
            self._force_relaunch_on_recovery = False
            self._wait_initial_attach = False
            self._emergency_return_state = None
            self._midrun_debouncer.reset()

            if not self._attached_hwnd:
                if (
                    self._reconnect_fn is not None
                    and afk.get("smart_start_detect", True)
                    and afk.get("auto_reconnect", True)
                ):
                    if was_stopped:
                        self._started_ts = now
                        self._last_purge_ts = now
                        self._last_storage_full_check_ts = now
                        self._last_anti_afk_ts = now
                        self._pending_purge = False
                        self._walk_retries_used = 0
                    elif self._started_ts is None:
                        self._started_ts = now
                    self._force_walk_after_join = True
                    self._cauldron_verified_on_start = False
                    self._consecutive_inactive_crafts = 0
                    self._reopen_fail_streak = 0
                    self._consecutive_loop_errors = 0
                    self._disconnect_relaunch_cycles = 0
                    self._pending_aura_filter = False
                    if was_stopped:
                        self._aura_filter_configured_this_session = False
                    self._reset_freeze_watchdog(now)
                    self._last_error = ""
                    self._state = MacroState.DISCONNECT_RECOVERY
                    self._wake_event.set()
                    return True
                self._last_error = "Chưa gắn cửa sổ Roblox (HWND)"
                return False

            hwnd = self._attached_hwnd
            if was_stopped:
                self._started_ts = now
                self._last_purge_ts = now
                self._last_storage_full_check_ts = now
                self._last_anti_afk_ts = now
                self._pending_purge = False
                self._cauldron_verified_on_start = False
                self._walk_retries_used = 0
            elif self._started_ts is None:
                self._started_ts = now
            self._consecutive_inactive_crafts = 0
            self._reopen_fail_streak = 0
            self._consecutive_loop_errors = 0
            self._disconnect_relaunch_cycles = 0
            self._pending_aura_filter = False
            self._aura_filter_configured_this_session = False
            self._reset_freeze_watchdog(now)
            self._last_error = ""
            if was_stopped:
                if afk.get("auto_walk_to_cauldron", False):
                    self._state = MacroState.JOIN_AND_PLAY
                elif (
                    afk.get("smart_start_detect", True)
                    and hasattr(self._vision, "detect_cauldron_ui_open")
                    and hasattr(self._vision, "find_play_button_mmacro")
                ):
                    frame, cap_status = self._capture(hwnd)
                    has_play_mmacro = (
                        frame is not None
                        and self._vision.find_play_button_mmacro(frame, cfg) is not None
                    )
                    has_play_legacy = (
                        frame is not None
                        and hasattr(self._vision, "detect_play_button")
                        and bool(self._vision.detect_play_button(frame, cfg))
                    )
                    if cap_status != "OK" or frame is None or has_play_mmacro or has_play_legacy:
                        self._force_walk_after_join = True
                        self._state = MacroState.JOIN_AND_PLAY
                    else:
                        probe = probe_standing_at_cauldron(
                            hwnd,
                            cfg,
                            capture_fn=self._capture,
                            vision=self._vision,
                            initial_frame=frame,
                            allow_press_f=False,
                        )
                        if probe.at_cauldron:
                            self._cauldron_verified_on_start = probe.modal_open
                            self._state = MacroState.CAULDRON_SPAM
                        else:
                            self._state = MacroState.WALK_TO_CAULDRON
                else:
                    self._state = MacroState.CAULDRON_SPAM
            else:
                self._state = MacroState.CAULDRON_SPAM
            self._wake_event.set()
            return True

    def start_full_afk(self) -> bool:
        with self._lock:
            if not self._attached_hwnd and self._reconnect_fn is None:
                self._last_error = "Chưa gắn cửa sổ Roblox (HWND)"
                return False
            now = self._clock()
            was_stopped = self._state in (MacroState.STOPPED, MacroState.OUT_OF_POTIONS)
            if was_stopped:
                self._out_of_base_potion_name = ""
                if hasattr(self._crafter, "reset_timers"):
                    self._crafter.reset_timers()
            self._pause_is_manual = False
            self._auto_retry_at = None
            if was_stopped:
                self._started_ts = now
                self._last_purge_ts = now
                self._last_storage_full_check_ts = now
                self._last_anti_afk_ts = now
                self._pending_purge = False
                self._walk_retries_used = 0
            elif self._started_ts is None:
                self._started_ts = now
            self._consecutive_inactive_crafts = 0
            self._reopen_fail_streak = 0
            self._consecutive_loop_errors = 0
            self._disconnect_relaunch_cycles = 0
            self._pending_aura_filter = False
            self._aura_filter_configured_this_session = False
            self._reset_freeze_watchdog(now)
            self._cauldron_verified_on_start = False
            self._force_walk_after_join = True
            self._force_relaunch_on_recovery = False
            self._wait_initial_attach = not bool(self._attached_hwnd)
            self._just_joined_spawn = False
            self._emergency_return_state = None
            self._midrun_debouncer.reset()
            self._last_error = ""
            self._state = (
                MacroState.JOIN_AND_PLAY
                if self._attached_hwnd
                else MacroState.DISCONNECT_RECOVERY
            )
            self._wake_event.set()
            return True

    def pause(self) -> None:
        with self._lock:
            hwnd = self._attached_hwnd
            self._pause_is_manual = True
            self._auto_retry_at = None
            if self._state not in (MacroState.STOPPED, MacroState.RARE_AURA_PAUSED):
                self._state = MacroState.PAUSED
            self._consecutive_inactive_crafts = 0
            self._reset_freeze_watchdog()
            self._midrun_debouncer.reset()
            self._wake_event.set()
        self._release_movement_keys(hwnd)

    def toggle_start_pause(self) -> str:
        with self._lock:
            if self._state in _ACTIVE_STATES:
                self.pause()
            else:
                self.start()
            self._wake_event.set()
            return self._state

    def stop(self) -> None:
        with self._lock:
            hwnd = self._attached_hwnd
            self._state = MacroState.STOPPED
            self._pause_is_manual = False
            self._auto_retry_at = None
            self._pending_purge = False
            self._force_walk_after_join = False
            self._force_relaunch_on_recovery = False
            self._wait_initial_attach = False
            self._just_joined_spawn = False
            self._emergency_return_state = None
            self._started_ts = None
            self._consecutive_inactive_crafts = 0
            self._reopen_fail_streak = 0
            self._consecutive_loop_errors = 0
            self._disconnect_relaunch_cycles = 0
            self._aura_filter_configured_this_session = False
            self._pending_aura_filter = False
            self._reset_freeze_watchdog()
            self._midrun_debouncer.reset()
            self._wake_event.set()
        self._release_movement_keys(hwnd)

    def trigger_walk_to_cauldron_now(self) -> bool:
        with self._lock:
            if not self._attached_hwnd:
                self._last_error = "Chưa gắn cửa sổ Roblox (HWND)"
                return False
            if self._started_ts is None:
                self._started_ts = self._clock()
            self._last_error = ""
            self._state = MacroState.WALK_TO_CAULDRON
            self._wake_event.set()
            return True

    def trigger_purge_now(self) -> bool:
        with self._lock:
            if not self._attached_hwnd:
                self._last_error = "Chưa gắn cửa sổ Roblox (HWND)"
                return False
            self._pending_purge = True
            if self._state in (MacroState.STOPPED, MacroState.PAUSED):
                if self._started_ts is None:
                    self._started_ts = self._clock()
                self._state = MacroState.SCHEDULED_PURGE
            self._wake_event.set()
            return True

    def trigger_configure_aura_filter_now(self) -> bool:
        with self._lock:
            if not self._attached_hwnd:
                self._last_error = "Chưa gắn cửa sổ Roblox (HWND)"
                return False
            if self._state == MacroState.RARE_AURA_PAUSED:
                self._last_error = "Đang tạm dừng do Aura hiếm — không tự chỉnh Aura Filter."
                return False
            self._pending_aura_filter = True
            self._wake_event.set()
            return True

    def shutdown(self) -> None:
        self.stop()
        self._stop_event.set()
        self._wake_event.set()
        if self._thread.is_alive():
            self._thread.join(timeout=2.0)

    def get_status(self) -> dict[str, Any]:
        with self._lock:
            cfg = self._config_manager.get()
            now = self._clock()
            uptime = (now - self._started_ts) if self._started_ts is not None else 0.0
            purge_interval_sec = float(cfg.get("purge_interval_minutes", 3.0)) * 60.0
            next_purge = max(0.0, purge_interval_sec - (now - self._last_purge_ts))
            return {
                "state": self._state,
                "screen_state": self._screen_state,
                "attached_hwnd": self._attached_hwnd,
                "window_status": self._window_status,
                "last_error": self._last_error,
                "crafts_triggered": self._crafts_triggered,
                "purged_rage_count": self._purged_rage_count,
                "reconnect_count": self._reconnect_count,
                "walk_count": self._walk_count,
                "eco_capture_mode": bool(cfg.get("eco_capture_mode", True)),
                "uptime_sec": round(uptime, 1),
                "next_purge_in_sec": round(next_purge, 1),
                "input_mode": cfg.get("input_mode", "background"),
                "enable_scheduled_purge": bool(cfg.get("enable_scheduled_purge", True)),
                "frame_size": list(self._last_frame_shape) if self._last_frame_shape else None,
                "walk_retries_used": self._walk_retries_used,
                "freeze_elapsed_sec": round(self._freeze_elapsed_sec, 1),
                "auto_retry_in_sec": (
                    round(max(0.0, self._auto_retry_at - now), 1)
                    if (
                        self._state == MacroState.PAUSED
                        and not self._pause_is_manual
                        and self._auto_retry_at is not None
                    )
                    else 0.0
                ),
            }

    def _get_state(self) -> str:
        with self._lock:
            return self._state

    def _set_state(self, new_state: str, error: str | None = None) -> None:
        with self._lock:
            old_state = self._state
            if old_state == MacroState.CAULDRON_SPAM and new_state != MacroState.CAULDRON_SPAM:
                self._consecutive_inactive_crafts = 0
                self._reset_freeze_watchdog()
            if old_state == MacroState.JOIN_AND_PLAY and new_state == MacroState.WALK_TO_CAULDRON:
                self._just_joined_spawn = True
            if new_state != old_state:
                self._midrun_debouncer.reset()
            self._state = new_state
            if new_state == MacroState.PAUSED and not self._pause_is_manual:
                try:
                    retry_sec = float(
                        (self._config_manager.get() or {})
                        .get("afk_automation", {})
                        .get("auto_retry_after_pause_sec", 10.0)
                    )
                except Exception:
                    retry_sec = 10.0
                self._auto_retry_at = (self._clock() + retry_sec) if retry_sec > 0.0 else None
            elif new_state != MacroState.PAUSED:
                self._pause_is_manual = False
                self._auto_retry_at = None
            if error is not None:
                self._last_error = error

    def _enter_disconnect_recovery(self, reason: str, *, force_relaunch: bool = False) -> None:
        with self._lock:
            self._force_relaunch_on_recovery = bool(force_relaunch)
        self._set_state(MacroState.DISCONNECT_RECOVERY, reason)

    def _check_equip_skip_popup_and_enter(
        self,
        frame: np.ndarray | None,
        cfg: dict[str, Any],
        return_state: str,
    ) -> bool:
        if (
            frame is not None
            and hasattr(self._vision, "detect_equip_skip_popup")
            and self._vision.detect_equip_skip_popup(frame, cfg)
        ):
            with self._lock:
                self._emergency_return_state = return_state
            self._set_state(MacroState.EMERGENCY_FULL_HANDLER)
            return True
        return False

    def _classify_frame(
        self,
        frame: np.ndarray | None,
        cfg: dict[str, Any],
        include_cauldron: bool = True,
        include_daily_rewards: bool = True,
    ) -> ScreenClassification:
        t_dir = getattr(self._config_manager, "templates_dir", None)
        cls = classify_screen(
            frame,
            cfg,
            vision=self._vision,
            templates_dir=t_dir,
            include_cauldron=include_cauldron,
            include_daily_rewards=include_daily_rewards,
        )
        with self._lock:
            self._screen_state = cls.state
            self._screen_reason = cls.reason
        return cls

    def _dismiss_stray_ui(
        self, hwnd: int, cfg: dict[str, Any], screen_state: str
    ) -> bool:
        coords = cfg.get("coords", {}) if isinstance(cfg, dict) else {}
        if screen_state == ScreenState.DAILY_REWARDS:
            pt = coords.get("daily_rewards_close_btn") or [0.7344, 0.3593]
            self._click_norm_pair(hwnd, float(pt[0]), float(pt[1]), cfg)
            return bool(self._sleep_ms(350))
        if screen_state == ScreenState.STORAGE_OPEN:
            pt = coords.get("storage_close_btn") or [0.7359, 0.2759]
            self._click_norm_pair(hwnd, float(pt[0]), float(pt[1]), cfg)
            return bool(self._sleep_ms(300))
        if screen_state == ScreenState.COLLECTION_OPEN:
            pt = coords.get("exit_collection_btn") or [0.2008, 0.1181]
            self._click_norm_pair(hwnd, float(pt[0]), float(pt[1]), cfg)
            return bool(self._sleep_ms(300))
        return False

    def _is_active(self) -> bool:
        with self._lock:
            return self._state in _ACTIVE_STATES

    def _sleep_ms(self, ms: float) -> bool:
        """Interruptible sleep in milliseconds; returns False if stopped/paused/shutting down."""
        sec = max(0.0, float(ms) / 1000.0)
        if sec == 0:
            return not self._stop_event.is_set() and self._is_active()
        deadline = self._clock() + sec
        while not self._stop_event.is_set():
            if not self._is_active():
                return False
            remaining = deadline - self._clock()
            if remaining <= 0:
                return True
            self._wake_event.wait(min(1.0, remaining))
            self._wake_event.clear()
        return False

    def _click_coord(self, hwnd: int, coord_key: str, cfg: dict[str, Any]) -> bool:
        rx, ry = cfg["coords"][coord_key]
        w, h = self._last_frame_shape if self._last_frame_shape else (None, None)
        return self._input.click_norm(
            hwnd, rx, ry, width=w, height=h, stop_event=self._stop_event, config=cfg
        )

    def _click_norm_pair(self, hwnd: int, rx: float, ry: float, cfg: dict[str, Any]) -> bool:
        w, h = self._last_frame_shape if self._last_frame_shape else (None, None)
        return self._input.click_norm(
            hwnd, rx, ry, width=w, height=h, stop_event=self._stop_event, config=cfg
        )

    def _capture_checked(self, hwnd: int) -> tuple[np.ndarray | None, str]:
        frame, status = self._capture(hwnd)
        if status == "WINDOW_MINIMIZED":
            for _ in range(2):
                if self._is_active():
                    if not self._sleep_ms(300):
                        break
                else:
                    if self._stop_event.is_set():
                        break
                    time.sleep(0.3)
                frame, status = self._capture(hwnd)
                if status != "WINDOW_MINIMIZED":
                    break
        with self._lock:
            self._window_status = status
            if frame is not None and frame.size > 0:
                h, w = frame.shape[:2]
                self._last_frame_shape = (w, h)
        if status == "WINDOW_MINIMIZED":
            self._set_state(
                MacroState.PAUSED,
                "Cửa sổ Roblox đang bị thu nhỏ (WINDOW_MINIMIZED). Vui lòng khôi phục cửa sổ!",
            )
        elif status == "INVALID_HWND":
            cfg = self._config_manager.get()
            if (
                cfg.get("afk_automation", {}).get("auto_reconnect", True)
                and self._reconnect_fn is not None
            ):
                self._enter_disconnect_recovery(
                    "Cửa sổ Roblox không còn tồn tại (INVALID_HWND) — đang thử kết nối lại.",
                    force_relaunch=True,
                )
            else:
                self._set_state(
                    MacroState.STOPPED,
                    "Cửa sổ Roblox không còn tồn tại (INVALID_HWND).",
                )
        return frame, status

    def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            with self._lock:
                state = self._state
                hwnd = self._attached_hwnd
                pending_af = self._pending_aura_filter
                if pending_af and state != MacroState.RARE_AURA_PAUSED:
                    self._pending_aura_filter = False

            if pending_af and state != MacroState.RARE_AURA_PAUSED and hwnd:
                cfg = self._config_manager.get()
                cfg["_templates_dir"] = str(self._config_manager.templates_dir)
                try:
                    was_cauldron = False
                    if state == MacroState.CAULDRON_SPAM and hasattr(self._vision, "detect_cauldron_ui_open"):
                        chk_f, chk_s = self._capture(hwnd)
                        if chk_s == "OK" and chk_f is not None and self._vision.detect_cauldron_ui_open(chk_f, cfg):
                            was_cauldron = True
                            self._close_cauldron_all(hwnd, cfg)
                    self._configure_aura_filter_keep(hwnd, cfg)
                    if was_cauldron and self._is_active():
                        self._reopen_cauldron(hwnd, cfg)
                except Exception:
                    pass
                continue

            if state in (
                MacroState.STOPPED,
                MacroState.PAUSED,
                MacroState.RARE_AURA_PAUSED,
                MacroState.OUT_OF_POTIONS,
            ):
                should_auto_retry = False
                with self._lock:
                    if (
                        state == MacroState.PAUSED
                        and not self._pause_is_manual
                        and self._auto_retry_at is not None
                        and self._clock() >= self._auto_retry_at
                        and (self._attached_hwnd or self._reconnect_fn is not None)
                    ):
                        self._auto_retry_at = None
                        self._consecutive_loop_errors = 0
                        self._reopen_fail_streak = 0
                        self._walk_retries_used = 0
                        should_auto_retry = True
                if should_auto_retry:
                    self.start_full_afk()
                    continue
                self._wake_event.wait(1.0)
                self._wake_event.clear()
                continue

            if not hwnd and state != MacroState.DISCONNECT_RECOVERY:
                self._set_state(MacroState.STOPPED, "Chưa gắn cửa sổ Roblox")
                continue

            cfg = self._config_manager.get()
            cfg["_templates_dir"] = str(self._config_manager.templates_dir)

            try:
                if state == MacroState.CAULDRON_SPAM:
                    self._step_cauldron_spam(hwnd, cfg)  # type: ignore[arg-type]
                elif state == MacroState.SCHEDULED_PURGE:
                    self._step_scheduled_purge(hwnd, cfg)  # type: ignore[arg-type]
                elif state == MacroState.EMERGENCY_FULL_HANDLER:
                    self._step_emergency_full_handler(hwnd, cfg)  # type: ignore[arg-type]
                elif state == MacroState.JOIN_AND_PLAY:
                    self._step_join_and_play(hwnd, cfg)  # type: ignore[arg-type]
                elif state == MacroState.WALK_TO_CAULDRON:
                    self._step_walk_to_cauldron(hwnd, cfg)  # type: ignore[arg-type]
                elif state == MacroState.DISCONNECT_RECOVERY:
                    self._step_disconnect_recovery(hwnd, cfg)
                elif state == MacroState.OUT_OF_POTION_CLEANUP:
                    self._step_out_of_potion_cleanup(hwnd, cfg)  # type: ignore[arg-type]
                with self._lock:
                    self._consecutive_loop_errors = 0
            except Exception as exc:
                with self._lock:
                    self._consecutive_loop_errors += 1
                    err_count = self._consecutive_loop_errors
                if err_count <= 3:
                    backoff_ms = 1000 * (2 ** (err_count - 1))
                    with self._lock:
                        self._last_error = f"Lỗi tạm thời MacroEngine ({err_count}/3): {exc}"
                    self._sleep_ms(backoff_ms)
                    continue
                if cfg.get("afk_automation", {}).get("auto_reconnect", True) and self._reconnect_fn is not None:
                    with self._lock:
                        self._consecutive_loop_errors = 0
                    self._enter_disconnect_recovery(
                        f"Lỗi MacroEngine liên tiếp ({exc}) — đang thử kết nối lại.",
                        force_relaunch=True,
                    )
                else:
                    self._set_state(MacroState.PAUSED, f"Lỗi nội bộ MacroEngine: {exc}")

    def _step_join_and_play(self, hwnd: int, cfg: dict[str, Any]) -> None:
        self._join_debouncer.reset()
        afk = cfg.get("afk_automation", {})
        if self._log_watcher is not None and afk.get("use_roblox_log_watcher", True):
            try:
                self._log_watcher.poll()
            except Exception:
                pass

        if afk.get("auto_click_play", True):
            find_play_mmacro = getattr(self._vision, "find_play_button_mmacro", None)
            has_detect_play = hasattr(self._vision, "detect_play_button")
            has_hud_detect = hasattr(self._vision, "detect_in_game_hud") or hasattr(
                self._vision, "detect_left_hud_menu"
            )
            join_timeout_sec = float(afk.get("join_timeout_sec", 180.0))
            since_ts = self._clock()
            play_clicks = 0
            clicked_play_at: float | None = None
            clicked_visible_play = False
            last_skip_ts = 0.0
            last_play_try_ts = 0.0
            play_settle_ms = max(PLAY_SETTLE_MS, 2500)
            joined_ok = False
            last_in_menu = False
            hud_streak = 0
            last_trace_ts = 0.0
            fg_check_fn = getattr(self._input, "is_foreground", None)
            self._log_join_trace(
                f"enter JOIN_AND_PLAY hwnd={hwnd} auto_click_play={afk.get('auto_click_play', True)} "
                f"timeout={join_timeout_sec} skip_loading={afk.get('skip_loading_clicks', False)}"
            )

            while self._is_active() and (self._clock() - since_ts) < join_timeout_sec:
                if self._get_state() != MacroState.JOIN_AND_PLAY:
                    return

                # Refresh live config each iteration so WebUI toggles (skip_loading_clicks, etc.) apply immediately
                try:
                    live_cfg = self._config_manager.get()
                    if isinstance(live_cfg, dict):
                        if "_templates_dir" in cfg and "_templates_dir" not in live_cfg:
                            live_cfg["_templates_dir"] = cfg["_templates_dir"]
                        cfg = live_cfg
                        afk = cfg.get("afk_automation", {})
                except Exception:
                    pass

                # 1. Poll Roblox log watcher if enabled
                in_menu_from_log = False
                if self._log_watcher is not None and afk.get("use_roblox_log_watcher", True):
                    try:
                        poll_res = self._log_watcher.poll() or {}
                    except Exception:
                        poll_res = {}
                    if isinstance(poll_res, dict):
                        if poll_res.get("lost") and (self._clock() - since_ts) >= 5.0:
                            self._log_join_trace("exit reason=disconnect_recovery detail=lost_log")
                            self._enter_disconnect_recovery(
                                "Mất kết nối trong lúc đang vào game.",
                                force_relaunch=True,
                            )
                            return
                        in_menu_from_log = bool(
                            poll_res.get("in_menu") and not poll_res.get("lost")
                        )
                last_in_menu = in_menu_from_log

                # 2. Capture frame
                frame, status = self._capture_checked(hwnd)
                if status != "OK" or frame is None:
                    hud_streak = 0
                    self._join_debouncer.reset()
                    if not self._is_active() or self._get_state() != MacroState.JOIN_AND_PLAY:
                        return
                    if not self._sleep_ms(500):
                        return
                    continue

                cls = self._classify_frame(
                    frame,
                    cfg,
                    include_daily_rewards=(clicked_play_at is None),
                )

                # 3. Check Invalid Link / Disconnect dialogs
                if cls.state == ScreenState.INVALID_LINK:
                    self._log_join_trace("exit reason=disconnect_recovery detail=invalid_link")
                    self._enter_disconnect_recovery(
                        "Phát hiện hộp thoại Invalid Link trên Roblox — đang thử kết nối lại.",
                        force_relaunch=True,
                    )
                    return

                if cls.state == ScreenState.DISCONNECTED:
                    self._log_join_trace("exit reason=disconnect_recovery detail=disconnect_dialog")
                    self._enter_disconnect_recovery(
                        "Phát hiện màn hình mất kết nối.",
                        force_relaunch=False,
                    )
                    return

                # 3b. Check [Storage Full] or Equip/Delete popup immediately -> Emergency handler
                with self._lock:
                    join_emergency_return = (
                        MacroState.WALK_TO_CAULDRON
                        if (self._force_walk_after_join or afk.get("auto_walk_to_cauldron", False))
                        else MacroState.CAULDRON_SPAM
                    )
                if cls.state in (
                    ScreenState.STORAGE_FULL_WARNING,
                    ScreenState.POPUP_EQUIP_DELETE,
                ):
                    with self._lock:
                        self._emergency_return_state = join_emergency_return
                    self._set_state(MacroState.EMERGENCY_FULL_HANDLER)
                    return

                # 4. Check Play button via classify_screen result (mmacro or detect_play_button)
                play_visible = False
                if cls.state == ScreenState.MAIN_MENU:
                    play_visible = True
                    hud_streak = 0
                    self._join_debouncer.reset()
                    if cls.play_point is not None:
                        rx, ry = cls.play_point
                        if play_clicks < PLAY_PRESSES:
                            click_ok = self._click_norm_pair(hwnd, float(rx), float(ry), cfg)
                            play_clicks += 1
                            clicked_play_at = self._clock()
                            clicked_visible_play = True
                            fg_ok = fg_check_fn(hwnd) if callable(fg_check_fn) else None
                            self._log_join_trace(
                                f"play_click source=mmacro n={play_clicks} rx={float(rx):.4f} "
                                f"ry={float(ry):.4f} click_ok={click_ok} fg_ok={fg_ok}"
                            )
                            if not self._sleep_ms(play_settle_ms):
                                return
                            continue
                        elif (self._clock() - since_ts) >= 30.0 and afk.get("auto_reconnect", True) and self._reconnect_fn is not None:
                            self._log_join_trace("exit reason=disconnect_recovery detail=play_unresponsive")
                            self._enter_disconnect_recovery(
                                "Nút Play không phản hồi sau nhiều lần bấm — đang thử kết nối lại.",
                                force_relaunch=True,
                            )
                            return
                    else:
                        if play_clicks < PLAY_PRESSES:
                            click_ok = False
                            if cfg.get("coords", {}).get("play_btn") is not None:
                                click_ok = self._click_coord(hwnd, "play_btn", cfg)
                            play_clicks += 1
                            clicked_play_at = self._clock()
                            clicked_visible_play = True
                            fg_ok = fg_check_fn(hwnd) if callable(fg_check_fn) else None
                            self._log_join_trace(
                                f"play_click source=detect_play n={play_clicks} click_ok={click_ok} fg_ok={fg_ok}"
                            )
                            if not self._sleep_ms(play_settle_ms):
                                return
                            continue
                        elif (self._clock() - since_ts) >= 30.0 and afk.get("auto_reconnect", True) and self._reconnect_fn is not None:
                            self._log_join_trace("exit reason=disconnect_recovery detail=play_unresponsive")
                            self._enter_disconnect_recovery(
                                "Nút Play không phản hồi sau nhiều lần bấm — đang thử kết nối lại.",
                                force_relaunch=True,
                            )
                            return

                # 5. If Play is NOT visible
                if not play_visible:
                    now_ts = self._clock()
                    if not in_menu_from_log:
                        confirmed = self._join_debouncer.update(cls.state)
                        if (
                            confirmed in (ScreenState.CAULDRON_MODAL, ScreenState.CAULDRON_UI)
                            and cls.state != ScreenState.LOADING_SCREEN
                        ):
                            modal_ok = (cls.state == ScreenState.CAULDRON_MODAL) or (
                                hasattr(self._vision, "detect_cauldron_modal_open")
                                and bool(self._vision.detect_cauldron_modal_open(frame, cfg))
                            )
                            with self._lock:
                                self._force_walk_after_join = False
                                self._cauldron_verified_on_start = bool(modal_ok)
                            self._log_join_trace(
                                f"exit reason=cauldron_detected state={confirmed}"
                            )
                            self._set_state(MacroState.CAULDRON_SPAM)
                            return
                        if confirmed in (
                            ScreenState.STORAGE_OPEN,
                            ScreenState.COLLECTION_OPEN,
                            ScreenState.DAILY_REWARDS,
                        ):
                            self._dismiss_stray_ui(hwnd, cfg, confirmed)
                            self._join_debouncer.reset()
                            continue
                    else:
                        self._join_debouncer.reset()

                    hud_active = bool(has_hud_detect and cls.state == ScreenState.IN_GAME_HUD)
                    if not hud_active:
                        hud_streak = 0
                        if (now_ts - last_trace_ts) >= 5.0:
                            last_trace_ts = now_ts
                            self._log_join_trace(
                                f"wait play_visible=False hud_active=False hud_streak=0 "
                                f"in_menu={in_menu_from_log} play_clicks={play_clicks}"
                            )
                    else:
                        hud_streak += 1
                        self._log_join_trace(
                            f"hud_check hud_active=True hud_streak={hud_streak} in_menu={in_menu_from_log}"
                        )
                    if in_menu_from_log and not hud_active:
                        if last_play_try_ts <= 0.0 or (now_ts - last_play_try_ts) >= 5.0:
                            if cfg.get("coords", {}).get("play_btn") is not None:
                                click_ok = self._click_coord(hwnd, "play_btn", cfg)
                            else:
                                click_ok = self._click_norm_pair(hwnd, 0.138, 0.9255, cfg)
                            play_clicks += 1
                            clicked_play_at = now_ts
                            last_play_try_ts = now_ts
                            fg_ok = fg_check_fn(hwnd) if callable(fg_check_fn) else None
                            self._log_join_trace(
                                f"play_click source=log_menu n={play_clicks} click_ok={click_ok} fg_ok={fg_ok}"
                            )
                            if not self._sleep_ms(play_settle_ms):
                                return
                            continue
                        if not self._sleep_ms(500):
                            return
                        continue
                    if hud_active and has_hud_detect and hud_streak < 2:
                        if not self._sleep_ms(350):
                            return
                        continue
                    if clicked_play_at is not None:
                        if hud_active:
                            joined_ok = True
                            break
                        if clicked_visible_play or not has_hud_detect:
                            if not self._sleep_ms(1500):
                                return
                            chk_frame, chk_status = self._capture_checked(hwnd)
                            if chk_status != "OK" or chk_frame is None:
                                if not self._is_active() or self._get_state() != MacroState.JOIN_AND_PLAY:
                                    return
                                continue
                            if (
                                (callable(find_play_mmacro) and find_play_mmacro(chk_frame, cfg) is not None)
                                or (
                                    not callable(find_play_mmacro)
                                    and has_detect_play
                                    and self._vision.detect_play_button(chk_frame, cfg)
                                )
                            ):
                                continue
                            if (
                                hasattr(self._vision, "detect_invalid_link_dialog")
                                and self._vision.detect_invalid_link_dialog(chk_frame, cfg)
                            ):
                                self._log_join_trace("exit reason=disconnect_recovery detail=chk_invalid_link")
                                self._enter_disconnect_recovery(
                                    "Phát hiện hộp thoại Invalid Link trên Roblox — đang thử kết nối lại.",
                                    force_relaunch=True,
                                )
                                return
                            if self._log_watcher is not None and afk.get("use_roblox_log_watcher", True):
                                try:
                                    chk_poll = self._log_watcher.poll() or {}
                                except Exception:
                                    chk_poll = {}
                                if isinstance(chk_poll, dict):
                                    if chk_poll.get("lost") and (self._clock() - since_ts) >= 5.0:
                                        self._log_join_trace("exit reason=disconnect_recovery detail=chk_lost_log")
                                        self._enter_disconnect_recovery(
                                            "Mất kết nối trong lúc đang vào game.",
                                            force_relaunch=True,
                                        )
                                        return
                                    in_menu_from_log = bool(
                                        chk_poll.get("in_menu") and not chk_poll.get("lost")
                                    )
                                    last_in_menu = in_menu_from_log
                            if in_menu_from_log:
                                chk_hud = bool(
                                    has_hud_detect
                                    and self._classify_frame(chk_frame, cfg).state
                                    == ScreenState.IN_GAME_HUD
                                )
                                if not chk_hud:
                                    continue
                            joined_ok = True
                            break
                    if not has_hud_detect:
                        joined_ok = True
                        break
                    if hud_active:
                        joined_ok = True
                        break

                # 6. Otherwise (loading screen / Play not rendered yet)
                if afk.get("skip_loading_clicks", False):
                    now_skip_ts = self._clock()
                    prev_play_try_ts = last_play_try_ts
                    clicked_skip, last_skip_ts, last_play_try_ts = skip_loading_click_if_due(
                        hwnd,
                        self._input,
                        frame,
                        self._vision,
                        self._log_watcher,
                        since_ts,
                        last_skip_ts,
                        last_play_try_ts,
                        cfg,
                        self._stop_event,
                        clock_fn=self._clock,
                    )
                    clicked_skip_btn = (
                        clicked_skip
                        and last_play_try_ts == prev_play_try_ts
                        and not in_menu_from_log
                        and not getattr(self._log_watcher, "in_menu", False)
                    )
                    tpl_skip_due = (
                        cls.state == ScreenState.LOADING_SCREEN
                        and cls.has_skip_text
                        and not in_menu_from_log
                        and not getattr(self._log_watcher, "in_menu", False)
                        and (now_skip_ts - since_ts) <= SKIP_LOADING_MAX_SEC
                        and (now_skip_ts - last_skip_ts) >= SKIP_EVERY_SEC
                    )
                    if clicked_skip_btn or tpl_skip_due:
                        if not self._is_active() or self._get_state() != MacroState.JOIN_AND_PLAY:
                            return
                        skip_pt = cfg.get("coords", {}).get("skip_loading_btn") or [0.5, 0.752]
                        self._click_norm_pair(hwnd, float(skip_pt[0]), float(skip_pt[1]), cfg)
                        if tpl_skip_due and not clicked_skip_btn:
                            last_skip_ts = now_skip_ts
                if not self._sleep_ms(500):
                    return

            if not self._is_active() or self._get_state() != MacroState.JOIN_AND_PLAY:
                return

            if joined_ok:
                self._log_join_trace(
                    f"exit reason=joined_ok play_clicks={play_clicks} hud_streak={hud_streak} "
                    f"elapsed={self._clock() - since_ts:.1f}s"
                )

            if (
                not joined_ok
                and (self._clock() - since_ts) >= join_timeout_sec
                and (clicked_play_at is None or last_in_menu)
                and has_hud_detect
            ):
                if afk.get("auto_reconnect", True) and self._reconnect_fn is not None:
                    self._log_join_trace(
                        f"exit reason=disconnect_recovery detail=join_timeout elapsed={self._clock() - since_ts:.1f}s"
                    )
                    self._enter_disconnect_recovery(
                        "Hết thời gian chờ vào game (join_timeout_sec) — đang thử kết nối lại.",
                        force_relaunch=True,
                    )
                else:
                    self._log_join_trace(
                        f"exit reason=timeout elapsed={self._clock() - since_ts:.1f}s last_in_menu={last_in_menu}"
                    )
                    self._set_state(
                        MacroState.PAUSED,
                        "Hết thời gian chờ vào game (join_timeout_sec).",
                    )
                return

        if not self._is_active() or self._get_state() != MacroState.JOIN_AND_PLAY:
            return

        with self._lock:
            join_emergency_return = (
                MacroState.WALK_TO_CAULDRON
                if (self._force_walk_after_join or afk.get("auto_walk_to_cauldron", False))
                else MacroState.CAULDRON_SPAM
            )

        checked_post_join_popup = False
        clicked_post_join_ui = False

        if hasattr(self._vision, "detect_daily_rewards_popup") or hasattr(
            self._vision, "detect_equip_skip_popup"
        ):
            frame, status = self._capture_checked(hwnd)
            if status != "OK" or frame is None:
                self._sleep_ms(200)
                return
            if self._check_equip_skip_popup_and_enter(frame, cfg, join_emergency_return):
                return
            checked_post_join_popup = True
            if (
                hasattr(self._vision, "detect_daily_rewards_popup")
                and self._vision.detect_daily_rewards_popup(frame, cfg) is True
            ):
                if cfg.get("coords", {}).get("daily_rewards_close_btn") is not None:
                    self._click_coord(hwnd, "daily_rewards_close_btn", cfg)
                else:
                    self._click_norm_pair(hwnd, 0.7344, 0.3593, cfg)
                clicked_post_join_ui = True
                if not self._sleep_ms(450):
                    return

        if not self._is_active() or self._get_state() != MacroState.JOIN_AND_PLAY:
            return

        if afk.get("auto_enable_auto_roll", True) and hasattr(self._vision, "is_auto_roll_enabled"):
            frame, status = self._capture_checked(hwnd)
            if status != "OK" or frame is None:
                self._sleep_ms(200)
                return
            if self._check_equip_skip_popup_and_enter(frame, cfg, join_emergency_return):
                return
            checked_post_join_popup = True
            if self._vision.is_auto_roll_enabled(frame, cfg) is False:
                self._click_coord(hwnd, "auto_roll_btn", cfg)
                clicked_post_join_ui = True
                if not self._sleep_ms(300):
                    return

        if not self._is_active() or self._get_state() != MacroState.JOIN_AND_PLAY:
            return

        with self._lock:
            need_af = (
                bool(afk.get("auto_configure_aura_filter", True))
                and not self._aura_filter_configured_this_session
            )
            if need_af:
                self._aura_filter_configured_this_session = True
        if need_af:
            self._configure_aura_filter_keep(hwnd, cfg)
            if not self._is_active() or self._get_state() != MacroState.JOIN_AND_PLAY:
                return
            clicked_post_join_ui = True

        if hasattr(self._vision, "detect_equip_skip_popup") and (
            not checked_post_join_popup or clicked_post_join_ui
        ):
            post_frame, post_status = self._capture_checked(hwnd)
            if not self._is_active() or self._get_state() != MacroState.JOIN_AND_PLAY:
                return
            if (
                post_status == "OK"
                and self._check_equip_skip_popup_and_enter(post_frame, cfg, join_emergency_return)
            ):
                return

        with self._lock:
            should_walk = bool(
                self._force_walk_after_join or afk.get("auto_walk_to_cauldron", False)
            )
            if should_walk:
                self._force_walk_after_join = False
                next_state = MacroState.WALK_TO_CAULDRON
            else:
                next_state = MacroState.CAULDRON_SPAM
        self._set_state(next_state)

    def _step_walk_to_cauldron(self, hwnd: int, cfg: dict[str, Any]) -> None:
        afk = cfg.get("afk_automation", {})
        max_retries = max(1, int(afk.get("walk_max_retries", 3)))
        verify_cauldron = bool(afk.get("verify_cauldron_after_walk", True))
        has_detect_ui = hasattr(self._vision, "detect_cauldron_ui_open")

        with self._lock:
            just_joined = self._just_joined_spawn
            self._just_joined_spawn = False

        if just_joined:
            if not self._sleep_ms(2500):
                return

        if hasattr(self._vision, "detect_daily_rewards_popup"):
            pre_frame, pre_status = self._capture_checked(hwnd)
            if not self._is_active():
                return
            if pre_status == "OK" and self._check_equip_skip_popup_and_enter(
                pre_frame, cfg, MacroState.WALK_TO_CAULDRON
            ):
                return
            if (
                pre_status == "OK"
                and pre_frame is not None
                and self._vision.detect_daily_rewards_popup(pre_frame, cfg)
            ):
                dr_rx, dr_ry = cfg.get("coords", {}).get(
                    "daily_rewards_close_btn", [0.7344, 0.3593]
                )
                self._click_norm_pair(hwnd, float(dr_rx), float(dr_ry), cfg)
                if not self._sleep_ms(400):
                    return

        if hasattr(self._vision, "detect_equip_skip_popup"):
            pop_frame, pop_status = self._capture_checked(hwnd)
            if not self._is_active():
                return
            if pop_status == "OK" and self._check_equip_skip_popup_and_enter(
                pop_frame, cfg, MacroState.WALK_TO_CAULDRON
            ):
                return

        for attempt in range(max_retries):
            if not self._is_active():
                return
            pre_frame, pre_status = self._capture_checked(hwnd)
            if not self._is_active():
                return
            if pre_status == "OK" and pre_frame is not None:
                cls = self._classify_frame(pre_frame, cfg, include_cauldron=False)
                if cls.state == ScreenState.INVALID_LINK:
                    self._midrun_debouncer.reset()
                    self._enter_disconnect_recovery(
                        "Phát hiện hộp thoại Invalid Link trên Roblox — đang thử kết nối lại.",
                        force_relaunch=True,
                    )
                    return
                if cls.state == ScreenState.DISCONNECTED:
                    self._midrun_debouncer.reset()
                    self._enter_disconnect_recovery(
                        "Phát hiện màn hình mất kết nối.",
                        force_relaunch=False,
                    )
                    return
                if cls.state in (
                    ScreenState.STORAGE_FULL_WARNING,
                    ScreenState.POPUP_EQUIP_DELETE,
                ):
                    with self._lock:
                        self._emergency_return_state = MacroState.WALK_TO_CAULDRON
                    self._set_state(MacroState.EMERGENCY_FULL_HANDLER)
                    return
                if cls.state == ScreenState.LOADING_SCREEN:
                    self._midrun_debouncer.reset()
                    if not self._sleep_ms(350):
                        return
                    continue

                cand_state = cls.state
                if (
                    (not just_joined or attempt > 0)
                    and cls.state
                    not in (
                        ScreenState.MAIN_MENU,
                        ScreenState.STORAGE_OPEN,
                        ScreenState.COLLECTION_OPEN,
                        ScreenState.DAILY_REWARDS,
                    )
                ):
                    if (
                        hasattr(self._vision, "detect_cauldron_modal_open")
                        and self._vision.detect_cauldron_modal_open(pre_frame, cfg)
                    ):
                        cand_state = ScreenState.CAULDRON_MODAL
                        with self._lock:
                            self._screen_state = ScreenState.CAULDRON_MODAL
                            self._screen_reason = "cauldron_modal"
                    elif (
                        hasattr(self._vision, "detect_cauldron_ui_open")
                        and self._vision.detect_cauldron_ui_open(pre_frame, cfg)
                    ):
                        cand_state = ScreenState.CAULDRON_UI
                        with self._lock:
                            self._screen_state = ScreenState.CAULDRON_UI
                            self._screen_reason = "cauldron_ui"

                if cand_state in (
                    ScreenState.MAIN_MENU,
                    ScreenState.CAULDRON_MODAL,
                    ScreenState.CAULDRON_UI,
                    ScreenState.STORAGE_OPEN,
                    ScreenState.COLLECTION_OPEN,
                    ScreenState.DAILY_REWARDS,
                ):
                    confirmed = self._midrun_debouncer.update(cand_state)
                    if confirmed is None:
                        if not self._sleep_ms(300):
                            return
                        chk_frame, chk_status = self._capture_checked(hwnd)
                        if not self._is_active():
                            return
                        if chk_status == "OK" and chk_frame is not None:
                            chk_cls = self._classify_frame(
                                chk_frame, cfg, include_cauldron=False
                            )
                            if chk_cls.state == ScreenState.INVALID_LINK:
                                self._midrun_debouncer.reset()
                                self._enter_disconnect_recovery(
                                    "Phát hiện hộp thoại Invalid Link trên Roblox — đang thử kết nối lại.",
                                    force_relaunch=True,
                                )
                                return
                            if chk_cls.state == ScreenState.DISCONNECTED:
                                self._midrun_debouncer.reset()
                                self._enter_disconnect_recovery(
                                    "Phát hiện màn hình mất kết nối.",
                                    force_relaunch=False,
                                )
                                return
                            if chk_cls.state in (
                                ScreenState.STORAGE_FULL_WARNING,
                                ScreenState.POPUP_EQUIP_DELETE,
                            ):
                                with self._lock:
                                    self._emergency_return_state = (
                                        MacroState.WALK_TO_CAULDRON
                                    )
                                self._set_state(MacroState.EMERGENCY_FULL_HANDLER)
                                return
                            chk_cand = chk_cls.state
                            if (
                                (not just_joined or attempt > 0)
                                and chk_cls.state
                                not in (
                                    ScreenState.MAIN_MENU,
                                    ScreenState.STORAGE_OPEN,
                                    ScreenState.COLLECTION_OPEN,
                                    ScreenState.DAILY_REWARDS,
                                )
                            ):
                                if (
                                    hasattr(self._vision, "detect_cauldron_modal_open")
                                    and self._vision.detect_cauldron_modal_open(
                                        chk_frame, cfg
                                    )
                                ):
                                    chk_cand = ScreenState.CAULDRON_MODAL
                                    with self._lock:
                                        self._screen_state = ScreenState.CAULDRON_MODAL
                                        self._screen_reason = "cauldron_modal"
                                elif (
                                    hasattr(self._vision, "detect_cauldron_ui_open")
                                    and self._vision.detect_cauldron_ui_open(
                                        chk_frame, cfg
                                    )
                                ):
                                    chk_cand = ScreenState.CAULDRON_UI
                                    with self._lock:
                                        self._screen_state = ScreenState.CAULDRON_UI
                                        self._screen_reason = "cauldron_ui"
                            confirmed = self._midrun_debouncer.update(chk_cand)
                    if confirmed == ScreenState.MAIN_MENU:
                        self._midrun_debouncer.reset()
                        with self._lock:
                            self._force_walk_after_join = True
                        self._set_state(MacroState.JOIN_AND_PLAY)
                        return
                    if confirmed in (ScreenState.CAULDRON_MODAL, ScreenState.CAULDRON_UI):
                        self._midrun_debouncer.reset()
                        with self._lock:
                            self._cauldron_verified_on_start = (
                                confirmed == ScreenState.CAULDRON_MODAL
                            )
                        self._set_state(MacroState.CAULDRON_SPAM)
                        return
                    if confirmed in (
                        ScreenState.STORAGE_OPEN,
                        ScreenState.COLLECTION_OPEN,
                        ScreenState.DAILY_REWARDS,
                    ):
                        self._dismiss_stray_ui(hwnd, cfg, confirmed)
                        self._midrun_debouncer.reset()
                else:
                    self._midrun_debouncer.update(cand_state)
                if (
                    attempt == 0
                    and not just_joined
                    and cls.state
                    not in (
                        ScreenState.MAIN_MENU,
                        ScreenState.LOADING_SCREEN,
                        ScreenState.DISCONNECTED,
                        ScreenState.INVALID_LINK,
                        ScreenState.STORAGE_FULL_WARNING,
                        ScreenState.POPUP_EQUIP_DELETE,
                    )
                    and callable(getattr(self._input, "press_key", None))
                ):
                    probe = probe_standing_at_cauldron(
                        hwnd,
                        cfg,
                        capture_fn=self._capture_checked,
                        vision=self._vision,
                        press_key_fn=lambda h, vk: self._input.press_key(
                            h, vk, stop_event=self._stop_event, config=cfg
                        ),
                        sleep_ms_fn=self._sleep_ms,
                        initial_frame=pre_frame,
                        allow_press_f=True,
                        is_active_fn=self._is_active,
                        classify_fn=self._classify_frame,
                    )
                    if probe.at_cauldron:
                        self._midrun_debouncer.reset()
                        with self._lock:
                            self._cauldron_verified_on_start = probe.modal_open
                        self._set_state(MacroState.CAULDRON_SPAM)
                        return
            if attempt == 0:
                walk_cfg = (
                    {**cfg, "afk_automation": {**afk, "reset_before_walk": False}}
                    if just_joined
                    else cfg
                )
            else:
                walk_cfg = {**cfg, "afk_automation": {**afk, "reset_before_walk": True}}
            walked = walk_spawn_to_stella_cauldron(
                hwnd,
                self._input,
                self._sleep_ms,
                self._is_active,
                self._stop_event,
                walk_cfg,
                capture_fn=self._capture_checked,
                vision=self._vision,
            )
            if not self._is_active():
                return
            if hasattr(self._vision, "detect_equip_skip_popup"):
                after_frame, after_status = self._capture_checked(hwnd)
                if not self._is_active():
                    return
                if after_status == "OK" and self._check_equip_skip_popup_and_enter(
                    after_frame,
                    cfg,
                    MacroState.CAULDRON_SPAM if walked else MacroState.WALK_TO_CAULDRON,
                ):
                    return
            if not walked:
                with self._lock:
                    self._walk_retries_used = attempt + 1
                continue

            reopened = self._reopen_cauldron(hwnd, cfg)
            if not self._is_active():
                return

            if verify_cauldron and has_detect_ui:
                if reopened:
                    with self._lock:
                        self._walk_retries_used = attempt
                        self._walk_count += 1
                        self._cauldron_verified_on_start = True
                        self._reopen_fail_streak = 0
                    self._set_state(MacroState.CAULDRON_SPAM)
                    return

                frame, status = self._capture_checked(hwnd)
                if not self._is_active():
                    return
                if status == "OK" and self._check_equip_skip_popup_and_enter(
                    frame, cfg, MacroState.CAULDRON_SPAM
                ):
                    return
                if (
                    status == "OK"
                    and frame is not None
                    and self._vision.detect_cauldron_ui_open(frame, cfg)
                ):
                    click_delay = float(cfg.get("click_delay_ms", 65))
                    for _retry in range(2):
                        if self._last_reopen_failure == "modal_not_open":
                            self._click_coord(hwnd, "cauldron_open_recipe_btn", cfg)
                            if not self._sleep_ms(max(click_delay, 450)):
                                return
                            chk_f, chk_s = self._capture_checked(hwnd)
                            if not self._is_active():
                                return
                            if chk_s == "OK" and self._check_equip_skip_popup_and_enter(
                                chk_f, cfg, MacroState.CAULDRON_SPAM
                            ):
                                return
                            if (
                                chk_s == "OK"
                                and chk_f is not None
                                and hasattr(self._vision, "detect_cauldron_modal_open")
                                and self._vision.detect_cauldron_modal_open(chk_f, cfg)
                            ):
                                reopened = True
                                break
                            reopened = self._reopen_cauldron(hwnd, cfg)
                        else:
                            self._close_cauldron_all(hwnd, cfg)
                            if not self._sleep_ms(250):
                                return
                            reopened = self._reopen_cauldron(hwnd, cfg)
                        if not self._is_active():
                            return
                        if reopened:
                            break
                    if reopened:
                        with self._lock:
                            self._walk_retries_used = attempt
                            self._walk_count += 1
                            self._cauldron_verified_on_start = True
                            self._reopen_fail_streak = 0
                        self._set_state(MacroState.CAULDRON_SPAM)
                        return

                with self._lock:
                    self._walk_retries_used = attempt + 1
            else:
                with self._lock:
                    self._walk_retries_used = attempt
                    self._walk_count += 1
                    self._cauldron_verified_on_start = True
                    self._reopen_fail_streak = 0
                self._set_state(MacroState.CAULDRON_SPAM)
                return

        if afk.get("auto_reconnect", True) and self._reconnect_fn is not None:
            self._discord.send_status(
                "CPMacro Đi Bộ Thất Bại",
                f"Không phát hiện giao diện Vạc Stella sau {max_retries} lần thử đi bộ. Đang thử kết nối lại...",
                color=0xF59E0B,
            )
            self._enter_disconnect_recovery(
                f"Đi tới Vạc thất bại sau {max_retries} lần thử — đang kết nối lại.",
                force_relaunch=True,
            )
        else:
            reason = f" ({self._last_reopen_failure})" if self._last_reopen_failure else ""
            msg = f"Đi tới Vạc thất bại sau {max_retries} lần thử{reason}. Đã tạm dừng!"
            self._set_state(MacroState.PAUSED, msg)
            self._discord.send_status(
                "CPMacro Đi Bộ Thất Bại",
                msg,
                color=0xF59E0B,
            )

    def _step_disconnect_recovery(self, hwnd: int | None, cfg: dict[str, Any]) -> None:
        afk = cfg.get("afk_automation", {})
        if not afk.get("auto_reconnect", True):
            self._set_state(MacroState.PAUSED, "Mất kết nối Roblox (auto_reconnect đã tắt).")
            return

        with self._lock:
            self._force_walk_after_join = True
            force_relaunch = self._force_relaunch_on_recovery
            self._force_relaunch_on_recovery = False
            wait_initial = self._wait_initial_attach
            self._wait_initial_attach = False

        if wait_initial:
            for _ in range(40):
                with self._lock:
                    cur_hwnd = self._attached_hwnd
                if cur_hwnd:
                    chk_frame, chk_status = self._capture(cur_hwnd)
                    if chk_status == "OK" and chk_frame is not None:
                        with self._lock:
                            self._window_status = chk_status
                            self._disconnect_relaunch_cycles = 0
                            self._consecutive_inactive_crafts = 0
                            self._reopen_fail_streak = 0
                            self._consecutive_loop_errors = 0
                            self._aura_filter_configured_this_session = False
                            self._emergency_return_state = None
                            if chk_frame.size > 0:
                                h, w = chk_frame.shape[:2]
                                self._last_frame_shape = (w, h)
                        self._set_state(MacroState.JOIN_AND_PLAY, "")
                        return
                if not self._sleep_ms(500):
                    return
                if not self._is_active() or self._get_state() != MacroState.DISCONNECT_RECOVERY:
                    return

        if str(cfg.get("private_server_link", "") or "").strip() and self._reconnect_fn is not None:
            force_relaunch = True

        pre_status = ""
        if hwnd and not force_relaunch:
            pre_frame, pre_status = self._capture(hwnd)
            has_dialog_det = hasattr(self._vision, "detect_disconnect_dialog")
            had_dialog = bool(
                has_dialog_det
                and pre_frame is not None
                and self._vision.detect_disconnect_dialog(pre_frame, cfg)
            )
            if had_dialog or not has_dialog_det:
                if cfg.get("coords", {}).get("disconnect_reconnect_btn") is not None:
                    self._click_coord(hwnd, "disconnect_reconnect_btn", cfg)
                if not self._sleep_ms(2000):
                    return
                frame, status = self._capture(hwnd)
                has_dialog = bool(
                    has_dialog_det
                    and frame is not None
                    and self._vision.detect_disconnect_dialog(frame, cfg)
                )
                if status == "OK" and not has_dialog:
                    with self._lock:
                        self._window_status = status
                        self._reconnect_count += 1
                        self._disconnect_relaunch_cycles = 0
                        self._aura_filter_configured_this_session = False
                        self._emergency_return_state = None
                    self._set_state(MacroState.JOIN_AND_PLAY, "")
                    return

        grace_sec = float(afk.get("rejoin_grace_sec", 5.0))
        if (
            not force_relaunch
            and pre_status == "OK"
            and self._log_watcher is not None
            and grace_sec > 0
            and hwnd
        ):
            if wait_came_back(
                self._log_watcher,
                grace_sec,
                self._sleep_ms,
                self._is_active,
                self._stop_event,
                clock_fn=self._clock,
            ):
                with self._lock:
                    self._reconnect_count += 1
                    self._disconnect_relaunch_cycles = 0
                    self._aura_filter_configured_this_session = False
                    self._emergency_return_state = None
                self._set_state(MacroState.JOIN_AND_PLAY, "")
                return

        if self._reconnect_fn is None:
            self._set_state(
                MacroState.PAUSED,
                "Mất kết nối Roblox và không có hàm tự kết nối lại.",
            )
            return

        self._reconnect_fn()
        if self._log_watcher is not None:
            try:
                self._log_watcher.reset(seek_to_end=False)
            except Exception:
                pass
        with self._lock:
            self._reconnect_count += 1

        for _ in range(180):
            if not self._sleep_ms(500):
                return
            with self._lock:
                cur_hwnd = self._attached_hwnd
            if cur_hwnd:
                chk_frame, chk_status = self._capture(cur_hwnd)
                if chk_status == "OK" and chk_frame is not None:
                    with self._lock:
                        self._window_status = chk_status
                        self._disconnect_relaunch_cycles = 0
                        self._aura_filter_configured_this_session = False
                        self._emergency_return_state = None
                        if chk_frame.size > 0:
                            h, w = chk_frame.shape[:2]
                            self._last_frame_shape = (w, h)
                    self._set_state(MacroState.JOIN_AND_PLAY, "")
                    self._discord.send_status(
                        "CPMacro Tự Kết Nối Lại",
                        "Đã tự động khởi chạy lại Roblox và khôi phục phiên treo máy.",
                        color=0x3B82F6,
                    )
                    return

        with self._lock:
            self._disconnect_relaunch_cycles += 1
            cycles = self._disconnect_relaunch_cycles
        if cycles < 3:
            with self._lock:
                self._force_relaunch_on_recovery = True
                self._last_error = f"Kết nối lại chu kỳ {cycles}/3 chưa có khung hình — đang thử lại..."
            return

        with self._lock:
            self._disconnect_relaunch_cycles = 0
        self._set_state(
            MacroState.PAUSED,
            "Hết thời gian chờ (3 chu kỳ x 90s) kết nối lại Roblox.",
        )

    def _step_cauldron_spam(self, hwnd: int, cfg: dict[str, Any]) -> None:
        frame, status = self._capture_checked(hwnd)
        if status != "OK" or frame is None:
            self._sleep_ms(200)
            return

        now = self._clock()
        afk = cfg.get("afk_automation", {})

        freeze_sec = float(afk.get("freeze_timeout_sec", 90.0))
        if freeze_sec > 0 and afk.get("auto_reconnect", True) and self._reconnect_fn is not None:
            sig = frame[::16, ::16].tobytes()
            if self._last_frame_sig is None or sig != self._last_frame_sig:
                self._last_frame_sig = sig
                self._last_frame_change_ts = now
                self._freeze_elapsed_sec = 0.0
            else:
                self._freeze_elapsed_sec = max(0.0, now - self._last_frame_change_ts)
                if self._freeze_elapsed_sec >= freeze_sec:
                    if self._check_equip_skip_popup_and_enter(frame, cfg, MacroState.CAULDRON_SPAM):
                        return
                    if (
                        hasattr(self._vision, "detect_storage_full_warning")
                        and self._vision.detect_storage_full_warning(frame, cfg)
                    ):
                        with self._lock:
                            self._emergency_return_state = MacroState.CAULDRON_SPAM
                        self._set_state(MacroState.EMERGENCY_FULL_HANDLER)
                        return
                    self._discord.send_status(
                        "CPMacro Watchdog Treo Khung Hình",
                        f"Khung hình Roblox đứng yên {int(self._freeze_elapsed_sec)}s (>= {int(freeze_sec)}s). Đang tự kết nối lại...",
                        color=0xF59E0B,
                    )
                    self._last_frame_sig = None
                    self._freeze_elapsed_sec = 0.0
                    self._enter_disconnect_recovery(
                        "Watchdog treo khung hình — đang kết nối lại.",
                        force_relaunch=True,
                    )
                    return

        if (now - self._last_disconnect_check_ts) >= 5.0:
            self._last_disconnect_check_ts = now
            auto_reconnect = bool(afk.get("auto_reconnect", True))
            if (
                auto_reconnect
                and self._log_watcher is not None
                and afk.get("use_roblox_log_watcher", True)
            ):
                try:
                    poll_res = self._log_watcher.poll()
                    if isinstance(poll_res, dict) and poll_res.get("lost") is True:
                        self._set_state(MacroState.DISCONNECT_RECOVERY)
                        return
                except Exception:
                    pass
            cls = self._classify_frame(frame, cfg, include_cauldron=False)
            if auto_reconnect:
                if cls.state == ScreenState.INVALID_LINK:
                    self._midrun_debouncer.reset()
                    self._enter_disconnect_recovery(
                        "Phát hiện hộp thoại Invalid Link trên Roblox — đang thử kết nối lại.",
                        force_relaunch=True,
                    )
                    return
                if cls.state == ScreenState.DISCONNECTED:
                    self._midrun_debouncer.reset()
                    self._enter_disconnect_recovery("", force_relaunch=False)
                    return
            confirmed = self._midrun_debouncer.update(cls.state)
            if auto_reconnect and confirmed == ScreenState.MAIN_MENU:
                self._midrun_debouncer.reset()
                with self._lock:
                    self._force_walk_after_join = True
                self._set_state(MacroState.JOIN_AND_PLAY)
                return
            if confirmed in (
                ScreenState.DAILY_REWARDS,
                ScreenState.STORAGE_OPEN,
                ScreenState.COLLECTION_OPEN,
            ):
                self._dismiss_stray_ui(hwnd, cfg, confirmed)
                self._midrun_debouncer.reset()
                return

        if not self._cauldron_verified_on_start:
            self._cauldron_verified_on_start = True
            if (
                afk.get("auto_open_cauldron_on_start", True)
                and hasattr(self._vision, "detect_cauldron_modal_open")
                and not self._vision.detect_cauldron_modal_open(frame, cfg)
            ):
                if not (
                    hasattr(self._vision, "detect_play_button")
                    and self._vision.detect_play_button(frame, cfg)
                ):
                    self._reopen_cauldron(hwnd, cfg)
                    return

        purge_interval_sec = float(cfg.get("purge_interval_minutes", 3.0)) * 60.0
        enable_purge = bool(cfg.get("enable_scheduled_purge", True))
        with self._lock:
            pending = self._pending_purge
            due_purge = enable_purge and ((now - self._last_purge_ts) >= purge_interval_sec)
        if pending or due_purge:
            with self._lock:
                self._pending_purge = False
            self._set_state(MacroState.SCHEDULED_PURGE)
            return

        if not enable_purge:
            with self._lock:
                due_storage_check = (now - self._last_storage_full_check_ts) >= purge_interval_sec
                if due_storage_check:
                    self._last_storage_full_check_ts = now
            if due_storage_check:
                if self._check_equip_skip_popup_and_enter(frame, cfg, MacroState.CAULDRON_SPAM):
                    return
                if (
                    hasattr(self._vision, "detect_storage_full_warning")
                    and self._vision.detect_storage_full_warning(frame, cfg)
                ):
                    with self._lock:
                        self._emergency_return_state = MacroState.CAULDRON_SPAM
                    self._set_state(MacroState.EMERGENCY_FULL_HANDLER)
                    return

        anti_afk_sec = float(cfg.get("anti_afk_interval_sec", 55.0))
        with self._lock:
            need_anti_afk = (now - self._last_anti_afk_ts) >= anti_afk_sec
        if need_anti_afk:
            self._input.press_key(hwnd, VK_SPACE, stop_event=self._stop_event, config=cfg)
            with self._lock:
                self._last_anti_afk_ts = self._clock()

        self._crafter.step_craft(hwnd, cfg, frame)

    def _call_inspect_storage_slot(
        self,
        frame: np.ndarray,
        cfg: dict[str, Any],
        rx: float,
        ry: float,
        target_aura: str,
    ):
        fn = self._vision.inspect_storage_slot_at
        try:
            sig = inspect.signature(fn)
            accepts_target = (
                "target_aura" in sig.parameters
                or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())
            )
        except (TypeError, ValueError):
            accepts_target = False
        if accepts_target:
            return fn(frame, cfg, rx, ry, target_aura=target_aura)
        return fn(frame, cfg, rx, ry)

    def _call_inspect_purge_slot(
        self,
        frame: np.ndarray,
        cfg: dict[str, Any],
        keep_count: int | None,
        target_aura: str,
    ):
        fn = self._vision.inspect_purge_slot
        kwargs: dict[str, Any] = {}
        try:
            sig = inspect.signature(fn)
            has_varkw = any(
                p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
            )
            if "keep_count" in sig.parameters or has_varkw:
                kwargs["keep_count"] = keep_count
            if "target_aura" in sig.parameters or has_varkw:
                kwargs["target_aura"] = target_aura
        except (TypeError, ValueError):
            pass
        return fn(frame, cfg, **kwargs)

    def _purge_excess_rage_in_storage(
        self,
        hwnd: int,
        cfg: dict[str, Any],
        *,
        keep_override: int | None = None,
        max_deletes_override: int | None = None,
        targets_override: tuple[str, ...] | None = None,
    ) -> int:
        """Open Storage once and delete excess unlocked Rage (keep N) and Diaboli (keep M)."""
        if (
            not hasattr(self._vision, "inspect_purge_slot")
            and not hasattr(self._vision, "inspect_storage_slot_at")
        ):
            return 0
        click_delay = float(cfg.get("click_delay_ms", 65))
        _w = (lambda min_ms: max(click_delay, min_ms)) if click_delay > 0 else (lambda _min_ms: 2.0)
        max_deletes = (
            int(max_deletes_override)
            if max_deletes_override is not None
            else int(cfg.get("max_deletes_per_purge", 25))
        )
        max_locked_skip = 12 if keep_override == 0 else 4
        deleted = 0
        storage_opened = False
        storage_closed = False

        self._click_coord(hwnd, "storage_open_btn", cfg)
        if not self._sleep_ms(_w(450)):
            return 0

        if hasattr(self._vision, "detect_storage_ui_open"):
            open_frame, open_status = self._capture_checked(hwnd)
            if open_status != "OK" or open_frame is None:
                return 0
            if not self._vision.detect_storage_ui_open(open_frame, cfg):
                self._click_coord(hwnd, "storage_open_btn", cfg)
                if not self._sleep_ms(_w(450)):
                    return 0
                open_frame2, open_status2 = self._capture_checked(hwnd)
                if open_status2 != "OK" or open_frame2 is None:
                    return 0
                if not self._vision.detect_storage_ui_open(open_frame2, cfg):
                    return 0
        storage_opened = True

        clear_fn = getattr(self._input, "clear_text_box", None)
        coords = cfg.get("coords", {})
        slot1_pt = coords.get("storage_slot_1")
        has_slot_check = hasattr(self._vision, "inspect_storage_slot_at") and slot1_pt is not None
        confirm_pt = coords.get("storage_confirm_btn")
        diaboli_keep = int(cfg.get("keep_diaboli_count", 3))
        if targets_override is not None:
            purge_targets: tuple[tuple[str, int | None], ...] = tuple(
                (name, int(keep_override) if keep_override is not None else None)
                for name in targets_override
            )
        elif keep_override is not None:
            ov = int(keep_override)
            purge_targets = (
                ("Rage", ov),
                ("Diaboli", ov),
            )
        else:
            purge_targets = (
                ("Rage", None),
                ("Diaboli", diaboli_keep),
            )

        try:
            for search_term, explicit_keep in purge_targets:
                if deleted >= max_deletes or not self._is_active():
                    break
                target_key = search_term.lower()
                last_slot1 = None

                for method in ("auto", "wm_char", "scancode"):
                    if not self._is_active():
                        return deleted
                    self._click_coord(hwnd, "storage_search_input", cfg)
                    if not self._sleep_ms(_w(150)):
                        return deleted
                    if callable(clear_fn):
                        clear_fn(hwnd, stop_event=self._stop_event, config=cfg)
                        if not self._sleep_ms(_w(80)):
                            return deleted
                    self._type_text_with_method(hwnd, search_term, cfg, method=method)
                    if not self._sleep_ms(_w(150)):
                        return deleted
                    self._input.press_key(hwnd, VK_RETURN, stop_event=self._stop_event, config=cfg)
                    if not self._sleep_ms(_w(450)):
                        return deleted

                    if not has_slot_check:
                        break

                    chk_frame, chk_status = self._capture_checked(hwnd)
                    if chk_status != "OK" or chk_frame is None:
                        return deleted
                    last_slot1 = self._call_inspect_storage_slot(
                        chk_frame, cfg, float(slot1_pt[0]), float(slot1_pt[1]), target_key
                    )
                    if (not last_slot1.occupied) or last_slot1.matches_rage:
                        break

                if (
                    has_slot_check
                    and last_slot1 is not None
                    and last_slot1.occupied
                    and not last_slot1.matches_rage
                ):
                    continue

                base_keep = (
                    int(cfg.get("keep_rage_count", 5))
                    if explicit_keep is None
                    else int(explicit_keep)
                )
                slot_offset = 0

                while deleted < max_deletes:
                    if not self._is_active():
                        break
                    frame, status = self._capture_checked(hwnd)
                    if status != "OK" or frame is None:
                        break

                    cur_keep = base_keep + slot_offset
                    cur_inspect_keep: int | None = (
                        None if (explicit_keep is None and slot_offset == 0) else cur_keep
                    )
                    slot_rx, slot_ry = get_purge_slot_coord(cfg, keep_count=cur_inspect_keep)
                    slot_state = self._call_inspect_purge_slot(
                        frame, cfg, cur_inspect_keep, target_key
                    )
                    if not slot_state.occupied or not slot_state.matches_rage:
                        break

                    self._click_norm_pair(hwnd, slot_rx, slot_ry, cfg)
                    if not self._sleep_ms(_w(180)):
                        break

                    sel_frame, sel_status = self._capture_checked(hwnd)
                    if sel_status != "OK" or sel_frame is None:
                        break
                    if self._vision.is_selected_aura_locked(sel_frame, cfg):
                        if slot_offset < max_locked_skip:
                            slot_offset += 1
                            continue
                        break

                    self._click_coord(hwnd, "storage_remove_btn", cfg)
                    if not self._sleep_ms(_w(180)):
                        break
                    if confirm_pt is not None:
                        self._click_coord(hwnd, "storage_confirm_btn", cfg)
                        if not self._sleep_ms(_w(220)):
                            break

                    deleted += 1
                    with self._lock:
                        self._purged_rage_count += 1

            return deleted
        finally:
            if storage_opened and not storage_closed and not self._stop_event.is_set():
                self._click_coord(hwnd, "storage_close_btn", cfg)
                if self._is_active():
                    self._sleep_ms(_w(200))

    def _close_cauldron_all(self, hwnd: int, cfg: dict[str, Any]) -> None:
        click_delay = float(cfg.get("click_delay_ms", 65))
        self._click_coord(hwnd, "modal_close_btn", cfg)
        if not self._sleep_ms(max(click_delay, 100)):
            return
        self._click_coord(hwnd, "cauldron_close_btn", cfg)
        self._sleep_ms(max(click_delay, 150))

    def _send_f_interact(self, hwnd: int, duration_ms: int, cfg: dict[str, Any]) -> None:
        if callable(getattr(self._input, "hold_key", None)):
            self._input.hold_key(hwnd, VK_F, duration_ms, stop_event=self._stop_event, config=cfg)
        else:
            self._input.press_key(hwnd, VK_F, stop_event=self._stop_event, config=cfg)

    def _type_text_with_method(
        self,
        hwnd: int,
        text: str,
        cfg: dict[str, Any],
        method: str,
    ) -> bool:
        try:
            sig = inspect.signature(self._input.type_text)
            accepts_method = (
                "method" in sig.parameters
                or any(
                    p.kind == inspect.Parameter.VAR_KEYWORD
                    for p in sig.parameters.values()
                )
            )
        except (TypeError, ValueError):
            accepts_method = False
        if accepts_method:
            return bool(
                self._input.type_text(
                    hwnd, text, stop_event=self._stop_event, config=cfg, method=method
                )
            )
        return bool(
            self._input.type_text(hwnd, text, stop_event=self._stop_event, config=cfg)
        )

    def _reopen_cauldron(self, hwnd: int, cfg: dict[str, Any]) -> bool:
        self._last_reopen_failure = ""
        click_delay = float(cfg.get("click_delay_ms", 65))
        frame = None
        status = ""
        captured = False

        has_modal_det = hasattr(self._vision, "detect_cauldron_modal_open")
        has_rage_sel = hasattr(self._vision, "detect_rage_recipe_selected")
        has_rage_row = hasattr(self._vision, "detect_rage_row_filtered")
        has_detect_ui = hasattr(self._vision, "detect_cauldron_ui_open")

        if has_modal_det:
            frame, status = self._capture_checked(hwnd)
            captured = True
            if not self._is_active():
                return False
            if (
                status == "OK"
                and frame is not None
                and self._vision.detect_cauldron_modal_open(frame, cfg)
            ):
                if has_rage_sel:
                    if self._vision.detect_rage_recipe_selected(frame, cfg):
                        return True
                    self._click_coord(hwnd, "modal_close_btn", cfg)
                    if not self._sleep_ms(max(click_delay, 150)):
                        return False
                    captured = False
                else:
                    return True

        ui_already_open = False
        if has_detect_ui:
            if not captured:
                frame, status = self._capture_checked(hwnd)
                captured = True
                if not self._is_active():
                    return False
            ui_already_open = bool(
                status == "OK"
                and frame is not None
                and self._vision.detect_cauldron_ui_open(frame, cfg)
            )

        if not ui_already_open:
            self._send_f_interact(hwnd, 120, cfg)
            if not self._sleep_ms(max(click_delay, 600)):
                return False
            if has_detect_ui:
                frame, status = self._capture_checked(hwnd)
                captured = True
                if not self._is_active():
                    return False
                ui_open_1 = bool(
                    status == "OK"
                    and frame is not None
                    and self._vision.detect_cauldron_ui_open(frame, cfg)
                )
                if not ui_open_1:
                    self._send_f_interact(hwnd, 150, cfg)
                    if not self._sleep_ms(max(click_delay, 600)):
                        return False
                    frame, status = self._capture_checked(hwnd)
                    captured = True
                    if not self._is_active():
                        return False
                    ui_open_2 = bool(
                        status == "OK"
                        and frame is not None
                        and self._vision.detect_cauldron_ui_open(frame, cfg)
                    )
                    if not ui_open_2:
                        self._last_reopen_failure = "ui_not_open"
                        return False

        if has_rage_sel and not captured:
            frame, status = self._capture_checked(hwnd)
            captured = True
            if not self._is_active():
                return False

        rage_already_selected = bool(
            has_rage_sel
            and captured
            and status == "OK"
            and frame is not None
            and self._vision.detect_rage_recipe_selected(frame, cfg)
        )
        if not rage_already_selected:
            if cfg.get("coords", {}).get("cauldron_search_input") is not None:
                row_filtered = not has_rage_row
                for method in ("auto", "wm_char", "scancode"):
                    if not self._is_active():
                        return False
                    self._click_coord(hwnd, "cauldron_search_input", cfg)
                    if not self._sleep_ms(max(click_delay, 150)):
                        return False
                    clear_fn = getattr(self._input, "clear_text_box", None)
                    if callable(clear_fn):
                        clear_fn(hwnd, stop_event=self._stop_event, config=cfg)
                        if not self._sleep_ms(80):
                            return False
                    self._type_text_with_method(hwnd, "Rage", cfg, method=method)
                    if not self._sleep_ms(150):
                        return False
                    self._input.press_key(hwnd, VK_RETURN, stop_event=self._stop_event, config=cfg)
                    if not self._sleep_ms(max(click_delay, 300)):
                        return False
                    if has_rage_row:
                        frame, status = self._capture_checked(hwnd)
                        captured = True
                        if not self._is_active():
                            return False
                        if (
                            status == "OK"
                            and frame is not None
                            and self._vision.detect_rage_row_filtered(frame, cfg)
                        ):
                            row_filtered = True
                            break
                    else:
                        row_filtered = True
                        break

                if has_rage_row:
                    if not row_filtered:
                        self._last_reopen_failure = "search_failed"
                        return False
                    if not (
                        status == "OK"
                        and frame is not None
                        and self._vision.detect_rage_row_filtered(frame, cfg)
                    ):
                        self._last_reopen_failure = "search_failed"
                        return False

            self._click_coord(hwnd, "cauldron_rage_recipe", cfg)
            if not self._sleep_ms(max(click_delay, 250)):
                return False
            if has_rage_sel:
                frame, status = self._capture_checked(hwnd)
                captured = True
                if not self._is_active():
                    return False
                if not (
                    status == "OK"
                    and frame is not None
                    and self._vision.detect_rage_recipe_selected(frame, cfg)
                ):
                    self._click_coord(hwnd, "cauldron_rage_recipe", cfg)
                    if not self._sleep_ms(max(click_delay, 250)):
                        return False
                    frame, status = self._capture_checked(hwnd)
                    captured = True
                    if not self._is_active():
                        return False
                    if not (
                        status == "OK"
                        and frame is not None
                        and self._vision.detect_rage_recipe_selected(frame, cfg)
                    ):
                        self._last_reopen_failure = "recipe_not_selected"
                        return False

        for attempt in range(3):
            self._click_coord(hwnd, "cauldron_open_recipe_btn", cfg)
            if not self._sleep_ms(max(click_delay, 450)):
                return False
            if not has_modal_det:
                return True
            frame, status = self._capture_checked(hwnd)
            if not self._is_active():
                return False
            if (
                status == "OK"
                and frame is not None
                and self._vision.detect_cauldron_modal_open(frame, cfg)
            ):
                return True
        self._last_reopen_failure = "modal_not_open"
        return False

    def _configure_aura_filter_keep(self, hwnd: int, cfg: dict[str, Any]) -> bool:
        """Fail-safe helper to open Aura Filter, scroll to targets, and set Keep ON."""
        return self._configure_aura_filter(hwnd, cfg, desired_state="keep")

    def _configure_aura_filter(
        self,
        hwnd: int,
        cfg: dict[str, Any],
        desired_state: str = "keep",
        targets: list[str] | None = None,
    ) -> bool:
        """Fail-safe helper to open Aura Filter, scroll to targets, and set desired_state."""
        if not callable(getattr(self._input, "scroll_wheel", None)):
            return False

        def _wait_ui(ms: float) -> bool:
            if self._stop_event.is_set():
                return False
            if self._is_active():
                return self._sleep_ms(ms)
            time.sleep(max(0.0, ms / 1000.0))
            return not self._stop_event.is_set()

        press_esc = (
            (lambda h: self._input.press_key(h, VK_ESCAPE, stop_event=self._stop_event, config=cfg))
            if callable(getattr(self._input, "press_key", None))
            else None
        )
        ctrl = AuraFilterController(
            capture_fn=self._capture,
            click_coord_fn=self._click_coord,
            click_norm_pair_fn=self._click_norm_pair,
            scroll_wheel_fn=self._input.scroll_wheel,
            vision=self._vision,
            wait_ui_fn=_wait_ui,
            stop_event=self._stop_event,
            close_cauldron_fn=self._close_cauldron_all,
            get_frame_shape_fn=lambda: self._last_frame_shape,
            press_esc_fn=press_esc,
        )
        return ctrl.configure(hwnd, cfg, desired_state=desired_state, targets=targets)

    def _verify_or_rewalk_cauldron(self, hwnd: int, cfg: dict[str, Any]) -> bool:
        """Verify cauldron UI reopened after purge; retry once or re-walk from spawn."""
        afk = cfg.get("afk_automation", {})
        if (
            not self._is_active()
            or not afk.get("re_walk_if_reopen_fails", True)
            or not hasattr(self._vision, "detect_cauldron_ui_open")
        ):
            return self._is_active()

        frame, status = self._capture_checked(hwnd)
        if not self._is_active():
            return False
        if (
            status == "OK"
            and frame is not None
            and not self._vision.detect_cauldron_ui_open(frame, cfg)
        ):
            self._reopen_cauldron(hwnd, cfg)
            if not self._is_active():
                return False
            frame2, status2 = self._capture_checked(hwnd)
            if not self._is_active():
                return False
            if (
                status2 == "OK"
                and frame2 is not None
                and not self._vision.detect_cauldron_ui_open(frame2, cfg)
            ):
                with self._lock:
                    now = self._clock()
                    self._last_purge_ts = now
                    self._last_storage_full_check_ts = now
                self._set_state(MacroState.WALK_TO_CAULDRON)
                return False
        return self._is_active()

    def _handle_post_purge_full_popup(self, hwnd: int, cfg: dict[str, Any]) -> bool:
        """Handle any Equip/Delete popup or [Storage Full] warning left after scheduled purge."""
        click_delay = float(cfg.get("click_delay_ms", 65))
        _w = (lambda min_ms: max(click_delay, min_ms)) if click_delay > 0 else (lambda _min_ms: 2.0)

        if not self._sleep_ms(_w(250)):
            return False

        post_frame, post_status = self._capture_checked(hwnd)
        if post_status != "OK" or post_frame is None:
            return self._is_active()

        has_sf = hasattr(self._vision, "detect_storage_full_warning") and bool(
            self._vision.detect_storage_full_warning(post_frame, cfg)
        )
        has_popup = hasattr(self._vision, "detect_equip_skip_popup") and bool(
            self._vision.detect_equip_skip_popup(post_frame, cfg)
        )
        if not (has_sf or has_popup):
            return True

        def _click_cancel() -> None:
            if cfg.get("coords", {}).get("storage_full_cancel_btn") is not None:
                self._click_coord(hwnd, "storage_full_cancel_btn", cfg)
            else:
                self._click_norm_pair(hwnd, 0.5518, 0.7676, cfg)

        def _pause_still_full(check_frame: np.ndarray) -> None:
            msg = (
                "Túi đã đầy aura mới/đã khóa sau scheduled purge — "
                "bấm Equip hiện cảnh báo xóa aura đang mặc. Đã bấm Cancel để bảo vệ và tạm dừng!"
            )
            _click_cancel()
            self._sleep_ms(_w(300))
            self._discord.send_rare_aura_emergency(check_frame, msg)
            self._set_state(MacroState.RARE_AURA_PAUSED, msg)

        if has_sf:
            _click_cancel()
            if not self._sleep_ms(_w(350)):
                return False

        self._click_coord(hwnd, "popup_equip_btn", cfg)
        if not self._sleep_ms(_w(450)):
            return False

        eq_frame, eq_status = self._capture_checked(hwnd)
        if eq_status != "OK" or eq_frame is None:
            return self._is_active()

        if (
            hasattr(self._vision, "detect_storage_full_warning")
            and self._vision.detect_storage_full_warning(eq_frame, cfg)
        ):
            _pause_still_full(eq_frame)
            return False

        if (
            hasattr(self._vision, "detect_equip_skip_popup")
            and self._vision.detect_equip_skip_popup(eq_frame, cfg)
        ):
            self._click_coord(hwnd, "popup_equip_btn", cfg)
            if not self._sleep_ms(_w(450)):
                return False
            eq_frame2, eq_status2 = self._capture_checked(hwnd)
            if eq_status2 == "OK" and eq_frame2 is not None:
                if (
                    hasattr(self._vision, "detect_storage_full_warning")
                    and self._vision.detect_storage_full_warning(eq_frame2, cfg)
                ):
                    _pause_still_full(eq_frame2)
                    return False
                if self._vision.detect_equip_skip_popup(eq_frame2, cfg):
                    msg = (
                        "Đã dọn chỗ trống nhưng popup Equip/Delete vẫn còn sau khi bấm Equip. "
                        "Đã tạm dừng an toàn!"
                    )
                    self._discord.send_rare_aura_emergency(eq_frame2, msg)
                    self._set_state(MacroState.RARE_AURA_PAUSED, msg)
                    return False
                eq_frame = eq_frame2

        if (
            hasattr(self._vision, "is_auto_roll_enabled")
            and self._vision.is_auto_roll_enabled(eq_frame, cfg) is False
        ):
            self._click_coord(hwnd, "auto_roll_btn", cfg)
            if not self._sleep_ms(_w(180)):
                return False

        return self._is_active()

    def _step_scheduled_purge(self, hwnd: int, cfg: dict[str, Any]) -> None:
        self._close_cauldron_all(hwnd, cfg)
        if not self._is_active():
            return

        click_delay = float(cfg.get("click_delay_ms", 65))
        _w = (lambda min_ms: max(click_delay, min_ms)) if click_delay > 0 else (lambda _min_ms: 2.0)
        if not self._sleep_ms(_w(300)):
            return

        frame, status = self._capture_checked(hwnd)
        if status != "OK" or frame is None:
            return
        if self._check_equip_skip_popup_and_enter(frame, cfg, MacroState.CAULDRON_SPAM):
            return
        if (
            hasattr(self._vision, "detect_storage_full_warning")
            and self._vision.detect_storage_full_warning(frame, cfg)
        ):
            with self._lock:
                self._emergency_return_state = MacroState.CAULDRON_SPAM
            self._set_state(MacroState.EMERGENCY_FULL_HANDLER)
            return

        self._purge_excess_rage_in_storage(hwnd, cfg)
        if not self._is_active():
            return

        if not self._handle_post_purge_full_popup(hwnd, cfg):
            return

        self._reopen_cauldron(hwnd, cfg)
        if not self._verify_or_rewalk_cauldron(hwnd, cfg):
            return
        with self._lock:
            now = self._clock()
            self._last_purge_ts = now
            self._last_storage_full_check_ts = now
        if self._is_active():
            self._set_state(MacroState.CAULDRON_SPAM)

    def _step_emergency_full_handler(self, hwnd: int, cfg: dict[str, Any]) -> None:
        frame, status = self._capture_checked(hwnd)
        if status != "OK" or frame is None:
            return

        classification = self._vision.classify_popup_roll(frame, cfg)
        click_delay = float(cfg.get("click_delay_ms", 65))

        if (
            hasattr(self._vision, "detect_cauldron_ui_open")
            and self._vision.detect_cauldron_ui_open(frame, cfg)
        ):
            self._close_cauldron_all(hwnd, cfg)
            if not self._is_active():
                return

        _w = (lambda min_ms: max(click_delay, min_ms)) if click_delay > 0 else (lambda _min_ms: 2.0)

        # Step 1: Purge Storage FIRST (Rage + Diaboli), then ALWAYS click Equip — NEVER click Delete.
        deleted = self._purge_excess_rage_in_storage(hwnd, cfg)
        if not self._is_active():
            return

        # Step 2: If [Storage Full] is blocking storage purge, click Cancel and retry purge once if deleted == 0.
        mid_frame, mid_status = self._capture_checked(hwnd)
        if not self._is_active():
            return
        if mid_status != "OK" or mid_frame is None:
            return
        if (
            hasattr(self._vision, "detect_storage_full_warning")
            and self._vision.detect_storage_full_warning(mid_frame, cfg)
        ):
            if cfg.get("coords", {}).get("storage_full_cancel_btn") is not None:
                self._click_coord(hwnd, "storage_full_cancel_btn", cfg)
            else:
                self._click_norm_pair(hwnd, 0.5518, 0.7676, cfg)
            if not self._sleep_ms(_w(350)):
                return
            if deleted == 0:
                self._purge_excess_rage_in_storage(hwnd, cfg)
                if not self._is_active():
                    return

        def _handle_storage_full_warning(check_frame: np.ndarray) -> bool:
            if (
                hasattr(self._vision, "detect_storage_full_warning")
                and self._vision.detect_storage_full_warning(check_frame, cfg)
            ):
                if cfg.get("coords", {}).get("storage_full_cancel_btn") is not None:
                    self._click_coord(hwnd, "storage_full_cancel_btn", cfg)
                else:
                    self._click_norm_pair(hwnd, 0.5518, 0.7676, cfg)
                self._sleep_ms(_w(300))
                self._set_state(
                    MacroState.RARE_AURA_PAUSED,
                    "Túi đã đầy aura mới/đã khóa — bấm Equip hiện cảnh báo xóa aura đang mặc. Đã bấm Cancel để bảo vệ và tạm dừng!",
                )
                self._discord.send_rare_aura_emergency(
                    check_frame,
                    "Túi đã đầy aura mới/đã khóa — bấm Equip hiện cảnh báo xóa aura đang mặc. Đã bấm Cancel để bảo vệ và tạm dừng!",
                )
                return True
            return False

        self._click_coord(hwnd, "popup_equip_btn", cfg)
        if not self._sleep_ms(_w(450)):
            return

        post_frame, post_status = self._capture_checked(hwnd)
        if post_status != "OK" or post_frame is None:
            return
        if _handle_storage_full_warning(post_frame):
            return

        if self._vision.detect_equip_skip_popup(post_frame, cfg):
            self._click_coord(hwnd, "popup_equip_btn", cfg)
            if not self._sleep_ms(_w(450)):
                return
            post_frame, post_status = self._capture_checked(hwnd)
            if post_status != "OK" or post_frame is None:
                return
            if _handle_storage_full_warning(post_frame):
                return
            if self._vision.detect_equip_skip_popup(post_frame, cfg):
                self._set_state(
                    MacroState.RARE_AURA_PAUSED,
                    "Đã dọn túi nhưng popup Equip/Delete vẫn chưa đóng (Fail-Closed Pause).",
                )
                self._discord.send_rare_aura_emergency(
                    post_frame,
                    "Đã dọn chỗ trống nhưng popup Equip/Delete vẫn còn sau khi bấm Equip. Đã tạm dừng an toàn!",
                )
                return

        if (
            hasattr(self._vision, "is_auto_roll_enabled")
            and self._vision.is_auto_roll_enabled(post_frame, cfg) is False
        ):
            self._click_coord(hwnd, "auto_roll_btn", cfg)
            if not self._sleep_ms(_w(180)):
                return

        with self._lock:
            return_state = self._emergency_return_state
            self._emergency_return_state = None
        if return_state == MacroState.WALK_TO_CAULDRON:
            with self._lock:
                now = self._clock()
                self._last_purge_ts = now
                self._last_storage_full_check_ts = now
            if self._is_active():
                self._set_state(MacroState.WALK_TO_CAULDRON)
            return

        self._reopen_cauldron(hwnd, cfg)
        if not self._verify_or_rewalk_cauldron(hwnd, cfg):
            return
        with self._lock:
            now = self._clock()
            self._last_purge_ts = now
            self._last_storage_full_check_ts = now
        if self._is_active():
            self._set_state(MacroState.CAULDRON_SPAM)

    def _step_out_of_potion_cleanup(self, hwnd: int, cfg: dict[str, Any]) -> None:
        base_name = self._out_of_base_potion_name or "Speed Potion"
        ingredients = getattr(self._crafter.recipe, "ingredients", ())
        aura_targets = [
            ing.aura_filter_name for ing in ingredients if getattr(ing, "aura_filter_name", "")
        ]
        if not aura_targets:
            aura_targets = ["Rage", "Diaboli"]

        click_delay = float(cfg.get("click_delay_ms", 65))
        _w = (lambda min_ms: max(click_delay, min_ms)) if click_delay > 0 else (lambda _min_ms: 2.0)

        def _click_cancel() -> None:
            if cfg.get("coords", {}).get("storage_full_cancel_btn") is not None:
                self._click_coord(hwnd, "storage_full_cancel_btn", cfg)
            else:
                self._click_norm_pair(hwnd, 0.5518, 0.7676, cfg)

        def _handle_still_full(check_frame: np.ndarray) -> bool:
            if (
                hasattr(self._vision, "detect_storage_full_warning")
                and self._vision.detect_storage_full_warning(check_frame, cfg)
            ):
                _click_cancel()
                self._sleep_ms(_w(300))
                msg = (
                    f"Đã hết {base_name} nhưng túi vẫn đầy aura mới/đã khóa — "
                    "bấm Equip hiện cảnh báo xóa aura đang mặc. Đã bấm Cancel để bảo vệ và tạm dừng!"
                )
                self._discord.send_rare_aura_emergency(check_frame, msg)
                self._set_state(MacroState.RARE_AURA_PAUSED, msg)
                return True
            return False

        self._close_cauldron_all(hwnd, cfg)
        if not self._is_active():
            return

        chk_f, chk_s = self._capture_checked(hwnd)
        if (
            chk_s == "OK"
            and chk_f is not None
            and hasattr(self._vision, "detect_storage_full_warning")
            and self._vision.detect_storage_full_warning(chk_f, cfg)
        ):
            _click_cancel()
            if not self._sleep_ms(_w(350)):
                return

        skip_ok = self._configure_aura_filter(
            hwnd, cfg, desired_state="skip", targets=aura_targets
        )
        if not skip_ok and self._is_active():
            skip_ok = self._configure_aura_filter(
                hwnd, cfg, desired_state="skip", targets=aura_targets
            )
        if not self._is_active():
            return

        deleted = self._purge_excess_rage_in_storage(
            hwnd,
            cfg,
            keep_override=0,
            max_deletes_override=100,
            targets_override=tuple(aura_targets),
        )
        if not self._is_active():
            return

        post_purge_f, post_purge_s = self._capture_checked(hwnd)
        if post_purge_s == "OK" and post_purge_f is not None:
            has_sf = (
                hasattr(self._vision, "detect_storage_full_warning")
                and self._vision.detect_storage_full_warning(post_purge_f, cfg)
            )
            has_popup = (
                hasattr(self._vision, "detect_equip_skip_popup")
                and self._vision.detect_equip_skip_popup(post_purge_f, cfg)
            )
            if has_sf or has_popup:
                if has_sf:
                    _click_cancel()
                    if not self._sleep_ms(_w(350)):
                        return
                self._click_coord(hwnd, "popup_equip_btn", cfg)
                if not self._sleep_ms(_w(450)):
                    return
                post_f, post_s = self._capture_checked(hwnd)
                if post_s == "OK" and post_f is not None:
                    if _handle_still_full(post_f):
                        return
                    if (
                        hasattr(self._vision, "detect_equip_skip_popup")
                        and self._vision.detect_equip_skip_popup(post_f, cfg)
                    ):
                        self._click_coord(hwnd, "popup_equip_btn", cfg)
                        if not self._sleep_ms(_w(450)):
                            return
                        post_f2, post_s2 = self._capture_checked(hwnd)
                        if post_s2 == "OK" and post_f2 is not None:
                            if _handle_still_full(post_f2):
                                return
                            if (
                                hasattr(self._vision, "detect_equip_skip_popup")
                                and self._vision.detect_equip_skip_popup(post_f2, cfg)
                            ):
                                msg = (
                                    f"Đã hết {base_name} và đã dọn túi nhưng popup Equip/Delete "
                                    "vẫn chưa đóng (Fail-Closed Pause)."
                                )
                                self._discord.send_rare_aura_emergency(post_f2, msg)
                                self._set_state(MacroState.RARE_AURA_PAUSED, msg)
                                return
                            post_purge_f = post_f2
                    else:
                        post_purge_f = post_f

            if (
                hasattr(self._vision, "is_auto_roll_enabled")
                and self._vision.is_auto_roll_enabled(post_purge_f, cfg) is False
            ):
                self._click_coord(hwnd, "auto_roll_btn", cfg)
                if not self._sleep_ms(_w(180)):
                    return

        self._discord.send_status(
            "CPMacro — Đã hết Speed Potion",
            (
                f"Đã hết **{base_name}**. Đã chuyển {', '.join(aura_targets)} về Skip "
                f"({'OK' if skip_ok else 'chưa xác nhận đủ'}), dọn {deleted} aura chưa khóa, "
                f"đã craft {self._crafts_triggered} potion. Macro đã dừng sạch."
            ),
            color=0xF59E0B,
        )
        self._set_state(
            MacroState.OUT_OF_POTIONS,
            f"Đã hết {base_name} — đã đưa {', '.join(aura_targets)} về Skip, dọn {deleted} aura và dừng macro.",
        )
