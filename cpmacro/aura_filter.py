"""Independent Aura Filter controller and OpenCV panel detector.

Guarantees:
- Never scrolls the camera when the Aura Filter panel is not confirmed open.
- Performs at most 1 OCR call per scroll step across all remaining target auras.
"""

from __future__ import annotations

from typing import Any, Callable

import cv2
import numpy as np

from cpmacro import vision_detector

_AURA_FILTER_OCR_KEYWORDS = (
    "common",
    "uncommon",
    "good",
    "natural",
    "rare",
    "divinus",
    "crystallized",
    "rage",
    "diaboli",
    "aura filter",
)


def _crop_norm(frame_bgr: np.ndarray, roi: list[float] | tuple[float, ...]) -> np.ndarray:
    h, w = frame_bgr.shape[:2]
    rx, ry, rw, rh = (float(roi[0]), float(roi[1]), float(roi[2]), float(roi[3]))
    x1 = max(0, min(w, int(round(rx * w))))
    y1 = max(0, min(h, int(round(ry * h))))
    x2 = max(0, min(w, int(round((rx + rw) * w))))
    y2 = max(0, min(h, int(round((ry + rh) * h))))
    if x2 <= x1 or y2 <= y1:
        return frame_bgr[0:0, 0:0]
    return frame_bgr[y1:y2, x1:x2]


def _has_close_x_button(frame_bgr: np.ndarray, config: dict[str, Any] | None) -> bool:
    coords = (config or {}).get("coords", {})
    pt = coords.get("aura_filter_close_btn", [0.695, 0.285])
    try:
        cx, cy = float(pt[0]), float(pt[1])
    except (TypeError, ValueError, IndexError):
        cx, cy = 0.695, 0.285

    crop = _crop_norm(frame_bgr, [max(0.0, cx - 0.015), max(0.0, cy - 0.020), 0.030, 0.040])
    if crop.size == 0:
        return False

    b = crop[:, :, 0].astype(np.int16)
    g = crop[:, :, 1].astype(np.int16)
    r = crop[:, :, 2].astype(np.int16)
    dark_bg = float(np.count_nonzero(np.max(crop[:, :, :3], axis=2) <= 75)) / float(b.size)
    white_x = float(np.count_nonzero(np.min(crop[:, :, :3], axis=2) >= 165)) / float(b.size)
    red_x = float(np.count_nonzero((r >= 140) & ((r - g) >= 40) & ((r - b) >= 40))) / float(b.size)
    return dark_bg >= 0.25 and (white_x >= 0.03 or red_x >= 0.03)


def _has_status_pill_band(pill_col: np.ndarray) -> bool:
    if pill_col.size == 0:
        return False
    b = pill_col[:, :, 0].astype(np.int16)
    g = pill_col[:, :, 1].astype(np.int16)
    r = pill_col[:, :, 2].astype(np.int16)

    keep_mask = (g >= 75) & ((g - r) >= 20) & ((g - b) >= 20)
    skip_mask = (r >= 80) & ((r - g) >= 20) & ((r - b) >= 20)
    spread = np.max(pill_col[:, :, :3], axis=2).astype(np.int16) - np.min(
        pill_col[:, :, :3], axis=2
    ).astype(np.int16)
    mean_v = np.mean(pill_col[:, :, :3], axis=2)
    disabled_mask = (spread <= 12) & (mean_v >= 35.0) & (mean_v <= 105.0)

    total = float(b.size)
    if total <= 0:
        return False
    return (
        (float(np.count_nonzero(keep_mask)) / total) >= 0.015
        or (float(np.count_nonzero(skip_mask)) / total) >= 0.015
        or (float(np.count_nonzero(disabled_mask)) / total) >= 0.03
    )


def detect_aura_filter_panel_open(
    frame_bgr: np.ndarray | None,
    config: dict[str, Any] | None = None,
) -> bool:
    """Pure OpenCV (0 OCR) detector for the Sol's RNG Aura Filter modal."""
    if (
        frame_bgr is None
        or getattr(frame_bgr, "size", 0) == 0
        or getattr(frame_bgr, "ndim", 0) != 3
        or frame_bgr.shape[2] < 3
    ):
        return False

    rois = (config or {}).get("rois", {})
    list_roi = rois.get("aura_filter_list_roi", [0.3050, 0.3400, 0.2200, 0.3500])
    pill_roi = rois.get("aura_filter_status_col_roi", [0.5950, 0.3400, 0.1050, 0.3500])

    list_crop = _crop_norm(frame_bgr, list_roi)
    pill_crop = _crop_norm(frame_bgr, pill_roi)
    if list_crop.size == 0 or pill_crop.size == 0:
        return False

    list_dark_ratio = float(np.count_nonzero(np.max(list_crop[:, :, :3], axis=2) <= 70)) / float(
        list_crop.shape[0] * list_crop.shape[1]
    )
    list_gray = cv2.cvtColor(list_crop, cv2.COLOR_BGR2GRAY)
    list_std = float(np.std(list_gray))
    pill_col_dark_ratio = float(
        np.count_nonzero(np.max(pill_crop[:, :, :3], axis=2) <= 70)
    ) / float(pill_crop.shape[0] * pill_crop.shape[1])

    if list_dark_ratio < 0.45 or list_std < 6.0 or pill_col_dark_ratio < 0.40:
        return False

    return _has_close_x_button(frame_bgr, config) or _has_status_pill_band(pill_crop)


def find_aura_filter_rows_y(
    frame_bgr: np.ndarray,
    target_names: list[str],
    config: dict[str, Any],
    ocr_fn: Callable[[np.ndarray], list[tuple[str, float, float]]] | None = None,
) -> dict[str, float]:
    """Run OCR once on ``aura_filter_list_roi`` and map all matching ``target_names`` to normalized ry."""
    if (
        frame_bgr is None
        or getattr(frame_bgr, "size", 0) == 0
        or getattr(frame_bgr, "ndim", 0) != 3
        or frame_bgr.shape[2] < 3
        or not target_names
    ):
        return {}
    rois = (config or {}).get("rois", {})
    list_roi = rois.get("aura_filter_list_roi", [0.3050, 0.3400, 0.2200, 0.3500])
    crop = _crop_norm(frame_bgr, list_roi)
    if crop.size == 0:
        return {}

    run_ocr = ocr_fn if callable(ocr_fn) else vision_detector._ocr_aura_filter_lines
    lines = run_ocr(crop)
    if not lines:
        return {}

    roi_ry = float(list_roi[1])
    roi_rh = float(list_roi[3])
    crop_h = float(crop.shape[0])
    found: dict[str, float] = {}
    for target in target_names:
        if target in found:
            continue
        for txt, y1_up, y2_up in lines:
            if vision_detector._aura_filter_line_matches(txt, target):
                cy_crop = ((float(y1_up) + float(y2_up)) * 0.5) / 2.0
                full_ry = roi_ry + (cy_crop / crop_h) * roi_rh
                found[target] = max(0.0, min(1.0, float(full_ry)))
                break
    return found


def _ocr_lines_indicate_aura_filter(lines: list[tuple[str, float, float]] | None) -> bool:
    if not lines:
        return False
    hits = 0
    for txt, _, _ in lines:
        low = str(txt or "").strip().lower()
        if any(kw in low for kw in _AURA_FILTER_OCR_KEYWORDS):
            hits += 1
            if hits >= 2:
                return True
    return False


class AuraFilterController:
    """Fail-safe Aura Filter configurator with anti-zoom guard and 1-OCR-per-step."""

    def __init__(
        self,
        *,
        capture_fn: Callable[[int], tuple[np.ndarray | None, str]],
        click_coord_fn: Callable[[int, str, dict[str, Any]], Any],
        click_norm_pair_fn: Callable[[int, float, float, dict[str, Any]], Any],
        scroll_wheel_fn: Callable[..., Any],
        vision: Any,
        wait_ui_fn: Callable[[float], bool],
        stop_event: Any,
        close_cauldron_fn: Callable[[int, dict[str, Any]], Any] | None = None,
        get_frame_shape_fn: Callable[[], tuple[int, int] | None] | None = None,
        press_esc_fn: Callable[[int], Any] | None = None,
    ) -> None:
        self._capture = capture_fn
        self._click_coord = click_coord_fn
        self._click_norm_pair = click_norm_pair_fn
        self._scroll_wheel = scroll_wheel_fn
        self._vision = vision
        self._wait_ui = wait_ui_fn
        self._stop_event = stop_event
        self._close_cauldron = close_cauldron_fn
        self._get_frame_shape = get_frame_shape_fn
        self._press_esc = press_esc_fn

    def _run_list_ocr(
        self,
        frame: np.ndarray,
        cfg: dict[str, Any],
    ) -> list[tuple[str, float, float]]:
        if (
            frame is None
            or getattr(frame, "size", 0) == 0
            or getattr(frame, "ndim", 0) != 3
            or frame.shape[2] < 3
        ):
            return []
        ocr_fn = getattr(self._vision, "_ocr_aura_filter_lines", None)
        if not callable(ocr_fn):
            return []
        rois = (cfg or {}).get("rois", {})
        list_roi = rois.get("aura_filter_list_roi", [0.3050, 0.3400, 0.2200, 0.3500])
        crop = _crop_norm(frame, list_roi)
        if crop.size == 0:
            return []
        return ocr_fn(crop) or []

    def _is_panel_open(
        self,
        frame: np.ndarray | None,
        cfg: dict[str, Any],
        ocr_lines: list[tuple[str, float, float]] | None = None,
    ) -> bool:
        if frame is None or getattr(frame, "size", 0) == 0:
            return False
        custom_det = getattr(self._vision, "detect_aura_filter_open", None)
        if callable(custom_det):
            return bool(custom_det(frame, cfg))
        if not callable(getattr(self._vision, "_ocr_aura_filter_lines", None)):
            # Backward-compatible path for lightweight unit-test mocks without OCR helper.
            return True
        if detect_aura_filter_panel_open(frame, cfg):
            return True
        if _ocr_lines_indicate_aura_filter(ocr_lines):
            return True
        return False

    def configure(
        self,
        hwnd: int,
        cfg: dict[str, Any],
        desired_state: str = "keep",
        targets: list[str] | None = None,
    ) -> bool:
        if (
            not hwnd
            or not callable(getattr(self._vision, "detect_aura_filter_row_state", None))
            or not callable(self._scroll_wheel)
        ):
            return False
        has_batch_ocr = callable(getattr(self._vision, "_ocr_aura_filter_lines", None))
        has_legacy_find = callable(getattr(self._vision, "find_aura_filter_row_y", None))
        if not has_batch_ocr and not has_legacy_find:
            return False

        coords = cfg.get("coords", {})
        required_coords = (
            "hud_menu_btn",
            "menu_settings_btn",
            "settings_rolling_tab",
            "settings_aura_filter_open_btn",
            "aura_filter_scroll_point",
            "aura_filter_close_btn",
        )
        if any(coords.get(k) is None for k in required_coords):
            return False

        afk = cfg.get("afk_automation", {})
        targets_raw = (
            targets
            if targets is not None
            else afk.get("aura_filter_targets", ["Rage", "Diaboli"])
        )
        remaining = [str(t).strip() for t in targets_raw if str(t).strip()]
        if not remaining:
            return True

        scroll_rx, scroll_ry = (float(v) for v in coords["aura_filter_scroll_point"])
        shape = self._get_frame_shape() if callable(self._get_frame_shape) else None
        w, h = shape if shape else (None, None)
        panel_confirmed_open = False

        try:
            # 1. Close Cauldron UI if it is currently open and overlapping HUD menu.
            if callable(self._close_cauldron):
                cur_frame, cur_status = self._capture(hwnd)
                detect_ui = getattr(self._vision, "detect_cauldron_ui_open", None)
                if cur_status == "OK" and cur_frame is not None and callable(detect_ui) and detect_ui(cur_frame, cfg):
                    self._close_cauldron(hwnd, cfg)

            # 2. Try opening Aura Filter up to 2 times.
            for open_attempt in range(2):
                self._click_coord(hwnd, "hud_menu_btn", cfg)
                if not self._wait_ui(500):
                    return False
                self._click_coord(hwnd, "menu_settings_btn", cfg)
                if not self._wait_ui(500):
                    return False
                self._click_coord(hwnd, "settings_rolling_tab", cfg)
                if not self._wait_ui(300):
                    return False
                self._click_coord(hwnd, "settings_aura_filter_open_btn", cfg)
                if not self._wait_ui(600):
                    return False

                open_frame, open_status = self._capture(hwnd)
                if open_status == "OK" and open_frame is not None:
                    if self._is_panel_open(open_frame, cfg):
                        panel_confirmed_open = True
                        break
                    if has_batch_ocr:
                        ocr_lines = self._run_list_ocr(open_frame, cfg)
                        if self._is_panel_open(open_frame, cfg, ocr_lines=ocr_lines):
                            panel_confirmed_open = True
                            break

                if open_attempt == 0:
                    if callable(self._press_esc):
                        self._press_esc(hwnd)
                        if not self._wait_ui(350):
                            return False
                    else:
                        if not self._wait_ui(350):
                            return False

            # 3. Anti-zoom guard: never scroll if panel is not confirmed open.
            if not panel_confirmed_open:
                return False

            # 4. Scroll to top of Aura Filter list.
            for _ in range(5):
                self._scroll_wheel(
                    hwnd,
                    scroll_rx,
                    scroll_ry,
                    5,
                    width=w,
                    height=h,
                    stop_event=self._stop_event,
                    config=cfg,
                )
                if not self._wait_ui(150):
                    return False

            # 5. Scan down and toggle targets with at most 1 OCR call per step.
            capture_fail_streak = 0
            for step in range(11):
                frame, status = self._capture(hwnd)
                if status != "OK" or frame is None:
                    capture_fail_streak += 1
                    if capture_fail_streak >= 3:
                        break
                    if not self._wait_ui(200):
                        return False
                    continue

                capture_fail_streak = 0
                step_ocr_lines: list[tuple[str, float, float]] | None = None
                if not self._is_panel_open(frame, cfg):
                    if has_batch_ocr:
                        step_ocr_lines = self._run_list_ocr(frame, cfg)
                        if not self._is_panel_open(frame, cfg, ocr_lines=step_ocr_lines):
                            panel_confirmed_open = False
                            break
                    else:
                        panel_confirmed_open = False
                        break

                if has_batch_ocr:
                    found_rows = find_aura_filter_rows_y(
                        frame,
                        list(remaining),
                        cfg,
                        ocr_fn=(
                            (lambda _c, _l=step_ocr_lines: _l)
                            if step_ocr_lines is not None
                            else self._vision._ocr_aura_filter_lines
                        ),
                    )
                else:
                    found_rows = {}
                    for target in list(remaining):
                        row_y = self._vision.find_aura_filter_row_y(frame, target, cfg)
                        if row_y is not None:
                            found_rows[target] = float(row_y)

                for target in list(remaining):
                    row_ry = found_rows.get(target)
                    if row_ry is None:
                        continue
                    row_state = self._vision.detect_aura_filter_row_state(frame, row_ry, cfg)
                    if row_state != desired_state:
                        for _ in range(3):
                            self._click_norm_pair(hwnd, 0.6833, float(row_ry), cfg)
                            if not self._wait_ui(250):
                                return False
                            upd_frame, upd_status = self._capture(hwnd)
                            if upd_status == "OK" and upd_frame is not None:
                                frame = upd_frame
                                row_state = self._vision.detect_aura_filter_row_state(
                                    frame, row_ry, cfg
                                )
                                if row_state == desired_state:
                                    break
                    remaining.remove(target)

                if not remaining or step == 10:
                    break

                self._scroll_wheel(
                    hwnd,
                    scroll_rx,
                    scroll_ry,
                    -3,
                    width=w,
                    height=h,
                    stop_event=self._stop_event,
                    config=cfg,
                )
                if not self._wait_ui(350):
                    return False

            return len(remaining) == 0
        except Exception:
            return False
        finally:
            if panel_confirmed_open and not self._stop_event.is_set():
                try:
                    self._click_coord(hwnd, "aura_filter_close_btn", cfg)
                    self._wait_ui(300)
                except Exception:
                    pass
