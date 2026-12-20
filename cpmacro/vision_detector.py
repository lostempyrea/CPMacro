"""Zero-OCR (<5ms) OpenCV + pixel ratio vision detector with fail-closed popup safety."""

from __future__ import annotations

from dataclasses import dataclass
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from typing import Any

import cv2
import numpy as np

from cpmacro.config_manager import get_purge_slot_coord, get_templates_dir


@dataclass(frozen=True)
class SlotState:
    """Result of inspecting the target storage purge slot."""

    occupied: bool
    matches_rage: bool


_TEMPLATE_CACHE: dict[str, tuple[float, np.ndarray]] = {}


def _resolve_templates_dir(config: dict[str, Any], templates_dir: Path | str | None) -> Path:
    if templates_dir is not None:
        return Path(templates_dir)
    cfg_dir = config.get("_templates_dir")
    if cfg_dir:
        return Path(cfg_dir)
    return get_templates_dir()


def _load_template(path: Path) -> np.ndarray | None:
    if not path.is_file():
        return None
    try:
        mtime = path.stat().st_mtime
    except OSError:
        return None

    key = str(path)
    cached = _TEMPLATE_CACHE.get(key)
    if cached is not None and cached[0] == mtime:
        return cached[1]

    img = cv2.imread(key, cv2.IMREAD_COLOR)
    if img is None or img.size == 0:
        return None
    _TEMPLATE_CACHE[key] = (mtime, img)
    return img


def _crop_norm_roi(frame_bgr: np.ndarray, roi: list[float] | tuple[float, ...]) -> np.ndarray:
    if frame_bgr is None or frame_bgr.size == 0:
        return np.empty((0, 0, 3), dtype=np.uint8)
    h, w = frame_bgr.shape[:2]
    rx, ry, rw, rh = (float(v) for v in roi)
    x1 = max(0, min(w - 1, int(round(rx * w))))
    y1 = max(0, min(h - 1, int(round(ry * h))))
    x2 = max(x1 + 1, min(w, int(round((rx + rw) * w))))
    y2 = max(y1 + 1, min(h, int(round((ry + rh) * h))))
    return frame_bgr[y1:y2, x1:x2]


def _match_template_score(crop_bgr: np.ndarray, template_bgr: np.ndarray) -> float:
    if crop_bgr.size == 0 or template_bgr.size == 0:
        return 0.0
    ch, cw = crop_bgr.shape[:2]
    th, tw = template_bgr.shape[:2]
    if ch < th or cw < tw:
        return 0.0
    res = cv2.matchTemplate(crop_bgr, template_bgr, cv2.TM_CCOEFF_NORMED)
    _, max_val, _, _ = cv2.minMaxLoc(res)
    return float(max_val)


def _to_gray(img: np.ndarray) -> np.ndarray:
    if img.ndim == 3:
        if img.shape[2] == 1:
            return img[:, :, 0]
        if img.shape[2] == 3:
            return cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
        if img.shape[2] == 4:
            return cv2.cvtColor(img, cv2.COLOR_BGRA2GRAY)
    return img


def _match_template_gray_score(crop_bgr: np.ndarray, tpl_bgr: np.ndarray) -> float:
    if crop_bgr is None or tpl_bgr is None or crop_bgr.size == 0 or tpl_bgr.size == 0:
        return 0.0
    if crop_bgr.shape[0] < tpl_bgr.shape[0] or crop_bgr.shape[1] < tpl_bgr.shape[1]:
        return 0.0
    crop_gray = _to_gray(crop_bgr)
    tpl_gray = _to_gray(tpl_bgr)
    res = cv2.matchTemplate(crop_gray, tpl_gray, cv2.TM_CCOEFF_NORMED)
    max_val = float(cv2.minMaxLoc(res)[1])
    return max_val if math.isfinite(max_val) else 0.0


def detect_left_hud_menu(
    frame_bgr: np.ndarray,
    config: dict[str, Any],
    templates_dir: Path | str | None = None,
) -> tuple[bool, float]:
    """Match left HUD vertical bar or bottom menu button via grayscale template matching."""
    if frame_bgr is None or frame_bgr.size == 0:
        return (False, 0.0)

    t_dir = _resolve_templates_dir(config or {}, templates_dir)
    bar_tpl = _load_template(t_dir / "left_hud_bar.png")
    menu_tpl = _load_template(t_dir / "left_hud_menu.png")

    bar_score = 0.0
    if bar_tpl is not None:
        bar_crop = _crop_norm_roi(frame_bgr, [0.0, 0.33, 0.045, 0.34])
        bar_score = _match_template_gray_score(bar_crop, bar_tpl)

    menu_score = 0.0
    if menu_tpl is not None:
        menu_crop = _crop_norm_roi(frame_bgr, [0.0, 0.58, 0.045, 0.085])
        menu_score = _match_template_gray_score(menu_crop, menu_tpl)

    matched = bar_score >= 0.78 or menu_score >= 0.84
    return (matched, max(bar_score, menu_score))


def detect_loading_screen(
    frame_bgr: np.ndarray,
    config: dict[str, Any],
    templates_dir: Path | str | None = None,
) -> tuple[bool, float, bool]:
    """Detect Sol's RNG loading screen via loading_assets and skip_loading_text templates."""
    if frame_bgr is None or frame_bgr.size == 0:
        return (False, 0.0, False)

    t_dir = _resolve_templates_dir(config or {}, templates_dir)
    loading_tpl = _load_template(t_dir / "loading_assets.png")
    skip_tpl = _load_template(t_dir / "skip_loading_text.png")

    loading_score = 0.0
    if loading_tpl is not None:
        loading_crop = _crop_norm_roi(frame_bgr, [0.39, 0.58, 0.14, 0.06])
        loading_score = _match_template_gray_score(loading_crop, loading_tpl)

    skip_score = 0.0
    if skip_tpl is not None:
        skip_crop = _crop_norm_roi(frame_bgr, [0.38, 0.72, 0.24, 0.06])
        skip_score = _match_template_gray_score(skip_crop, skip_tpl)

    has_skip = skip_score >= 0.78
    is_loading = loading_score >= 0.78 or has_skip
    return (is_loading, max(loading_score, skip_score), has_skip)


def _bgr_color_ratio(crop_bgr: np.ndarray, bgr: list[int] | tuple[int, int, int], tol: list[int] | tuple[int, int, int]) -> float:
    if crop_bgr.size == 0:
        return 0.0
    lower = np.array([max(0, int(bgr[i]) - int(tol[i])) for i in range(3)], dtype=np.uint8)
    upper = np.array([min(255, int(bgr[i]) + int(tol[i])) for i in range(3)], dtype=np.uint8)
    mask = cv2.inRange(crop_bgr, lower, upper)
    return float(np.count_nonzero(mask)) / float(mask.size)


def _high_sat_green_ratio(crop_bgr: np.ndarray) -> float:
    if crop_bgr.size == 0:
        return 0.0
    hsv = cv2.cvtColor(crop_bgr, cv2.COLOR_BGR2HSV)
    mask = cv2.inRange(
        hsv,
        np.array([35, 80, 60], dtype=np.uint8),
        np.array([95, 255, 255], dtype=np.uint8),
    )
    return float(np.count_nonzero(mask)) / float(mask.size)


def _high_sat_red_ratio(crop_bgr: np.ndarray) -> float:
    if crop_bgr.size == 0:
        return 0.0
    hsv = cv2.cvtColor(crop_bgr, cv2.COLOR_BGR2HSV)
    mask1 = cv2.inRange(
        hsv,
        np.array([0, 80, 60], dtype=np.uint8),
        np.array([15, 255, 255], dtype=np.uint8),
    )
    mask2 = cv2.inRange(
        hsv,
        np.array([165, 80, 60], dtype=np.uint8),
        np.array([180, 255, 255], dtype=np.uint8),
    )
    mask = cv2.bitwise_or(mask1, mask2)
    return float(np.count_nonzero(mask)) / float(mask.size)


def _white_pixel_ratio(crop_bgr: np.ndarray, min_val: int = 210) -> float:
    if crop_bgr.size == 0:
        return 0.0
    lower = np.array([min_val, min_val, min_val], dtype=np.uint8)
    upper = np.array([255, 255, 255], dtype=np.uint8)
    mask = cv2.inRange(crop_bgr, lower, upper)
    return float(np.count_nonzero(mask)) / float(mask.size)


def _pure_red_ratio(crop_bgr: np.ndarray) -> float:
    """Fraction of pixels with vivid pure red (R >= 165, R - G >= 85, R - B >= 85)."""
    if crop_bgr is None or crop_bgr.size == 0:
        return 0.0
    b = crop_bgr[:, :, 0].astype(np.int16)
    g = crop_bgr[:, :, 1].astype(np.int16)
    r = crop_bgr[:, :, 2].astype(np.int16)
    mask = (r >= 165) & ((r - g) >= 85) & ((r - b) >= 85)
    return float(np.count_nonzero(mask)) / float(b.size)


def _laplacian_var(crop_bgr: np.ndarray) -> float:
    if crop_bgr is None or crop_bgr.size == 0:
        return 0.0
    gray = cv2.cvtColor(crop_bgr, cv2.COLOR_BGR2GRAY)
    return float(cv2.Laplacian(gray, cv2.CV_64F).var())


def _green_potion_ratio(crop_bgr: np.ndarray) -> float:
    """Fraction of pixels with vivid green (G >= 150, G - R >= 45)."""
    if crop_bgr is None or crop_bgr.size == 0:
        return 0.0
    g = crop_bgr[:, :, 1].astype(np.int16)
    r = crop_bgr[:, :, 2].astype(np.int16)
    mask = (g >= 150) & ((g - r) >= 45)
    return float(np.count_nonzero(mask)) / float(g.size)


def _dark_crimson_ratio(crop_bgr: np.ndarray) -> float:
    """Fraction of pixels with dark-crimson / magenta tint typical of Diaboli cards."""
    if crop_bgr is None or crop_bgr.size == 0:
        return 0.0
    b = crop_bgr[:, :, 0].astype(np.int16)
    g = crop_bgr[:, :, 1].astype(np.int16)
    r = crop_bgr[:, :, 2].astype(np.int16)
    mask = (r >= 75) & ((r - g) >= 22) & (r >= b - 15)
    return float(np.count_nonzero(mask)) / float(b.size)


def detect_rage_row_filtered(
    frame_bgr: np.ndarray,
    config: dict[str, Any],
) -> bool:
    """Return True if row 1 of Stella's recipe list shows Rage Potion (red) and not Fortune Potion (green)."""
    if frame_bgr is None or frame_bgr.size == 0:
        return False
    rois = (config or {}).get("rois", {})
    crop = _crop_norm_roi(frame_bgr, rois.get("cauldron_row1_roi", [0.75, 0.27, 0.22, 0.12]))
    if crop.size == 0:
        return False
    return _pure_red_ratio(crop) >= 0.010 and _green_potion_ratio(crop) < 0.015


def detect_rage_recipe_selected(
    frame_bgr: np.ndarray,
    config: dict[str, Any],
) -> bool:
    """Return True if the left cauldron preview panel shows the red Rage Potion icon."""
    if frame_bgr is None or frame_bgr.size == 0:
        return False
    rois = (config or {}).get("rois", {})
    crop = _crop_norm_roi(frame_bgr, rois.get("rage_preview_roi", [0.06, 0.22, 0.20, 0.28]))
    if crop.size == 0:
        return False
    return _pure_red_ratio(crop) >= 0.012 and _green_potion_ratio(crop) < 0.015


def detect_equip_skip_popup(
    frame_bgr: np.ndarray,
    config: dict[str, Any],
    templates_dir: Path | str | None = None,
) -> bool:
    """Detect whether the Equip / Skip aura popup is currently visible."""
    if frame_bgr is None or frame_bgr.size == 0:
        return False

    roi = config["rois"]["popup_buttons_roi"]
    crop = _crop_norm_roi(frame_bgr, roi)
    if crop.size == 0:
        return False

    threshold = float(config.get("template_match_threshold", 0.82))
    t_dir = _resolve_templates_dir(config, templates_dir)
    for tpl_name in ("skip_btn.png", "equip_btn.png"):
        tpl = _load_template(t_dir / tpl_name)
        if tpl is not None and _match_template_score(crop, tpl) >= threshold:
            return True

    green_ratio = _high_sat_green_ratio(crop)
    red_ratio = _high_sat_red_ratio(crop)
    if green_ratio >= 0.35 and red_ratio >= 0.35:
        return True

    # Real Sol's RNG Eon 1 dark-outlined Equip (left) + red-outlined Delete (right) heuristic
    if detect_cauldron_modal_open(frame_bgr, config, templates_dir=templates_dir):
        return False

    ch, cw = crop.shape[:2]
    if ch >= 16 and cw >= 60:
        left_box = crop[:, : int(cw * 0.42)]
        right_box = crop[:, int(cw * 0.58) :]
        rb_b = right_box[:, :, 0].astype(np.int16)
        rb_g = right_box[:, :, 1].astype(np.int16)
        rb_r = right_box[:, :, 2].astype(np.int16)
        right_red_outline = float(
            np.count_nonzero((rb_r >= 150) & ((rb_r - rb_g) >= 70) & ((rb_r - rb_b) >= 70))
        ) / float(rb_b.size)
        right_dark = float(np.count_nonzero(np.max(right_box, axis=2) <= 45)) / float(rb_b.size)
        left_dark = float(np.count_nonzero(np.max(left_box, axis=2) <= 45)) / float(
            left_box.shape[0] * left_box.shape[1]
        )
        right_hi = float(np.count_nonzero(np.max(right_box, axis=2) >= 180)) / float(rb_b.size)
        left_hi = float(np.count_nonzero(np.max(left_box, axis=2) >= 180)) / float(left_box.shape[0] * left_box.shape[1])
        if (
            0.015 <= right_red_outline <= 0.22
            and right_dark >= 0.15
            and left_dark >= 0.15
            and 0.012 <= right_hi <= 0.12
            and 0.010 <= left_hi <= 0.12
        ):
            return True

    return False


def detect_storage_full_warning(
    frame_bgr: np.ndarray,
    config: dict[str, Any],
    templates_dir: Path | str | None = None,
) -> bool:
    """Return True if Sol's RNG '[ Storage Full ]' overwrite-equipped-aura warning modal is visible."""
    if frame_bgr is None or frame_bgr.size == 0:
        return False

    cfg = config or {}
    t_dir = _resolve_templates_dir(cfg, templates_dir)
    header_tpl = _load_template(t_dir / "storage_full_header.png")
    if header_tpl is not None:
        header_crop = _crop_norm_roi(frame_bgr, [0.44, 0.63, 0.12, 0.05])
        if _match_template_gray_score(header_crop, header_tpl) >= 0.80:
            return True

    if frame_bgr.ndim != 3 or frame_bgr.shape[2] < 3:
        return False

    if detect_cauldron_modal_open(
        frame_bgr,
        cfg,
        templates_dir=templates_dir,
        allow_neutral_craft=False,
    ):
        return False

    rois = cfg.get("rois", {})
    modal_roi = rois.get("storage_full_warning_roi", [0.35, 0.56, 0.30, 0.24])
    modal_crop = _crop_norm_roi(frame_bgr, modal_roi)
    if modal_crop.size == 0 or modal_crop.ndim != 3 or modal_crop.shape[2] < 3:
        return False

    m_px = float(modal_crop.shape[0] * modal_crop.shape[1])
    dark_ratio = float(np.count_nonzero(modal_crop.max(axis=2) <= 55)) / m_px
    bright_ratio = float(np.count_nonzero(modal_crop.min(axis=2) >= 180)) / m_px
    if dark_ratio < 0.40 or bright_ratio < 0.015 or _laplacian_var(modal_crop) < 80.0:
        return False

    equip_crop = _crop_norm_roi(frame_bgr, [0.40, 0.745, 0.095, 0.048])
    cancel_crop = _crop_norm_roi(frame_bgr, [0.505, 0.745, 0.095, 0.048])
    if equip_crop.size == 0 or cancel_crop.size == 0:
        return False

    eg = equip_crop[:, :, 1].astype(np.int16)
    er = equip_crop[:, :, 2].astype(np.int16)
    green_ok = float(np.count_nonzero((eg >= 120) & ((eg - er) >= 25))) / float(eg.size) >= 0.02

    cb = cancel_crop[:, :, 0].astype(np.int16)
    cg = cancel_crop[:, :, 1].astype(np.int16)
    cr = cancel_crop[:, :, 2].astype(np.int16)
    blue_ok = float(np.count_nonzero((cb >= 120) & ((cb - cr) >= 25))) / float(cb.size) >= 0.02
    red_ok = float(np.count_nonzero((cr >= 130) & ((cr - cg) >= 35))) / float(cr.size) >= 0.02

    return green_ok and (blue_ok or red_ok)


def _red_foreground_channel(img_bgr: np.ndarray) -> np.ndarray:
    """Extract background-invariant red foreground channel: clip(R - max(G, B), 0, 255)."""
    b = img_bgr[..., 0].astype(np.float32)
    g = img_bgr[..., 1].astype(np.float32)
    r = img_bgr[..., 2].astype(np.float32)
    return np.clip(r - np.maximum(g, b), 0, 255).astype(np.uint8)


def _match_popup_title_score(crop_bgr: np.ndarray, tpl_bgr: np.ndarray) -> float:
    """Match popup title template using both raw BGR and fail-closed red-foreground channel."""
    raw_score = _match_template_score(crop_bgr, tpl_bgr)
    if crop_bgr is None or tpl_bgr is None or crop_bgr.size == 0 or tpl_bgr.size == 0:
        return raw_score

    ch, cw = crop_bgr.shape[:2]
    th, tw = tpl_bgr.shape[:2]
    if ch < th or cw < tw:
        return raw_score

    tpl_rf = _red_foreground_channel(tpl_bgr)
    if float(tpl_rf.max()) >= 60.0 and int(np.count_nonzero(tpl_rf >= 40)) >= 80:
        crop_rf = _red_foreground_channel(crop_bgr)
        res = cv2.matchTemplate(crop_rf, tpl_rf, cv2.TM_CCOEFF_NORMED)
        _, max_val, _, max_loc = cv2.minMaxLoc(res)
        mx, my = int(max_loc[0]), int(max_loc[1])
        patch_rf = crop_rf[my : my + th, mx : mx + tw]
        if (
            patch_rf.size > 0
            and float(patch_rf.max()) >= 60.0
            and float(patch_rf.mean()) >= 0.45 * float(tpl_rf.mean())
        ):
            return max(raw_score, float(max_val))

    return raw_score


def classify_popup_roll(
    frame_bgr: np.ndarray,
    config: dict[str, Any],
    templates_dir: Path | str | None = None,
) -> str:
    """Fail-closed aura classification for Equip/Skip popup.

    ONLY returns ``"disposable"`` when ``rage_roll.png`` or ``diaboli_roll.png``
    exists AND matches ``popup_aura_title_roi`` with score >= ``template_match_threshold``.
    Otherwise ALWAYS returns ``"rare_or_unknown"``.
    """
    if frame_bgr is None or frame_bgr.size == 0:
        return "rare_or_unknown"

    roi = config["rois"]["popup_aura_title_roi"]
    crop = _crop_norm_roi(frame_bgr, roi)
    if crop.size == 0:
        return "rare_or_unknown"

    threshold = float(config.get("template_match_threshold", 0.82))
    t_dir = _resolve_templates_dir(config, templates_dir)

    for tpl_name in ("rage_roll.png", "diaboli_roll.png"):
        tpl = _load_template(t_dir / tpl_name)
        if tpl is not None:
            score = _match_popup_title_score(crop, tpl)
            if score >= threshold:
                return "disposable"

    return "rare_or_unknown"


def _effective_purge_slot_roi(config: dict[str, Any]) -> list[float]:
    base_roi = list(config["rois"]["purge_slot_roi"])
    rx, ry, rw, rh = (float(v) for v in base_roi)
    base_cx = rx + rw * 0.5
    base_cy = ry + rh * 0.5
    target_cx, target_cy = get_purge_slot_coord(config)
    # Shift ROI center to target_cx, target_cy if keep_rage_count or explicit slot changed
    if abs(target_cx - base_cx) > 0.015 or abs(target_cy - base_cy) > 0.015:
        nx = max(0.0, min(1.0 - rw, target_cx - rw * 0.5))
        ny = max(0.0, min(1.0 - rh, target_cy - rh * 0.5))
        return [nx, ny, rw, rh]
    return [rx, ry, rw, rh]


def inspect_storage_slot_at(
    frame_bgr: np.ndarray,
    config: dict[str, Any],
    rx: float,
    ry: float,
    templates_dir: Path | str | None = None,
    target_aura: str = "rage",
) -> SlotState:
    """Inspect a single Storage grid slot centered at normalized (rx, ry)."""
    if frame_bgr is None or frame_bgr.size == 0:
        return SlotState(occupied=False, matches_rage=False)

    base_roi = (config or {}).get("rois", {}).get(
        "purge_slot_roi", [0.6205, 0.3674, 0.0333, 0.0624]
    )
    rw = float(base_roi[2])
    rh = float(base_roi[3])
    nx = max(0.0, min(1.0 - rw, float(rx) - rw * 0.5))
    ny = max(0.0, min(1.0 - rh, float(ry) - rh * 0.5))
    crop = _crop_norm_roi(frame_bgr, [nx, ny, rw, rh])
    if crop.size == 0:
        return SlotState(occupied=False, matches_rage=False)

    colors = (config or {}).get("colors", {})
    empty_spec = colors.get("slot_empty_dark", {"bgr": [30, 24, 20], "tol": [30, 30, 30]})
    empty_ratio = _bgr_color_ratio(crop, empty_spec["bgr"], empty_spec["tol"])
    std_val = float(np.std(crop))
    mean_val = float(np.mean(crop))

    # An empty dark slot has very low variance/mean and high dark pixel ratio
    if (
        (std_val < 9.0 and mean_val < 55.0)
        or (mean_val < 15.0 and std_val < 18.0)
        or (empty_ratio >= 0.88 and std_val < 14.0)
    ):
        return SlotState(occupied=False, matches_rage=False)

    target_key = (target_aura or "rage").strip().lower()
    threshold = float((config or {}).get("template_match_threshold", 0.82))
    t_dir = _resolve_templates_dir(config, templates_dir)
    tpl_name = "diaboli_card.png" if target_key == "diaboli" else "rage_card.png"
    aura_tpl = _load_template(t_dir / tpl_name)
    if aura_tpl is not None:
        pad_x, pad_y = 0.005, 0.008
        sx1 = max(0.0, nx - pad_x)
        sy1 = max(0.0, ny - pad_y)
        sx2 = min(1.0, nx + rw + pad_x)
        sy2 = min(1.0, ny + rh + pad_y)
        tpl_search_crop = _crop_norm_roi(frame_bgr, [sx1, sy1, sx2 - sx1, sy2 - sy1])
        score = _match_template_score(tpl_search_crop, aura_tpl)
        if score >= threshold:
            return SlotState(occupied=True, matches_rage=True)
        # Overlay-resilient red-foreground template fallback
        if (
            tpl_search_crop.shape[0] >= aura_tpl.shape[0]
            and tpl_search_crop.shape[1] >= aura_tpl.shape[1]
        ):
            tpl_rf = _red_foreground_channel(aura_tpl)
            if float(tpl_rf.max()) >= 55.0 and int(np.count_nonzero(tpl_rf >= 35)) >= 40:
                crop_rf = _red_foreground_channel(tpl_search_crop)
                res = cv2.matchTemplate(crop_rf, tpl_rf, cv2.TM_CCOEFF_NORMED)
                _, max_val, _, max_loc = cv2.minMaxLoc(res)
                mx, my = int(max_loc[0]), int(max_loc[1])
                th, tw = aura_tpl.shape[:2]
                patch_rf = crop_rf[my : my + th, mx : mx + tw]
                if (
                    float(max_val) >= threshold
                    and patch_rf.size > 0
                    and float(patch_rf.max()) >= 55.0
                    and float(patch_rf.mean()) >= 0.40 * float(tpl_rf.mean())
                ):
                    return SlotState(occupied=True, matches_rage=True)
        if target_key == "rage" and _pure_red_ratio(crop) >= 0.018 and _green_potion_ratio(crop) < 0.012:
            return SlotState(occupied=True, matches_rage=True)
        return SlotState(occupied=True, matches_rage=False)

    accent_spec = colors.get("rage_card_accent", {"bgr": [55, 75, 225], "tol": [65, 75, 65]})
    bgr_accent_ratio = _bgr_color_ratio(crop, accent_spec["bgr"], accent_spec["tol"])
    red_hsv_ratio = _high_sat_red_ratio(crop)
    pure_red = _pure_red_ratio(crop)
    green_ratio = _green_potion_ratio(crop)
    matches = (
        (pure_red >= 0.012 and green_ratio < 0.015)
        or (bgr_accent_ratio >= 0.06)
        or (red_hsv_ratio >= 0.08)
    )
    if target_key == "diaboli" and not matches:
        matches = _dark_crimson_ratio(crop) >= 0.015 and green_ratio < 0.015
    return SlotState(occupied=True, matches_rage=matches)


def inspect_purge_slot(
    frame_bgr: np.ndarray,
    config: dict[str, Any],
    templates_dir: Path | str | None = None,
    keep_count: int | None = None,
    target_aura: str = "rage",
) -> SlotState:
    """Inspect the target purge slot (#(keep_count + 1)) in Storage."""
    if frame_bgr is None or frame_bgr.size == 0:
        return SlotState(occupied=False, matches_rage=False)

    if keep_count is None:
        roi = _effective_purge_slot_roi(config)
        cx = float(roi[0]) + float(roi[2]) * 0.5
        cy = float(roi[1]) + float(roi[3]) * 0.5
    else:
        cx, cy = get_purge_slot_coord(config, keep_count=int(keep_count))
    return inspect_storage_slot_at(
        frame_bgr, config, cx, cy, templates_dir=templates_dir, target_aura=target_aura
    )


def is_selected_aura_locked(
    frame_bgr: np.ndarray,
    config: dict[str, Any],
    templates_dir: Path | str | None = None,
) -> bool:
    """Return True if the currently selected storage aura displays the locked ('Unlock') badge."""
    if frame_bgr is None or frame_bgr.size == 0:
        return False

    roi = config["rois"]["lock_badge_roi"]
    crop = _crop_norm_roi(frame_bgr, roi)
    if crop.size == 0:
        return False

    colors = config.get("colors", {})
    gold_spec = colors.get("locked_gold_indicator", {"bgr": [40, 190, 245], "tol": [60, 65, 55]})
    gold_ratio = _bgr_color_ratio(crop, gold_spec["bgr"], gold_spec["tol"])
    if gold_ratio >= 0.08:
        return True

    b = crop[:, :, 0].astype(np.int16)
    r = crop[:, :, 2].astype(np.int16)
    threshold = float(config.get("template_match_threshold", 0.82))
    t_dir = _resolve_templates_dir(config, templates_dir)
    lock_tpl = _load_template(t_dir / "locked_badge.png")
    if lock_tpl is not None:
        score = _match_template_score(crop, lock_tpl)
        if score >= threshold:
            return True
        # Fail-closed secondary discriminator on center text width ('Unlock' vs 'Lock') under slight tilt
        ch, cw = crop.shape[:2]
        mid_b = b[int(ch * 0.14) : int(ch * 0.84), int(cw * 0.27) : int(cw * 0.73)]
        mid_r = r[int(ch * 0.14) : int(ch * 0.84), int(cw * 0.27) : int(cw * 0.73)]
        if mid_b.size > 0 and mid_b.shape[1] > 0:
            blue_col_ratio = float(
                np.count_nonzero(np.any((mid_b >= 170) & ((mid_b - mid_r) >= 40), axis=0))
            ) / float(mid_b.shape[1])
            if score >= 0.62 and blue_col_ratio >= 0.34:
                return True
        return False

    bright_blue_ratio = float(np.count_nonzero((b >= 195) & ((b - r) >= 55))) / float(b.size)
    return bright_blue_ratio >= 0.005 and float(np.mean(b)) >= 50.0


def is_craft_button_active(
    frame_bgr: np.ndarray,
    config: dict[str, Any],
) -> bool:
    """Return True if the Cauldron Craft button appears active green."""
    if frame_bgr is None or frame_bgr.size == 0 or frame_bgr.ndim != 3 or frame_bgr.shape[2] < 3:
        return False

    rois = config.get("rois", {})
    roi = rois.get("craft_btn_roi", [0.501, 0.6174, 0.1151, 0.0317])
    crop = _crop_norm_roi(frame_bgr, roi)
    if crop.size == 0:
        return False

    crop_bgr = crop[:, :, :3] if crop.shape[2] > 3 else crop

    # Branch 1: legacy solid green fill
    if float(np.mean(crop_bgr[:, :, 1])) >= 95.0:
        colors = config.get("colors", {})
        green_spec = colors.get("craft_active_green", {"bgr": [100, 195, 45], "tol": [65, 65, 65]})
        bgr_ratio = _bgr_color_ratio(crop_bgr, green_spec["bgr"], green_spec["tol"])
        hsv_ratio = _high_sat_green_ratio(crop_bgr)
        if max(bgr_ratio, hsv_ratio) >= 0.25:
            return True

    # Branch 2: Eon 1 dark translucent box + thin green border (reject blue border)
    px = float(crop_bgr.shape[0] * crop_bgr.shape[1])
    cb = crop_bgr[:, :, 0].astype(np.int16)
    cg = crop_bgr[:, :, 1].astype(np.int16)
    cr = crop_bgr[:, :, 2].astype(np.int16)
    dark_ratio = float(np.count_nonzero(np.max(crop_bgr, axis=2) <= 50)) / px
    green_border = float(np.count_nonzero((cg >= 100) & ((cg - cr) >= 25) & ((cg - cb) >= 25))) / px
    blue_border = float(np.count_nonzero((cb >= 100) & ((cb - cr) >= 20) & ((cb - cg) >= 10))) / px
    if dark_ratio >= 0.35 and green_border >= 0.035 and blue_border < 0.03:
        return True

    return False


_MMACRO_PLAY_BOXES: tuple[tuple[float, float, float, float], ...] = (
    (0.35, 0.65, 0.30, 0.25),
    (0.015, 0.86, 0.26, 0.12),
)


def _runs(indices: np.ndarray, gap: int) -> list[tuple[int, int]]:
    """Group sorted 1-D integer indices into inclusive ``(start, end)`` runs separated by > ``gap``."""
    if indices.size == 0:
        return []
    splits = np.flatnonzero(np.diff(indices) > gap) + 1
    groups = np.split(indices, splits)
    return [(int(g[0]), int(g[-1])) for g in groups]


def _group_mask_blobs(
    mask: np.ndarray,
    origin_x: int,
    origin_y: int,
    row_gap: int,
    col_gap: int,
    min_area: int,
) -> list[tuple[float, float, int, int, int, int, int]]:
    """Group disconnected mask pixels into ``(cx, cy, area, bx, by, bw, bh)`` sorted by ``-area``."""
    if mask is None or mask.size == 0:
        return []
    ys = np.flatnonzero(mask.any(axis=1))
    if ys.size == 0:
        return []

    blobs: list[tuple[float, float, int, int, int, int, int]] = []
    for y0, y1 in _runs(ys, row_gap):
        row_slice = mask[y0 : y1 + 1, :]
        xs = np.flatnonzero(row_slice.any(axis=0))
        for x0, x1 in _runs(xs, col_gap):
            sub_col = row_slice[:, x0 : x1 + 1]
            sub_ys = np.flatnonzero(sub_col.any(axis=1))
            if sub_ys.size == 0:
                continue
            by = int(y0 + sub_ys[0])
            bh = int(sub_ys[-1] - sub_ys[0] + 1)
            bx = int(x0)
            bw = int(x1 - x0 + 1)
            patch = mask[by : by + bh, bx : bx + bw]
            area = int(np.count_nonzero(patch))
            if area < min_area:
                continue
            py_pts, px_pts = np.nonzero(patch)
            cx = float(origin_x + bx + float(px_pts.mean()))
            cy = float(origin_y + by + float(py_pts.mean()))
            blobs.append((cx, cy, area, bx, by, bw, bh))

    blobs.sort(key=lambda b: -b[2])
    return blobs


def find_play_button_mmacro(
    frame_bgr: np.ndarray,
    config: dict[str, Any],
    templates_dir: Path | str | None = None,
) -> tuple[float, float] | None:
    """Locate the Sol's RNG Play button via template or MMacro green-blob mask; returns normalized (rx, ry)."""
    if frame_bgr is None or frame_bgr.size == 0:
        return None

    fh, fw = frame_bgr.shape[:2]
    if fh <= 0 or fw <= 0:
        return None

    rois = config.get("rois", {})
    roi = rois.get("play_btn_roi", [0.015, 0.85, 0.27, 0.13])
    rx0, ry0, rw0, rh0 = (float(v) for v in roi)
    tx1 = max(0, min(fw - 1, int(round(rx0 * fw))))
    ty1 = max(0, min(fh - 1, int(round(ry0 * fh))))
    tx2 = max(tx1 + 1, min(fw, int(round((rx0 + rw0) * fw))))
    ty2 = max(ty1 + 1, min(fh, int(round((ry0 + rh0) * fh))))
    tpl_crop = frame_bgr[ty1:ty2, tx1:tx2]

    threshold = float(config.get("template_match_threshold", 0.82))
    t_dir = _resolve_templates_dir(config, templates_dir)
    play_tpl = _load_template(t_dir / "play_btn.png")
    if play_tpl is not None and tpl_crop.size > 0:
        ch, cw = tpl_crop.shape[:2]
        th, tw = play_tpl.shape[:2]
        if ch >= th and cw >= tw:
            res = cv2.matchTemplate(tpl_crop, play_tpl, cv2.TM_CCOEFF_NORMED)
            _, max_val, _, max_loc = cv2.minMaxLoc(res)
            if float(max_val) >= threshold:
                cx_px = tx1 + max_loc[0] + tw / 2.0
                cy_px = ty1 + max_loc[1] + th / 2.0
                return (cx_px / float(fw), cy_px / float(fh))

    row_gap = max(4, int(round(8 * fh / 1080)))
    col_gap = max(12, int(round(40 * fw / 1920)))
    min_area = max(20, int(150 * (fh * fw) / (1920 * 1080)))
    best_area = 0
    best_norm_center: tuple[float, float] | None = None

    if detect_left_hud_menu(frame_bgr, config, templates_dir)[0]:
        return None

    for idx, (box_x, box_y, box_w, box_h) in enumerate(_MMACRO_PLAY_BOXES):
        x1 = max(0, min(fw - 1, int(round(box_x * fw))))
        y1 = max(0, min(fh - 1, int(round(box_y * fh))))
        x2 = max(x1 + 1, min(fw, int(round((box_x + box_w) * fw))))
        y2 = max(y1 + 1, min(fh, int(round((box_y + box_h) * fh))))
        crop = frame_bgr[y1:y2, x1:x2]
        if crop.size == 0:
            continue

        a = crop.astype(np.int32)
        g = a[..., 1]
        kg = g / 255.0
        green_mask = (
            (g >= 150)
            & (np.abs(a[..., 2] - 126.0 * kg) <= 35)
            & (np.abs(a[..., 0] - 145.0 * kg) <= 35)
        )
        if idx == 1:
            b = a[..., 0]
            kb = b / 255.0
            blue_mask = (
                (b >= 170)
                & ((b - a[..., 2]) >= 65)
                & (np.abs(a[..., 1] - 124.0 * kb) <= 45)
                & (np.abs(a[..., 2] - 95.0 * kb) <= 45)
            )
            crop_area = crop.shape[0] * crop.shape[1]
            max_area = 0.45 * crop_area
            if np.any(blue_mask):
                blue_blobs = _group_mask_blobs(blue_mask, x1, y1, row_gap, col_gap, min_area)
                for cx, cy, area, bx, by, bw, bh in blue_blobs:
                    if area > max_area:
                        continue
                    inside = blue_mask[by : by + bh, bx : bx + bw]
                    above = blue_mask[max(0, by - 3 * bh) : max(0, by - bh // 2), bx : bx + bw]
                    if not inside.size or (above.size and float(above.mean()) * 3.0 > float(inside.mean())):
                        continue
                    return (cx / float(fw), cy / float(fh))
            mask = green_mask | blue_mask
        else:
            mask = green_mask
        if not np.any(mask):
            continue

        crop_area = crop.shape[0] * crop.shape[1]
        max_area = 0.45 * crop_area
        blobs = _group_mask_blobs(mask, x1, y1, row_gap, col_gap, min_area)
        for cx, cy, area, bx, by, bw, bh in blobs:
            if area > max_area or area <= best_area:
                continue
            if idx == 0 and (bw <= 0 or bh <= 0 or (area / float(bw * bh)) < 0.12):
                continue
            inside = mask[by : by + bh, bx : bx + bw]
            above = mask[max(0, by - 3 * bh) : max(0, by - bh // 2), bx : bx + bw]
            if not inside.size or (above.size and float(above.mean()) * 3.0 > float(inside.mean())):
                continue
            best_area = area
            best_norm_center = (cx / float(fw), cy / float(fh))
            break

    return best_norm_center


def detect_play_button(
    frame_bgr: np.ndarray,
    config: dict[str, Any],
    templates_dir: Path | str | None = None,
) -> bool:
    """Return True if the Sol's RNG title-screen Play button is visible."""
    return find_play_button_mmacro(frame_bgr, config, templates_dir) is not None


def is_auto_roll_enabled(
    frame_bgr: np.ndarray,
    config: dict[str, Any],
    templates_dir: Path | str | None = None,
) -> bool | None:
    """Return True if Auto Roll is ON, False if HUD button is dark/OFF, or None if indeterminate."""
    if frame_bgr is None or frame_bgr.size == 0:
        return None

    rois = config.get("rois", {})
    roi = rois.get("auto_roll_roi", [0.335, 0.885, 0.118, 0.055])
    crop = _crop_norm_roi(frame_bgr, roi)
    if crop.size == 0:
        return None

    threshold = float(config.get("template_match_threshold", 0.82))
    t_dir = _resolve_templates_dir(config, templates_dir)
    on_tpl = _load_template(t_dir / "auto_roll_on.png")
    if on_tpl is not None and _match_template_score(crop, on_tpl) >= threshold:
        return True

    green_threshold = 0.08
    ch, cw = crop.shape[:2]
    if cw >= 160 and ch >= 40:
        gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY).astype(np.int16)
        l_band = gray[int(ch * 0.34) : int(ch * 0.76), int(cw * 0.595) : int(cw * 0.714)]
        r_band = gray[int(ch * 0.34) : int(ch * 0.76), int(cw * 0.714) : int(cw * 0.815)]
        if l_band.size > 0 and r_band.size > 0:
            c_left = int(np.count_nonzero((l_band - int(np.median(l_band))) >= 55))
            c_right = int(np.count_nonzero((r_band - int(np.median(r_band))) >= 55))
            if c_left >= 60 and c_right >= 60:
                if c_right > c_left:
                    return True
                if c_right <= int(c_left * 0.85):
                    return False
            if c_left < 20 and c_right < 20:
                green_threshold = 0.80

    if _high_sat_green_ratio(crop) >= green_threshold:
        return True

    if float(np.mean(crop)) < 110.0 and float(np.std(crop)) >= 8.0:
        return False

    return None


def detect_disconnect_dialog(
    frame_bgr: np.ndarray,
    config: dict[str, Any],
    templates_dir: Path | str | None = None,
) -> bool:
    """Return True if a Roblox disconnect / idle kick modal dialog is visible."""
    if frame_bgr is None or frame_bgr.size == 0:
        return False

    rois = config.get("rois", {})
    modal_roi = rois.get("disconnect_modal_roi", [0.34, 0.34, 0.32, 0.32])
    crop = _crop_norm_roi(frame_bgr, modal_roi)
    if crop.size == 0:
        return False

    threshold = float(config.get("template_match_threshold", 0.82))
    t_dir = _resolve_templates_dir(config, templates_dir)
    disc_tpl = _load_template(t_dir / "disconnect_dialog.png")
    if disc_tpl is not None and _match_template_score(crop, disc_tpl) >= threshold:
        return True

    b = crop[:, :, 0]
    g = crop[:, :, 1]
    r = crop[:, :, 2]
    cmin = np.minimum(np.minimum(b, g), r)
    cmax = np.maximum(np.maximum(b, g), r)
    neutral_dark = (cmin >= 35) & (cmax <= 80) & ((cmax - cmin) <= 14)
    modal_ratio = float(np.count_nonzero(neutral_dark)) / float(neutral_dark.size)
    if modal_ratio < 0.45:
        return False

    btn_roi = rois.get("disconnect_btn_roi", [0.38, 0.54, 0.24, 0.09])
    btn_crop = _crop_norm_roi(frame_bgr, btn_roi)
    if btn_crop.size == 0:
        return False
    return _white_pixel_ratio(btn_crop, 210) >= 0.10


def detect_cauldron_modal_open(
    frame_bgr: np.ndarray,
    config: dict[str, Any],
    templates_dir: Path | str | None = None,
    *,
    allow_neutral_craft: bool = True,
) -> bool:
    """Return True if Stella's Cauldron crafting modal appears to be open."""
    if (
        frame_bgr is None
        or frame_bgr.size == 0
        or frame_bgr.ndim != 3
        or frame_bgr.shape[2] < 3
    ):
        return False

    rois = config.get("rois", {})
    add_roi = rois.get("add_everything_roi", [0.38, 0.60, 0.13, 0.07])
    add_crop = _crop_norm_roi(frame_bgr, add_roi)

    threshold = float(config.get("template_match_threshold", 0.82))
    t_dir = _resolve_templates_dir(config, templates_dir)
    add_tpl = _load_template(t_dir / "add_everything_btn.png")
    if add_tpl is not None:
        if _match_template_score(add_crop, add_tpl) >= threshold:
            return True
        if _match_template_score(frame_bgr, add_tpl) >= threshold:
            return True

    craft_roi = rois.get("craft_btn_roi", [0.5026, 0.6130, 0.1245, 0.0407])
    craft_crop = _crop_norm_roi(frame_bgr, craft_roi)
    craft_blue_ratio = (
        _bgr_color_ratio(craft_crop, [188, 117, 83], [45, 45, 45])
        if craft_crop.size > 0
        else 0.0
    )
    craft_active_or_blue = is_craft_button_active(frame_bgr, config) or craft_blue_ratio >= 0.06

    craft_neutral_disabled = False
    if allow_neutral_craft and not craft_active_or_blue and craft_crop.size > 0:
        c_max = craft_crop.max(axis=2)
        c_min = craft_crop.min(axis=2)
        c_px = float(c_max.size)
        neutral_ratio = float(np.count_nonzero((c_max - c_min) <= 28)) / c_px
        bright_text_ratio = float(np.count_nonzero(c_max >= 140)) / c_px
        mid_dark_ratio = float(np.count_nonzero((c_min >= 25) & (c_max <= 110))) / c_px
        dark_fill_ratio = float(np.count_nonzero(c_max <= 110)) / c_px
        craft_neutral_disabled = (
            float(np.mean(craft_crop)) <= 95.0
            and neutral_ratio >= 0.55
            and float(np.std(craft_crop)) >= 8.0
            and bright_text_ratio >= 0.010
            and (mid_dark_ratio >= 0.10 or dark_fill_ratio >= 0.70)
            and _laplacian_var(craft_crop) >= 80.0
        )

    if not (craft_active_or_blue or craft_neutral_disabled):
        return False

    if add_crop.size == 0:
        return False
    add_max = add_crop.max(axis=2)
    add_min = add_crop.min(axis=2)
    add_dark_mid_ratio = float(np.count_nonzero(add_max <= 130)) / float(add_max.size)
    non_green_ratio = float(
        np.count_nonzero((add_crop[:, :, 1].astype(np.int16) - add_crop[:, :, 2].astype(np.int16)) < 20)
    ) / float(add_crop.shape[0] * add_crop.shape[1])
    if float(np.std(add_crop)) < 12.0 or add_dark_mid_ratio < 0.25 or non_green_ratio < 0.70:
        return False
    if craft_neutral_disabled:
        if _laplacian_var(add_crop) < 80.0:
            return False
        add_mid_ratio = float(np.count_nonzero((add_min >= 25) & (add_max <= 110))) / float(add_max.size)
        if add_mid_ratio < 0.10 and add_dark_mid_ratio < 0.70:
            return False

    def _header_matches(roi: list[float] | tuple[float, ...]) -> bool:
        hdr = _crop_norm_roi(frame_bgr, roi)
        if hdr.size == 0:
            return False
        hdr_mean = float(np.mean(hdr))
        if craft_neutral_disabled and hdr_mean < 12.0:
            return False
        h_neutral = float(
            np.count_nonzero((hdr.max(axis=2) - hdr.min(axis=2)) <= 22)
        ) / float(hdr.shape[0] * hdr.shape[1])
        return hdr_mean < 95.0 and h_neutral >= 0.60

    header_roi = rois.get("modal_header_roi", [0.39, 0.34, 0.23, 0.05])
    if _header_matches(header_roi):
        return True
    if craft_neutral_disabled and "modal_header_roi" not in rois:
        return _header_matches([0.39, 0.36, 0.23, 0.05])
    return False


def detect_daily_rewards_popup(
    frame_bgr: np.ndarray,
    config: dict[str, Any],
) -> bool:
    """Return True if the Daily Rewards popup appears to be open."""
    if frame_bgr is None or frame_bgr.size == 0:
        return False

    rois = config.get("rois", {}) if isinstance(config, dict) else {}

    close_roi = rois.get("daily_rewards_close_roi", [0.722, 0.346, 0.024, 0.028])
    close_crop = _crop_norm_roi(frame_bgr, close_roi)
    if close_crop.size == 0:
        return False
    cx_min = close_crop.min(axis=2)
    cx_max = close_crop.max(axis=2)
    close_white_ratio = float(np.count_nonzero(cx_min >= 190)) / float(cx_min.size)
    close_dark_ratio = float(np.count_nonzero(cx_max <= 90)) / float(cx_max.size)
    if close_white_ratio < 0.04 or close_dark_ratio < 0.40:
        return False

    claim_roi = rois.get("daily_rewards_claim_roi", [0.42, 0.58, 0.16, 0.06])
    claim_crop = _crop_norm_roi(frame_bgr, claim_roi)
    if claim_crop.size == 0:
        return False
    claim_green = _high_sat_green_ratio(claim_crop) >= 0.08
    cm_min = claim_crop.min(axis=2)
    cm_max = claim_crop.max(axis=2)
    claim_dark_ratio = float(np.count_nonzero(cm_max <= 95)) / float(cm_max.size)
    claim_white_ratio = float(np.count_nonzero(cm_min >= 190)) / float(cm_min.size)
    claim_dark_btn = (
        claim_dark_ratio >= 0.30
        and claim_white_ratio >= 0.015
        and float(np.std(claim_crop)) >= 18.0
    )
    if not (claim_green or claim_dark_btn):
        return False

    title_roi = rois.get("daily_rewards_title_roi", [0.40, 0.34, 0.20, 0.06])
    title_crop = _crop_norm_roi(frame_bgr, title_roi)
    if title_crop.size == 0:
        return False
    return float(np.std(title_crop)) >= 12.0


def detect_collection_open(
    frame_bgr: np.ndarray,
    config: dict[str, Any],
) -> bool:
    """1:1 port of MMacro ``collection_open()`` detecting horizontal separator lines."""
    if frame_bgr is None or frame_bgr.size == 0:
        return False

    rois = config.get("rois", {})
    roi = rois.get("collection_scroll_roi", [0.0203, 0.1435, 0.2000, 0.8009])
    crop = _crop_norm_roi(frame_bgr, roi)
    if crop.size == 0:
        return False

    h, w = crop.shape[:2]
    x_start = w // 20
    x_end = max(x_start + 1, w - w // 20)
    sub = crop[(h * 2) // 5 : h, x_start:x_end]
    if sub.size == 0:
        return False

    v = sub.astype(np.int32).min(axis=2)
    if v.shape[0] < 6 or v.shape[1] < 4:
        return False

    line = (v[2:-2] >= v[:-4] + 30) & (v[2:-2] >= v[4:] + 30)
    return int((line.mean(axis=1) >= 0.8).sum()) >= 3


def detect_storage_ui_open(
    frame_bgr: np.ndarray,
    config: dict[str, Any],
) -> bool:
    """Return True when the Aura Storage modal header and close X are visible."""
    if frame_bgr is None or frame_bgr.size == 0:
        return False

    rois = (config or {}).get("rois", {})
    header_crop = _crop_norm_roi(
        frame_bgr,
        rois.get("storage_header_roi", [0.44, 0.26, 0.14, 0.035]),
    )
    close_x_crop = _crop_norm_roi(
        frame_bgr,
        rois.get("storage_close_x_roi", [0.723, 0.262, 0.026, 0.028]),
    )
    if header_crop.size == 0 or close_x_crop.size == 0:
        return False

    hdr_total = float(header_crop.shape[0] * header_crop.shape[1])
    hdr_dark = float(np.count_nonzero(header_crop.max(axis=2) <= 55)) / hdr_total
    hdr_bright = float(np.count_nonzero(header_crop.min(axis=2) >= 180)) / hdr_total
    hdr_ok = hdr_dark >= 0.45 and hdr_bright >= 0.04 and _laplacian_var(header_crop) >= 500.0

    cx_total = float(close_x_crop.shape[0] * close_x_crop.shape[1])
    cx_dark = float(np.count_nonzero(close_x_crop.max(axis=2) <= 55)) / cx_total
    cx_bright = float(np.count_nonzero(close_x_crop.min(axis=2) >= 180)) / cx_total
    cx_ok = cx_dark >= 0.50 and cx_bright >= 0.02 and _laplacian_var(close_x_crop) >= 200.0

    return hdr_ok and cx_ok


def detect_invalid_link_dialog(
    frame_bgr: np.ndarray,
    config: dict[str, Any],
) -> bool:
    """Return True if Roblox Desktop App's centered white 'Invalid Link' modal card is visible."""
    if frame_bgr is None or frame_bgr.size == 0:
        return False

    cfg = config or {}
    rois = cfg.get("rois", {})
    card = _crop_norm_roi(frame_bgr, rois.get("invalid_link_card_roi", [0.41, 0.43, 0.18, 0.14]))
    btn = _crop_norm_roi(frame_bgr, rois.get("invalid_link_btn_roi", [0.425, 0.54, 0.15, 0.04]))
    backdrop = _crop_norm_roi(frame_bgr, rois.get("invalid_link_backdrop_roi", [0.15, 0.35, 0.20, 0.25]))
    if card.size == 0 or btn.size == 0 or backdrop.size == 0:
        return False

    if _white_pixel_ratio(card, 225) < 0.55:
        return False

    btn_dark_ratio = float(np.count_nonzero(btn.max(axis=2) <= 75)) / float(btn.shape[0] * btn.shape[1])
    if btn_dark_ratio < 0.40:
        return False

    return float(np.mean(backdrop)) < 75.0


def detect_chat_open(
    frame_bgr: np.ndarray,
    config: dict[str, Any],
) -> bool:
    """Detect whether the Roblox chat panel is open via MMacro's lit-icon check or chat_box_roi fallback."""
    if frame_bgr is None or frame_bgr.size == 0:
        return False

    cfg = config or {}
    fh, fw = frame_bgr.shape[:2]
    coords = cfg.get("coords", {})
    rx, ry = coords.get("chat_toggle_btn", [0.0727, 0.0315])
    cx = int(round(float(rx) * fw))
    cy = int(round(float(ry) * fh))
    r = max(4, int(round(12 * fh / 1080)))
    px1 = max(0, cx - r)
    py1 = max(0, cy - r)
    px2 = min(fw, cx + r + 1)
    py2 = min(fh, cy + r + 1)
    if px2 > px1 and py2 > py1:
        patch = frame_bgr[py1:py2, px1:px2]
        if float((patch.min(axis=2) > 200).mean()) >= 0.25:
            return True

    if detect_collection_open(frame_bgr, cfg) or detect_cauldron_ui_open(frame_bgr, cfg):
        return False

    rois = cfg.get("rois", {})
    roi = rois.get("chat_box_roi", [0.008, 0.055, 0.26, 0.24])
    crop = _crop_norm_roi(frame_bgr, roi)
    if crop.size == 0:
        return False

    cmax = crop.max(axis=2)
    cmin = crop.min(axis=2)
    dark_ratio = float(np.count_nonzero(cmax <= 75)) / float(cmax.size)
    text_ratio = float(np.count_nonzero(cmin >= 190)) / float(cmin.size)
    std_val = float(np.std(crop))
    return dark_ratio >= 0.35 and std_val >= 12.0 and text_ratio >= 0.015


def detect_cauldron_ui_open(
    frame_bgr: np.ndarray,
    config: dict[str, Any],
    templates_dir: Path | str | None = None,
) -> bool:
    """Return True if Stella's Cauldron modal or recipe sidebar/close UI is open."""
    if frame_bgr is None or frame_bgr.size == 0:
        return False

    if detect_cauldron_modal_open(frame_bgr, config, templates_dir):
        return True

    rois = config.get("rois", {})
    close_roi = rois.get("cauldron_close_roi", [0.945, 0.145, 0.04, 0.04])
    close_crop = _crop_norm_roi(frame_bgr, close_roi)
    if close_crop.size > 0 and _high_sat_red_ratio(close_crop) >= 0.12:
        return True

    close_x_crop = _crop_norm_roi(
        frame_bgr,
        rois.get("cauldron_close_x_roi", [0.953, 0.153, 0.025, 0.030]),
    )
    recipe_btn_crop = _crop_norm_roi(
        frame_bgr,
        rois.get("cauldron_open_recipe_dark_roi", [0.055, 0.735, 0.115, 0.055]),
    )
    workshop_header_crop = _crop_norm_roi(
        frame_bgr,
        rois.get("cauldron_header_roi", [0.76, 0.155, 0.18, 0.035]),
    )

    close_x_ok = False
    if close_x_crop.size > 0:
        cx_min = close_x_crop.min(axis=2)
        cx_max = close_x_crop.max(axis=2)
        close_x_ok = (
            float(np.count_nonzero(cx_min >= 180)) / float(cx_min.size) >= 0.035
            and float(np.count_nonzero(cx_max <= 65)) / float(cx_max.size) >= 0.50
        )

    recipe_btn_ok = False
    if recipe_btn_crop.size > 0:
        rb_min = recipe_btn_crop.min(axis=2)
        rb_max = recipe_btn_crop.max(axis=2)
        recipe_btn_ok = (
            float(np.count_nonzero(rb_max <= 45)) / float(rb_max.size) >= 0.55
            and float(np.count_nonzero(rb_min >= 115)) / float(rb_min.size) >= 0.010
        )

    workshop_header_ok = False
    if workshop_header_crop.size > 0:
        wh_min = workshop_header_crop.min(axis=2)
        wh_max = workshop_header_crop.max(axis=2)
        workshop_header_ok = (
            float(np.count_nonzero(wh_max <= 55)) / float(wh_max.size) >= 0.50
            and float(np.count_nonzero(wh_min >= 140)) / float(wh_min.size) >= 0.012
        )

    if close_x_ok and (recipe_btn_ok or workshop_header_ok):
        return True

    return False


def detect_in_game_hud(
    frame_bgr: np.ndarray,
    config: dict[str, Any],
    templates_dir: Path | str | None = None,
) -> bool:
    """Return True when the in-game Sol's RNG HUD is active (rejecting blank, Play, and Invalid Link screens)."""
    if frame_bgr is None or frame_bgr.size == 0:
        return False

    cfg = config or {}
    if detect_invalid_link_dialog(frame_bgr, cfg):
        return False
    if find_play_button_mmacro(frame_bgr, cfg, templates_dir) is not None:
        return False
    if detect_loading_screen(frame_bgr, cfg, templates_dir)[0]:
        return False

    if detect_left_hud_menu(frame_bgr, cfg, templates_dir)[0]:
        return True

    if is_auto_roll_enabled(frame_bgr, cfg, templates_dir) is True:
        return True
    if is_craft_button_active(frame_bgr, cfg) and detect_cauldron_modal_open(
        frame_bgr, cfg, templates_dir
    ):
        return True

    rois = cfg.get("rois", {})
    left_hud = _crop_norm_roi(frame_bgr, rois.get("left_hud_roi", [0.004, 0.34, 0.035, 0.16]))
    ar_crop = _crop_norm_roi(frame_bgr, rois.get("auto_roll_roi", [0.335, 0.885, 0.118, 0.055]))
    if left_hud.size == 0 or ar_crop.size == 0:
        return False

    lh_total = float(left_hud.shape[0] * left_hud.shape[1])
    lh_dark_ratio = float(np.count_nonzero(left_hud.max(axis=2) <= 75)) / lh_total
    lh_bright_ratio = float(np.count_nonzero(left_hud.min(axis=2) >= 180)) / lh_total
    left_hud_ok = (
        lh_dark_ratio >= 0.20
        and lh_bright_ratio >= 0.04
        and float(np.std(left_hud)) >= 22.0
        and _laplacian_var(left_hud) >= 80.0
    )

    ar_total = float(ar_crop.shape[0] * ar_crop.shape[1])
    ar_bright_ratio = float(np.count_nonzero(ar_crop.min(axis=2) >= 170)) / ar_total
    auto_roll_btn_ok = (
        float(np.mean(ar_crop)) < 110.0
        and float(np.std(ar_crop)) >= 12.0
        and ar_bright_ratio >= 0.03
        and _laplacian_var(ar_crop) >= 80.0
    )

    return left_hud_ok and auto_roll_btn_ok


_WINRT_OCR_PS_SCRIPT = """
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
})[0]
function Await($WinRtTask, $ResultType) {
    $asTask = $asTaskGeneric.MakeGenericMethod($ResultType)
    $netTask = $asTask.Invoke($null, @($WinRtTask))
    $netTask.Wait(-1) | Out-Null
    return $netTask.Result
}
[Windows.Storage.StorageFile, Windows.Storage, ContentType=WindowsRuntime] | Out-Null
[Windows.Storage.Streams.IRandomAccessStream, Windows.Storage.Streams, ContentType=WindowsRuntime] | Out-Null
[Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics.Imaging, ContentType=WindowsRuntime] | Out-Null
[Windows.Graphics.Imaging.SoftwareBitmap, Windows.Graphics.Imaging, ContentType=WindowsRuntime] | Out-Null
[Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType=WindowsRuntime] | Out-Null
[Windows.Media.Ocr.OcrResult, Windows.Foundation, ContentType=WindowsRuntime] | Out-Null

$file = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync($env:CPMACRO_OCR_IMG)) ([Windows.Storage.StorageFile])
$stream = Await ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
$decoder = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
$bitmap = Await ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
$engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
$result = Await ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
$lines = @()
foreach ($line in $result.Lines) {
    $minY = 1e9; $maxY = 0.0
    foreach ($w in $line.Words) {
        $r = $w.BoundingRect
        if ($r.Y -lt $minY) { $minY = [double]$r.Y }
        if (($r.Y + $r.Height) -gt $maxY) { $maxY = [double]($r.Y + $r.Height) }
    }
    if ($line.Words.Count -gt 0) {
        $lines += @{ text = $line.Text; y1 = $minY; y2 = $maxY }
    }
}
$lines | ConvertTo-Json -Compress
""".strip()


def detect_aura_filter_row_state(
    frame_bgr: np.ndarray,
    row_ry: float,
    config: dict[str, Any],
) -> str:
    """Classify an Aura Filter row's status ('keep' | 'skip' | 'disabled' | 'unknown')."""
    if frame_bgr is None or frame_bgr.size == 0:
        return "unknown"
    ry = float(row_ry)
    if not (0.0 <= ry <= 1.0):
        return "unknown"

    y1 = max(0.0, ry - 0.012)
    rh = min(0.024, 1.0 - y1)
    if rh <= 0.004:
        return "unknown"

    pill_crop = _crop_norm_roi(frame_bgr, [0.6021, y1, 0.0677, rh])
    mag_crop = _crop_norm_roi(frame_bgr, [0.6740, y1, 0.0177, rh])
    if pill_crop.size == 0 or mag_crop.size == 0:
        return "unknown"

    p_b, p_g, p_r = (float(v) for v in pill_crop.mean(axis=(0, 1)))
    m_b, m_g, m_r = (float(v) for v in mag_crop.mean(axis=(0, 1)))

    # Keep ON: green pill (~[17, 36, 18]) + bright green magnet (~[52, 107, 57])
    if (m_g >= 75.0 and (m_g - m_r) >= 20.0 and (m_g - m_b) >= 20.0) or (
        (p_g - p_r) >= 6.0 and (p_g - p_b) >= 6.0 and m_g > m_r + 10.0
    ):
        return "keep"

    # Skip OFF: reddish pill (~[20, 19, 32]) + bright red magnet (~[68, 57, 112])
    if (m_r >= 80.0 and (m_r - m_g) >= 20.0 and (m_r - m_b) >= 20.0) or (
        (p_r - p_g) >= 5.0 and (p_r - p_b) >= 5.0 and m_r > m_g + 10.0
    ):
        return "skip"

    # Disabled: neutral gray pill (~[52, 50, 48])
    p_spread = max(p_b, p_g, p_r) - min(p_b, p_g, p_r)
    if p_spread <= 12.0 and ((p_b + p_g + p_r) / 3.0) >= 35.0:
        return "disabled"

    return "unknown"


def _ocr_aura_filter_lines(crop_bgr: np.ndarray) -> list[tuple[str, float, float]]:
    """Run Windows WinRT OCR on a 2x-upscaled red-boosted crop, returning [(text, y1_px, y2_px)]."""
    if sys.platform != "win32" or crop_bgr is None or crop_bgr.size == 0:
        return []

    gray = cv2.cvtColor(crop_bgr, cv2.COLOR_BGR2GRAY)
    r_boost = np.clip(crop_bgr[:, :, 2].astype(np.float32) * 3.5, 0.0, 255.0).astype(np.uint8)
    boosted = np.maximum(
        np.clip(gray.astype(np.float32) * 2.5, 0.0, 255.0).astype(np.uint8),
        r_boost,
    )
    upscaled = cv2.resize(boosted, None, fx=2.0, fy=2.0, interpolation=cv2.INTER_CUBIC)

    fd, tmp_path = tempfile.mkstemp(prefix="cpmacro_af_ocr_", suffix=".png")
    os.close(fd)
    try:
        if not cv2.imwrite(tmp_path, upscaled):
            return []
        creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        proc = subprocess.run(
            [
                "powershell.exe",
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-Command",
                _WINRT_OCR_PS_SCRIPT,
            ],
            env={**os.environ, "CPMACRO_OCR_IMG": tmp_path},
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
            creationflags=creation_flags,
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            return []
        raw = json.loads(proc.stdout.strip())
        if isinstance(raw, dict):
            raw = [raw]
        if not isinstance(raw, list):
            return []
        out: list[tuple[str, float, float]] = []
        for item in raw:
            if not isinstance(item, dict):
                continue
            txt = str(item.get("text") or "").strip()
            if not txt:
                continue
            out.append((txt, float(item.get("y1", 0.0)), float(item.get("y2", 0.0))))
        return out
    except Exception:
        return []
    finally:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass


def _aura_filter_line_matches(line_text: str, target_name: str) -> bool:
    tl = target_name.strip().lower()
    ll = line_text.strip().lower()
    if not tl or not ll or ":" in ll:
        return False
    if tl == "rage":
        return ("rage" in ll or "roge" in ll) and "heated" not in ll
    if tl == "diaboli":
        return ("diaboli" in ll or "dioboli" in ll or "nioboli" in ll) and "void" not in ll
    return tl in ll


def find_aura_filter_row_y(
    frame_bgr: np.ndarray,
    target_name: str,
    config: dict[str, Any],
) -> float | None:
    """Locate standalone ``target_name`` row inside Aura Filter and return full-frame normalized ry."""
    if frame_bgr is None or frame_bgr.size == 0 or not str(target_name or "").strip():
        return None
    rois = (config or {}).get("rois", {})
    list_roi = rois.get("aura_filter_list_roi", [0.3050, 0.3400, 0.2200, 0.3500])
    crop = _crop_norm_roi(frame_bgr, list_roi)
    if crop.size == 0:
        return None

    lines = _ocr_aura_filter_lines(crop)
    if not lines:
        return None

    roi_ry = float(list_roi[1])
    roi_rh = float(list_roi[3])
    crop_h = float(crop.shape[0])
    for txt, y1_up, y2_up in lines:
        if _aura_filter_line_matches(txt, target_name):
            cy_crop = ((y1_up + y2_up) * 0.5) / 2.0
            full_ry = roi_ry + (cy_crop / crop_h) * roi_rh
            return max(0.0, min(1.0, float(full_ry)))
    return None


def inspect_cauldron_ingredient_row(
    frame_bgr: np.ndarray,
    row_y: float,
    config: dict[str, Any] | None = None,
) -> str:
    """Inspect a cauldron ingredient row via pure OpenCV (0 OCR) pixel ratios.

    Returns ``"full"``, ``"not_full"``, or ``"unknown"``.
    """
    if frame_bgr is None or frame_bgr.size == 0 or frame_bgr.ndim != 3 or frame_bgr.shape[2] < 3:
        return "unknown"

    _ = config
    ry = float(row_y)
    check_crop = _crop_norm_roi(frame_bgr, [0.4896, ry, 0.0365, 0.0324])
    add_crop = _crop_norm_roi(frame_bgr, [0.5625, ry + 0.0037, 0.0495, 0.0222])
    if check_crop.size == 0 or add_crop.size == 0:
        return "unknown"

    cb = check_crop[:, :, 0].astype(np.int16)
    cg = check_crop[:, :, 1].astype(np.int16)
    cr = check_crop[:, :, 2].astype(np.int16)
    green_mask = (cg >= 100) & ((cg - cr) >= 25) & ((cg - cb) >= 25)
    green_ratio = float(np.count_nonzero(green_mask)) / float(cg.size)

    add_bgr = add_crop[:, :, :3]
    ab = add_bgr[:, :, 0]
    ag = add_bgr[:, :, 1]
    ar = add_bgr[:, :, 2]
    white_mask = (ab > 180) & (ag > 180) & (ar > 180)
    white180_ratio = float(np.count_nonzero(white_mask)) / float(ab.size)
    max_bgr = int(add_bgr.max())

    if green_ratio >= 0.015 and white180_ratio <= 0.015 and max_bgr <= 130:
        return "full"
    if green_ratio < 0.010 and white180_ratio >= 0.035 and max_bgr >= 180:
        return "not_full"
    return "unknown"


def inspect_cauldron_ingredients(
    frame_bgr: np.ndarray,
    row_ys: list[float] | tuple[float, ...],
    config: dict[str, Any] | None = None,
) -> dict[float, str]:
    """Inspect multiple cauldron ingredient rows and map each ``row_y`` to its state."""
    return {
        row_y: inspect_cauldron_ingredient_row(frame_bgr, row_y, config)
        for row_y in row_ys
    }
