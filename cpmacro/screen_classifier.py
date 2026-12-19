"""Zero-OCR OpenCV + template screen-state classifier and debouncer."""

from __future__ import annotations

from dataclasses import dataclass
import inspect
from pathlib import Path
from typing import Any

import numpy as np

from cpmacro import vision_detector


class ScreenState:
    """Canonical screen state identifiers returned by classify_screen()."""

    INVALID_LINK = "INVALID_LINK"
    DISCONNECTED = "DISCONNECTED"
    STORAGE_FULL_WARNING = "STORAGE_FULL_WARNING"
    POPUP_EQUIP_DELETE = "POPUP_EQUIP_DELETE"
    LOADING_SCREEN = "LOADING_SCREEN"
    MAIN_MENU = "MAIN_MENU"
    CAULDRON_MODAL = "CAULDRON_MODAL"
    CAULDRON_UI = "CAULDRON_UI"
    STORAGE_OPEN = "STORAGE_OPEN"
    COLLECTION_OPEN = "COLLECTION_OPEN"
    DAILY_REWARDS = "DAILY_REWARDS"
    IN_GAME_HUD = "IN_GAME_HUD"
    UNKNOWN = "UNKNOWN"


@dataclass(frozen=True)
class ScreenClassification:
    """Result of single-frame screen classification."""

    state: str
    confidence: float
    reason: str
    has_skip_text: bool = False
    play_point: tuple[float, float] | None = None


def _call_vision(
    fn: Any,
    frame_bgr: np.ndarray,
    cfg: dict[str, Any],
    templates_dir: Path | str | None,
) -> Any:
    """Invoke a vision detector while safely supporting 2-arg mocks and optional templates_dir."""
    if templates_dir is not None:
        try:
            sig = inspect.signature(fn)
            params = sig.parameters.values()
            has_var_pos = any(p.kind == inspect.Parameter.VAR_POSITIONAL for p in params)
            has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params)
            tpl_param = sig.parameters.get("templates_dir")
            if tpl_param is not None:
                if tpl_param.kind == inspect.Parameter.POSITIONAL_ONLY:
                    return fn(frame_bgr, cfg, templates_dir)
                return fn(frame_bgr, cfg, templates_dir=templates_dir)
            if has_var_kw:
                return fn(frame_bgr, cfg, templates_dir=templates_dir)
            if has_var_pos:
                return fn(frame_bgr, cfg, templates_dir)
        except (TypeError, ValueError):
            pass
    return fn(frame_bgr, cfg)


def classify_screen(
    frame_bgr: np.ndarray | None,
    config: dict[str, Any] | None,
    vision: Any = vision_detector,
    templates_dir: Path | str | None = None,
    include_cauldron: bool = True,
    include_daily_rewards: bool = True,
) -> ScreenClassification:
    """Classify the current Roblox / Sol's RNG frame using zero-OCR detectors in priority order."""
    if frame_bgr is None or getattr(frame_bgr, "size", 0) == 0:
        return ScreenClassification(ScreenState.UNKNOWN, 0.0, "empty_frame")

    cfg = config or {}

    fn = getattr(vision, "detect_invalid_link_dialog", None)
    if callable(fn) and _call_vision(fn, frame_bgr, cfg, templates_dir):
        return ScreenClassification(ScreenState.INVALID_LINK, 1.0, "invalid_link_dialog")

    fn = getattr(vision, "detect_disconnect_dialog", None)
    if callable(fn) and _call_vision(fn, frame_bgr, cfg, templates_dir):
        return ScreenClassification(ScreenState.DISCONNECTED, 1.0, "disconnect_dialog")

    fn = getattr(vision, "detect_storage_full_warning", None)
    if callable(fn) and _call_vision(fn, frame_bgr, cfg, templates_dir):
        return ScreenClassification(ScreenState.STORAGE_FULL_WARNING, 1.0, "storage_full_warning")

    fn = getattr(vision, "detect_equip_skip_popup", None)
    if callable(fn) and _call_vision(fn, frame_bgr, cfg, templates_dir):
        return ScreenClassification(ScreenState.POPUP_EQUIP_DELETE, 1.0, "equip_skip_popup")

    fn = getattr(vision, "detect_loading_screen", None)
    if callable(fn):
        res = _call_vision(fn, frame_bgr, cfg, templates_dir)
        if isinstance(res, tuple):
            is_load = bool(res[0])
            score = float(res[1]) if len(res) > 1 else (1.0 if is_load else 0.0)
            has_skip = bool(res[2]) if len(res) > 2 else False
        else:
            is_load = bool(res)
            score = 1.0 if is_load else 0.0
            has_skip = False
        if is_load:
            return ScreenClassification(
                ScreenState.LOADING_SCREEN,
                score,
                "loading_screen",
                has_skip_text=has_skip,
            )

    fn_mmacro = getattr(vision, "find_play_button_mmacro", None)
    if callable(fn_mmacro):
        pt = _call_vision(fn_mmacro, frame_bgr, cfg, templates_dir)
        if pt is not None:
            return ScreenClassification(
                ScreenState.MAIN_MENU,
                1.0,
                "play_button_mmacro",
                play_point=(float(pt[0]), float(pt[1])),
            )
    fn_play = getattr(vision, "detect_play_button", None)
    if callable(fn_play) and _call_vision(fn_play, frame_bgr, cfg, templates_dir):
        return ScreenClassification(ScreenState.MAIN_MENU, 0.9, "play_button")

    if include_cauldron:
        fn = getattr(vision, "detect_cauldron_modal_open", None)
        if callable(fn) and _call_vision(fn, frame_bgr, cfg, templates_dir):
            return ScreenClassification(ScreenState.CAULDRON_MODAL, 1.0, "cauldron_modal")

        fn = getattr(vision, "detect_cauldron_ui_open", None)
        if callable(fn) and _call_vision(fn, frame_bgr, cfg, templates_dir):
            return ScreenClassification(ScreenState.CAULDRON_UI, 1.0, "cauldron_ui")

    fn = getattr(vision, "detect_storage_ui_open", None)
    if callable(fn) and _call_vision(fn, frame_bgr, cfg, templates_dir):
        return ScreenClassification(ScreenState.STORAGE_OPEN, 1.0, "storage_ui")

    fn = getattr(vision, "detect_collection_open", None)
    if callable(fn) and _call_vision(fn, frame_bgr, cfg, templates_dir):
        return ScreenClassification(ScreenState.COLLECTION_OPEN, 1.0, "collection_ui")

    if include_daily_rewards:
        fn = getattr(vision, "detect_daily_rewards_popup", None)
        if callable(fn) and _call_vision(fn, frame_bgr, cfg, templates_dir):
            return ScreenClassification(ScreenState.DAILY_REWARDS, 1.0, "daily_rewards")

    fn_hud_menu = getattr(vision, "detect_left_hud_menu", None)
    if callable(fn_hud_menu):
        res = _call_vision(fn_hud_menu, frame_bgr, cfg, templates_dir)
        if isinstance(res, tuple):
            matched = bool(res[0])
            score = float(res[1]) if len(res) > 1 else (1.0 if matched else 0.0)
        else:
            matched = bool(res)
            score = 1.0 if matched else 0.0
        if matched:
            return ScreenClassification(ScreenState.IN_GAME_HUD, score, "left_hud_menu")

    fn_hud = getattr(vision, "detect_in_game_hud", None)
    if callable(fn_hud) and _call_vision(fn_hud, frame_bgr, cfg, templates_dir):
        return ScreenClassification(ScreenState.IN_GAME_HUD, 0.85, "in_game_hud")

    return ScreenClassification(ScreenState.UNKNOWN, 0.0, "no_detector_matched")


class ScreenStateDebouncer:
    """Require N consecutive identical non-UNKNOWN frames before confirming a screen state."""

    def __init__(self, required_frames: int = 2) -> None:
        self._required_frames = max(1, int(required_frames))
        self._candidate: str | None = None
        self._streak: int = 0

    def update(self, state: str) -> str | None:
        if state == ScreenState.UNKNOWN:
            self.reset()
            return None
        if state == self._candidate:
            self._streak += 1
        else:
            self._candidate = state
            self._streak = 1
        if self._streak >= self._required_frames:
            return state
        return None

    def reset(self) -> None:
        self._candidate = None
        self._streak = 0
