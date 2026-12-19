"""Data-driven Spawn -> Stella's Portal -> Stella's Cauldron navigation module."""

from __future__ import annotations

import threading
import time
from typing import Any, Callable, Sequence

from cpmacro.input_driver import KEY_NAME_TO_VK, VK_ESCAPE, VK_O, VK_R, VK_RETURN

DEFAULT_STELLA_PORTAL_STEPS: list[dict[str, Any]] = [
    {"keys": ["d"], "ms": 700, "wait_ms": 80},
    {"keys": ["w"], "ms": 2800, "wait_ms": 80},
    {"keys": ["w", "a"], "ms": 950, "wait_ms": 80},
    {"keys": ["w"], "ms": 1400, "wait_ms": 120},
    {"action": "wait", "ms": 1800},
    {"keys": ["w"], "ms": 1100, "wait_ms": 150},
]

MMACRO_ROUTE_VIP: list[tuple[float, str, str]] = [
    (0.0, "down", "s"),
    (0.0, "down", "a"),
    (3.0, "up", "a"),
    (5.65, "up", "s"),
    (5.7, "down", "d"),
    (6.5, "up", "d"),
    (6.55, "down", "a"),
    (7.15, "up", "a"),
    (7.2, "down", "w"),
    (7.27, "up", "w"),
    (7.32, "down", " "),
    (7.32, "down", "s"),
    (7.37, "up", " "),
    (14.27, "up", "s"),
    (14.32, "down", "a"),
    (15.92, "up", "a"),
    (15.97, "down", "s"),
    (17.37, "down", "a"),
    (17.45, "up", "a"),
    (20.05, "up", "s"),
    (20.1, "down", "a"),
    (20.25, "up", "a"),
    (20.4, "down", "d"),
    (20.5, "up", "d"),
    (20.55, "down", " "),
    (20.55, "down", "a"),
    (21.95, "up", " "),
    (24.35, "up", "a"),
    (24.4, "down", "s"),
    (26.4, "up", "s"),
    (27.4, "down", "a"),
    (29.0, "up", "a"),
    (29.05, "down", "f"),
    (29.08, "up", "f"),
]


def scale_mmacro_route(
    route: Sequence[tuple[float, str, str]],
    factor: float,
) -> list[tuple[float, str, str]]:
    """Scale MMacro timeline event timestamps by ``factor``."""
    return [(round(t * factor, 4), how, key) for t, how, key in route]


MMACRO_ROUTE_FREE: list[tuple[float, str, str]] = scale_mmacro_route(MMACRO_ROUTE_VIP, 1.25)

MMACRO_ROUTE_ABYSSAL: list[tuple[float, str, str]] = [
    (0, "down", "s"),
    (0, "down", "a"),
    (2, "up", "a"),
    (3.767, "down", "d"),
    (3.767, "up", "s"),
    (4.3, "up", "d"),
    (4.334, "down", "a"),
    (4.734, "up", "a"),
    (4.8, "down", " "),
    (4.883, "up", " "),
    (4.9, "down", "s"),
    (9.467, "down", "a"),
    (9.483, "up", "s"),
    (10.533, "down", "s"),
    (10.583, "up", "a"),
    (11.416, "down", "a"),
    (11.469, "up", "a"),
    (12.736, "down", "a"),
    (13.153, "up", "s"),
    (13.286, "up", "a"),
    (13.486, "down", " "),
    (13.533, "down", "d"),
    (13.586, "down", "a"),
    (13.603, "up", "d"),
    (14.269, "up", " "),
    (16.153, "down", "s"),
    (16.169, "up", "a"),
    (17.436, "up", "s"),
    (19.1, "down", "a"),
    (20.167, "up", "a"),
    (20.2, "down", "f"),
    (20.22, "up", "f"),
]

MMACRO_ROUTE_PRESETS: dict[str, list[tuple[float, str, str]]] = {
    "mmacro_free": MMACRO_ROUTE_FREE,
    "mmacro_vip": MMACRO_ROUTE_VIP,
    "mmacro_abyssal": MMACRO_ROUTE_ABYSSAL,
}


def _is_cancelled(
    is_active_fn: Callable[[], bool] | None,
    stop_event: threading.Event | None,
) -> bool:
    if stop_event is not None and stop_event.is_set():
        return True
    if is_active_fn is not None and not is_active_fn():
        return True
    return False


def _resolve_vks(raw_keys: Any) -> list[int]:
    if raw_keys is None:
        return []
    if isinstance(raw_keys, str):
        items = [raw_keys]
    else:
        items = list(raw_keys)
    vks: list[int] = []
    for key in items:
        vk = KEY_NAME_TO_VK.get(str(key).strip().lower())
        if vk is not None:
            vks.append(vk)
    return vks


def reset_character_to_spawn(
    hwnd: int,
    input_driver: Any,
    sleep_ms_fn: Callable[[float], bool],
    stop_event: threading.Event | None,
    cfg: dict[str, Any],
) -> bool:
    """Reset the Roblox character back to spawn and zoom camera out cleanly."""
    if _is_cancelled(None, stop_event):
        return False

    afk = (cfg or {}).get("afk_automation", {})
    esc_wait_ms = int(afk.get("reset_esc_wait_ms", 1250))
    r_wait_ms = int(afk.get("reset_r_wait_ms", 750))
    respawn_wait_ms = int(afk.get("respawn_wait_ms", 7000))

    if not input_driver.press_key(hwnd, VK_ESCAPE, stop_event=stop_event, config=cfg):
        return False
    if not sleep_ms_fn(esc_wait_ms):
        return False

    if not input_driver.press_key(hwnd, VK_R, stop_event=stop_event, config=cfg):
        return False
    if not sleep_ms_fn(200):
        return False
    ex, ey = ((cfg or {}).get("coords") or {}).get("esc_respawn_btn") or [0.5000, 0.8095]
    if not input_driver.click_norm(hwnd, float(ex), float(ey), stop_event=stop_event, config=cfg):
        return False
    if not sleep_ms_fn(r_wait_ms):
        return False

    if not input_driver.press_key(hwnd, VK_RETURN, stop_event=stop_event, config=cfg):
        return False
    if not sleep_ms_fn(250):
        return False

    rx, ry = ((cfg or {}).get("coords") or {}).get("respawn_confirm_btn") or [0.4430, 0.4495]
    if not input_driver.click_norm(hwnd, float(rx), float(ry), stop_event=stop_event, config=cfg):
        return False
    if not sleep_ms_fn(respawn_wait_ms):
        return False

    return bool(input_driver.hold_key(hwnd, VK_O, 800, stop_event=stop_event, config=cfg))


def execute_path_steps(
    hwnd: int,
    steps: list[dict[str, Any]] | tuple[dict[str, Any], ...],
    walkspeed_multiplier: float,
    input_driver: Any,
    sleep_ms_fn: Callable[[float], bool],
    is_active_fn: Callable[[], bool],
    stop_event: threading.Event | None,
    cfg: dict[str, Any],
) -> bool:
    """Execute a sequence of timed movement/wait/press pathing steps."""
    scale = max(0.5, min(3.0, float(walkspeed_multiplier)))

    for step in steps:
        if _is_cancelled(is_active_fn, stop_event):
            return False

        action = str(step.get("action", "")).strip().lower()
        if action == "wait":
            ms = float(step.get("ms", 0))
            if ms > 0 and not sleep_ms_fn(ms):
                return False
            continue

        if action == "press":
            raw_keys = step.get("keys")
            if raw_keys is None and "key" in step:
                raw_keys = [step["key"]]
            vks = _resolve_vks(raw_keys)
            for vk in vks:
                if _is_cancelled(is_active_fn, stop_event):
                    return False
                if not input_driver.press_key(hwnd, vk, stop_event=stop_event, config=cfg):
                    return False
            wait_ms = float(step.get("wait_ms", step.get("ms", 0)))
            if wait_ms > 0 and not sleep_ms_fn(wait_ms):
                return False
            continue

        vks = _resolve_vks(step.get("keys"))
        if vks:
            ms = float(step.get("ms", 0))
            scaled_ms = max(10.0, ms / scale)
            if not input_driver.hold_keys(hwnd, vks, scaled_ms, stop_event=stop_event, config=cfg):
                return False

        wait_ms = float(step.get("wait_ms", 0))
        if wait_ms > 0 and not sleep_ms_fn(wait_ms):
            return False

    return not _is_cancelled(is_active_fn, stop_event)


def _grab_frame(capture_fn: Callable[[int], Any], hwnd: int) -> Any:
    res = capture_fn(hwnd)
    if isinstance(res, tuple):
        return res[0] if res else None
    return res


def align_camera_mmacro(
    hwnd: int,
    input_driver: Any,
    sleep_ms_fn: Callable[[float], bool],
    is_active_fn: Callable[[], bool],
    stop_event: threading.Event | None,
    cfg: dict[str, Any],
    *,
    capture_fn: Callable[[int], Any] | None = None,
    vision: Any = None,
) -> bool:
    """Square camera via Collection open/close and optional top-down right-drag tilt."""
    if _is_cancelled(is_active_fn, stop_event):
        return False

    cfg_dict = cfg or {}
    afk = cfg_dict.get("afk_automation", {})
    coords = cfg_dict.get("coords", {})

    if afk.get("use_collection_camera_align", True):
        col_rx, col_ry = coords.get("collection_btn", [0.0177, 0.4250])
        exit_rx, exit_ry = coords.get("exit_collection_btn", [0.2008, 0.1181])
        chat_rx, chat_ry = coords.get("chat_toggle_btn", [0.0727, 0.0315])

        if capture_fn is not None and vision is not None:
            pre_frame = _grab_frame(capture_fn, hwnd)
            if pre_frame is not None:
                if hasattr(vision, "detect_daily_rewards_popup") and vision.detect_daily_rewards_popup(
                    pre_frame, cfg
                ):
                    dr_rx, dr_ry = coords.get("daily_rewards_close_btn", [0.7344, 0.3593])
                    if not input_driver.click_norm(
                        hwnd, float(dr_rx), float(dr_ry), stop_event=stop_event, config=cfg
                    ):
                        return False
                    if not sleep_ms_fn(400):
                        return False
                    if _is_cancelled(is_active_fn, stop_event):
                        return False
                    pre_frame = _grab_frame(capture_fn, hwnd)
                if (
                    pre_frame is not None
                    and hasattr(vision, "detect_chat_open")
                    and vision.detect_chat_open(pre_frame, cfg)
                ):
                    if not input_driver.click_norm(
                        hwnd, float(chat_rx), float(chat_ry), stop_event=stop_event, config=cfg
                    ):
                        return False
                    if not sleep_ms_fn(300):
                        return False
                    if _is_cancelled(is_active_fn, stop_event):
                        return False

        if capture_fn is not None and vision is not None and hasattr(vision, "detect_collection_open"):
            opened = False
            for _attempt in range(3):
                if _is_cancelled(is_active_fn, stop_event):
                    return False
                if not input_driver.click_norm(
                    hwnd, float(col_rx), float(col_ry), stop_event=stop_event, config=cfg
                ):
                    return False
                for _step in range(8):
                    if not sleep_ms_fn(250):
                        return False
                    if _is_cancelled(is_active_fn, stop_event):
                        return False
                    frame = _grab_frame(capture_fn, hwnd)
                    if frame is not None and vision.detect_collection_open(frame, cfg):
                        opened = True
                        break
                if opened:
                    break
                if not input_driver.click_norm(hwnd, 0.05, 0.54, stop_event=stop_event, config=cfg):
                    return False
            if not opened:
                return False

            if not input_driver.click_norm(
                hwnd, float(exit_rx), float(exit_ry), stop_event=stop_event, config=cfg
            ):
                return False
            if not sleep_ms_fn(500):
                return False
            if _is_cancelled(is_active_fn, stop_event):
                return False

            for attempt in range(3):
                frame = _grab_frame(capture_fn, hwnd)
                if frame is None or not vision.detect_collection_open(frame, cfg):
                    break
                chat_open = hasattr(vision, "detect_chat_open") and vision.detect_chat_open(frame, cfg)
                if chat_open or attempt >= 1:
                    if not input_driver.click_norm(
                        hwnd, float(chat_rx), float(chat_ry), stop_event=stop_event, config=cfg
                    ):
                        return False
                    if not sleep_ms_fn(300):
                        return False
                    if _is_cancelled(is_active_fn, stop_event):
                        return False
                if not input_driver.click_norm(
                    hwnd, float(exit_rx), float(exit_ry), stop_event=stop_event, config=cfg
                ):
                    return False
                if not sleep_ms_fn(500):
                    return False
                if _is_cancelled(is_active_fn, stop_event):
                    return False
            else:
                frame = _grab_frame(capture_fn, hwnd)
                if frame is not None and vision.detect_collection_open(frame, cfg):
                    if not input_driver.click_norm(
                        hwnd, float(col_rx), float(col_ry), stop_event=stop_event, config=cfg
                    ):
                        return False
                    if not sleep_ms_fn(500):
                        return False
                    if _is_cancelled(is_active_fn, stop_event):
                        return False
                    frame = _grab_frame(capture_fn, hwnd)
                    if frame is not None and vision.detect_collection_open(frame, cfg):
                        return False
        else:
            if not input_driver.click_norm(
                hwnd, float(col_rx), float(col_ry), stop_event=stop_event, config=cfg
            ):
                return False
            if not sleep_ms_fn(800):
                return False
            if _is_cancelled(is_active_fn, stop_event):
                return False

            if not input_driver.click_norm(
                hwnd, float(exit_rx), float(exit_ry), stop_event=stop_event, config=cfg
            ):
                return False
            if not sleep_ms_fn(450):
                return False
            if _is_cancelled(is_active_fn, stop_event):
                return False

    if afk.get("use_camera_tilt_up", True):
        drag_fn = getattr(input_driver, "drag_right_mouse_relative", None)
        if callable(drag_fn):
            # Do not abort the walk if drag returns False solely due to console background mode.
            drag_fn(
                hwnd,
                dx_step=0,
                dy_step=10,
                steps=20,
                step_delay_ms=30.0,
                stop_event=stop_event,
                config=cfg,
            )
            if _is_cancelled(is_active_fn, stop_event):
                return False
            if not sleep_ms_fn(250):
                return False

    return bool(is_active_fn()) and not (stop_event is not None and stop_event.is_set())


def play_mmacro_timeline(
    hwnd: int,
    route: Sequence[tuple[float, str, str]],
    time_scale: float,
    input_driver: Any,
    sleep_ms_fn: Callable[[float], bool],
    is_active_fn: Callable[[], bool],
    stop_event: threading.Event | None,
    cfg: dict[str, Any],
    *,
    skip_interact_f: bool = True,
    clock_fn: Callable[[], float] = time.monotonic,
) -> bool:
    """Replay an MMacro timestamped key-down/key-up timeline with guaranteed key-up."""
    if _is_cancelled(is_active_fn, stop_event):
        return False

    events = [
        (float(t_sec), str(action), str(key))
        for t_sec, action, key in route
        if not (skip_interact_f and str(key).strip().lower() == "f")
    ]
    scale = float(time_scale)
    t0 = clock_fn()
    held_vks: list[int] = []

    try:
        for t_sec, action, key in events:
            if _is_cancelled(is_active_fn, stop_event):
                return False

            target_t = t_sec * scale
            elapsed = clock_fn() - t0
            if target_t > elapsed:
                if not sleep_ms_fn((target_t - elapsed) * 1000.0):
                    return False
                if _is_cancelled(is_active_fn, stop_event):
                    return False

            norm_key = "space" if key == " " else key.strip().lower()
            vk = KEY_NAME_TO_VK.get(norm_key)
            if vk is None:
                continue

            act = action.strip().lower()
            if act == "down":
                if input_driver.key_down(hwnd, vk, config=cfg) is False:
                    return False
                if vk not in held_vks:
                    held_vks.append(vk)
            elif act == "up":
                ok = input_driver.key_up(hwnd, vk, config=cfg)
                if vk in held_vks:
                    held_vks.remove(vk)
                if ok is False:
                    return False

        return not _is_cancelled(is_active_fn, stop_event)
    finally:
        for vk in reversed(held_vks):
            try:
                input_driver.key_up(hwnd, vk, config=cfg)
            except Exception:
                pass


def walk_spawn_to_stella_cauldron(
    hwnd: int,
    input_driver: Any,
    sleep_ms_fn: Callable[[float], bool],
    is_active_fn: Callable[[], bool],
    stop_event: threading.Event | None,
    cfg: dict[str, Any],
    capture_fn: Callable[[int], Any] | None = None,
    vision: Any = None,
) -> bool:
    """Optionally reset character, align camera, and walk to Stella's Cauldron."""
    afk = (cfg or {}).get("afk_automation", {})
    if afk.get("reset_before_walk", True):
        if _is_cancelled(is_active_fn, stop_event):
            return False
        if not reset_character_to_spawn(hwnd, input_driver, sleep_ms_fn, stop_event, cfg):
            return False
    else:
        if _is_cancelled(is_active_fn, stop_event):
            return False
        if callable(getattr(input_driver, "hold_key", None)):
            if not input_driver.hold_key(hwnd, VK_O, 800, stop_event=stop_event, config=cfg):
                return False

    preset = str(afk.get("route_preset", "mmacro_free"))
    if (
        preset != "custom"
        or afk.get("use_collection_camera_align", True)
        or afk.get("use_camera_tilt_up", True)
    ):
        if not align_camera_mmacro(
            hwnd,
            input_driver,
            sleep_ms_fn,
            is_active_fn,
            stop_event,
            cfg,
            capture_fn=capture_fn,
            vision=vision,
        ):
            return False

    walkspeed = max(0.5, min(3.0, float(afk.get("walkspeed_multiplier", 1.0))))
    if preset in MMACRO_ROUTE_PRESETS:
        return play_mmacro_timeline(
            hwnd,
            MMACRO_ROUTE_PRESETS[preset],
            time_scale=1.0 / walkspeed,
            input_driver=input_driver,
            sleep_ms_fn=sleep_ms_fn,
            is_active_fn=is_active_fn,
            stop_event=stop_event,
            cfg=cfg,
            skip_interact_f=True,
        )

    steps = afk.get("stella_portal_steps") or DEFAULT_STELLA_PORTAL_STEPS
    return execute_path_steps(
        hwnd,
        steps,
        walkspeed,
        input_driver,
        sleep_ms_fn,
        is_active_fn,
        stop_event,
        cfg,
    )
