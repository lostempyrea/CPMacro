"""Independent Cauldron standing probe module.

Detects whether the character is already standing at Stella's Cauldron
(modal open, sidebar UI open, or optionally probing once with key ``F``)
without requiring ``is_craft_button_active()``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

import numpy as np

VK_F = 0x46

_BLOCKED_STATES = (
    "MAIN_MENU",
    "LOADING_SCREEN",
    "DISCONNECTED",
    "INVALID_LINK",
    "POPUP_EQUIP_DELETE",
    "STORAGE_FULL_WARNING",
    "STORAGE_OPEN",
    "COLLECTION_OPEN",
    "DAILY_REWARDS",
)


@dataclass(frozen=True)
class CauldronProbeResult:
    """Result of probing whether the player is standing at the Cauldron."""

    at_cauldron: bool
    modal_open: bool
    ui_open: bool
    probed_with_key_f: bool
    reason: str


def _unpack_capture(raw: Any) -> np.ndarray | None:
    """Accept either ``(frame, status)`` or ``frame`` from ``capture_fn``."""
    if isinstance(raw, tuple):
        if len(raw) >= 2:
            frame, status = raw[0], raw[1]
            if status != "OK":
                return None
            return frame
        if len(raw) == 1:
            return raw[0]
        return None
    return raw


def _is_valid_frame(frame: Any) -> bool:
    return frame is not None and getattr(frame, "size", 0) > 0


def _detect_blocked_via_vision(vision: Any, frame: np.ndarray, cfg: dict[str, Any]) -> str | None:
    """Fallback safety guard when ``classify_fn`` is not provided."""
    loading_fn = getattr(vision, "detect_loading_screen", None)
    if callable(loading_fn):
        res = loading_fn(frame, cfg)
        is_load = bool(res[0]) if isinstance(res, tuple) else bool(res)
        if is_load:
            return "LOADING_SCREEN"

    checks: list[tuple[str, str, bool]] = [
        ("find_play_button_mmacro", "MAIN_MENU", True),
        ("detect_play_button", "MAIN_MENU", False),
        ("detect_disconnect_dialog", "DISCONNECTED", False),
        ("detect_invalid_link_dialog", "INVALID_LINK", False),
        ("detect_equip_skip_popup", "POPUP_EQUIP_DELETE", False),
        ("detect_storage_full_warning", "STORAGE_FULL_WARNING", False),
        ("detect_storage_ui_open", "STORAGE_OPEN", False),
        ("detect_collection_open", "COLLECTION_OPEN", False),
        ("detect_daily_rewards_popup", "DAILY_REWARDS", False),
    ]
    for attr, state_name, is_point in checks:
        fn = getattr(vision, attr, None)
        if not callable(fn):
            continue
        res = fn(frame, cfg)
        if is_point:
            if res is not None:
                return state_name
        elif res:
            return state_name
    return None


def probe_standing_at_cauldron(
    hwnd: int,
    cfg: dict[str, Any],
    *,
    capture_fn: Callable[[int], Any],
    vision: Any,
    press_key_fn: Callable[[int, int], Any] | None = None,
    sleep_ms_fn: Callable[[float], bool] | None = None,
    initial_frame: np.ndarray | None = None,
    allow_press_f: bool = True,
    is_active_fn: Callable[[], bool] | None = None,
    classify_fn: Callable[..., Any] | None = None,
) -> CauldronProbeResult:
    """Check if already at Cauldron (modal/UI open), optionally pressing ``F`` once to verify."""
    frame = initial_frame if initial_frame is not None else _unpack_capture(capture_fn(hwnd))
    if not _is_valid_frame(frame):
        return CauldronProbeResult(False, False, False, False, "capture_failed")

    detect_modal = getattr(vision, "detect_cauldron_modal_open", None)
    detect_ui = getattr(vision, "detect_cauldron_ui_open", None)

    if callable(detect_modal) and detect_modal(frame, cfg):
        return CauldronProbeResult(True, True, True, False, "modal_already_open")
    if callable(detect_ui) and detect_ui(frame, cfg):
        return CauldronProbeResult(True, False, True, False, "ui_already_open")

    if not allow_press_f or press_key_fn is None or sleep_ms_fn is None:
        return CauldronProbeResult(False, False, False, False, "not_open_no_probe")

    # Safety guard: never press F on menus, loading screens, popups, or other open UIs.
    if classify_fn is not None:
        try:
            cls = classify_fn(frame, cfg, include_cauldron=False)
        except TypeError:
            cls = classify_fn(frame, cfg)
        state = str(getattr(cls, "state", cls) or "")
        if state in _BLOCKED_STATES:
            return CauldronProbeResult(False, False, False, False, f"blocked_by_{state}")
    else:
        blocked = _detect_blocked_via_vision(vision, frame, cfg)
        if blocked is not None:
            return CauldronProbeResult(False, False, False, False, f"blocked_by_{blocked}")

    if is_active_fn is not None and not is_active_fn():
        return CauldronProbeResult(False, False, False, False, "interrupted")

    press_key_fn(hwnd, VK_F)
    if not sleep_ms_fn(450):
        return CauldronProbeResult(False, False, False, True, "interrupted")
    if is_active_fn is not None and not is_active_fn():
        return CauldronProbeResult(False, False, False, True, "interrupted")

    after_frame = _unpack_capture(capture_fn(hwnd))
    if not _is_valid_frame(after_frame):
        return CauldronProbeResult(False, False, False, True, "capture_failed")

    if callable(detect_modal) and detect_modal(after_frame, cfg):
        return CauldronProbeResult(True, True, True, True, "opened_modal_by_f")
    if callable(detect_ui) and detect_ui(after_frame, cfg):
        return CauldronProbeResult(True, False, True, True, "opened_ui_by_f")

    return CauldronProbeResult(False, False, False, True, "not_at_cauldron")
