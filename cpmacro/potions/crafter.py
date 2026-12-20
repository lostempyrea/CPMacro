"""Modular potion crafter with independent Add (1s) and Craft (3s) timers."""

from __future__ import annotations

import threading
from typing import Any, Callable

from cpmacro.potions.base import PotionRecipe


class PotionCrafter:
    """Executes cauldron crafting for a ``PotionRecipe`` with independent Add/Craft intervals."""

    def __init__(
        self,
        recipe: PotionRecipe,
        *,
        clock_fn: Callable[[], float],
        click_coord_fn: Callable[[int, str, dict[str, Any]], bool],
        type_text_fn: Callable[[int, str, dict[str, Any]], bool],
        capture_checked_fn: Callable[[int], tuple[Any, str]],
        sleep_ms_fn: Callable[[float], bool],
        is_active_fn: Callable[[], bool],
        check_popup_fn: Callable[[Any, dict[str, Any]], bool],
        reopen_cauldron_fn: Callable[[int, dict[str, Any]], bool],
        verify_or_rewalk_fn: Callable[[int, dict[str, Any]], bool],
        on_craft_triggered_fn: Callable[[bool, dict[str, Any]], None],
        on_pause_fn: Callable[[str], None],
        vision: Any,
        stop_event: threading.Event | None = None,
        on_out_of_base_potion_fn: Callable[[str], None] | None = None,
    ) -> None:
        self.recipe = recipe
        self._clock = clock_fn
        self._click_coord = click_coord_fn
        self._type_text = type_text_fn
        self._capture_checked = capture_checked_fn
        self._sleep_ms = sleep_ms_fn
        self._is_active = is_active_fn
        self._check_popup = check_popup_fn
        self._reopen_cauldron = reopen_cauldron_fn
        self._verify_or_rewalk = verify_or_rewalk_fn
        self._on_craft_triggered = on_craft_triggered_fn
        self._on_pause = on_pause_fn
        self._on_out_of_base_potion = on_out_of_base_potion_fn
        self._vision = vision
        self._stop_event = stop_event

        self._last_add_ts: float | None = None
        self._last_craft_ts: float | None = None
        self._reopen_fail_streak: int = 0
        self._consecutive_inactive_crafts: int = 0
        self._out_of_base_streak: int = 0

    def reset_timers(self) -> None:
        """Reset Add/Craft timers and streaks so the next cycle executes immediately."""
        self._last_add_ts = None
        self._last_craft_ts = None
        self._reopen_fail_streak = 0
        self._consecutive_inactive_crafts = 0
        self._out_of_base_streak = 0

    def step_craft(self, hwnd: int, cfg: dict[str, Any], frame: Any) -> None:
        """Run one responsive craft tick: verify modal, Add every 1s, Craft every 3s."""
        afk = cfg.get("afk_automation", {})

        has_modal_det = hasattr(self._vision, "detect_cauldron_modal_open")
        selected_fn = getattr(self._vision, self.recipe.selected_detector, None)
        if has_modal_det:
            modal_ok = bool(self._vision.detect_cauldron_modal_open(frame, cfg))
            if not modal_ok:
                if not self._sleep_ms(120):
                    return
                deb_frame, deb_status = self._capture_checked(hwnd)
                if deb_status != "OK" or deb_frame is None:
                    self._sleep_ms(200)
                    return
                if self._check_popup(deb_frame, cfg):
                    return
                modal_ok = bool(self._vision.detect_cauldron_modal_open(deb_frame, cfg))
                if modal_ok:
                    frame = deb_frame

            recipe_ok = True
            if (
                modal_ok
                and callable(selected_fn)
                and hasattr(self._vision, "detect_cauldron_ui_open")
                and self._vision.detect_cauldron_ui_open(frame, cfg)
            ):
                recipe_ok = bool(selected_fn(frame, cfg))

            if not modal_ok or not recipe_ok:
                ok = self._reopen_cauldron(hwnd, cfg)
                if ok:
                    self._reopen_fail_streak = 0
                    self._out_of_base_streak = 0
                    self._last_add_ts = None
                    self._last_craft_ts = None
                    return
                self._reopen_fail_streak += 1
                if self._reopen_fail_streak >= 3:
                    self._reopen_fail_streak = 0
                    if afk.get("re_walk_if_reopen_fails", True):
                        self._verify_or_rewalk(hwnd, cfg)
                    else:
                        self._on_pause(f"Không mở được giao diện chế {self.recipe.display_name}.")
                return
            self._reopen_fail_streak = 0

        click_delay = float(cfg.get("click_delay_ms", 65))
        cycle_delay = float(cfg.get("cycle_delay_ms", 180))
        add_interval_sec = max(
            0.0, float(cfg.get("add_interval_ms", self.recipe.default_add_interval_ms)) / 1000.0
        )
        craft_interval_sec = max(
            0.0, float(cfg.get("craft_interval_ms", self.recipe.default_craft_interval_ms)) / 1000.0
        )

        now = self._clock()
        due_add = self._last_add_ts is None or (now - self._last_add_ts) >= add_interval_sec
        due_craft = self._last_craft_ts is None or (now - self._last_craft_ts) >= craft_interval_sec

        has_ing_det = callable(getattr(self._vision, "inspect_cauldron_ingredient_row", None)) and bool(
            self.recipe.ingredients
        )
        base_ing = next((ing for ing in self.recipe.ingredients if ing.is_base_potion), None)
        post_add_frame = None

        use_add_everything = bool(cfg.get("use_add_everything", True))
        if due_add:
            if use_add_everything:
                self._click_coord(hwnd, "add_everything_btn", cfg)
                if not self._sleep_ms(max(click_delay, 90)):
                    return
            else:
                if cfg.get("type_speed_qty", False):
                    self._click_coord(hwnd, "speed_qty_input", cfg)
                    self._type_text(hwnd, "10", cfg)
                    if not self._sleep_ms(click_delay):
                        return

                for key in self.recipe.ingredient_coord_keys:
                    if not self._is_active():
                        return
                    self._click_coord(hwnd, key, cfg)
                    if not self._sleep_ms(click_delay):
                        return
            self._last_add_ts = self._clock()

            if has_ing_det and base_ing is not None:
                if not self._sleep_ms(max(click_delay, 250)):
                    return
                post_add_frame, pa_status = self._capture_checked(hwnd)
                if pa_status == "OK" and post_add_frame is not None:
                    modal_open_now = True
                    if has_modal_det:
                        modal_open_now = bool(self._vision.detect_cauldron_modal_open(post_add_frame, cfg))
                    base_state = self._vision.inspect_cauldron_ingredient_row(
                        post_add_frame, base_ing.row_y, cfg
                    )
                    if base_state == "full":
                        self._out_of_base_streak = 0
                    elif base_state == "not_full" and modal_open_now:
                        self._out_of_base_streak += 1
                        if self._out_of_base_streak >= max(1, int(self.recipe.out_of_base_confirm_clicks)):
                            self._out_of_base_streak = 0
                            if self._on_out_of_base_potion is not None:
                                self._on_out_of_base_potion(base_ing.name)
                            return

        if due_craft:
            if post_add_frame is not None:
                craft_frame, craft_status = post_add_frame, "OK"
            else:
                craft_frame, craft_status = self._capture_checked(hwnd)
            if craft_status != "OK" or craft_frame is None:
                return
            if self._check_popup(craft_frame, cfg):
                return

            if has_ing_det:
                all_full = all(
                    self._vision.inspect_cauldron_ingredient_row(craft_frame, ing.row_y, cfg) == "full"
                    for ing in self.recipe.ingredients
                )
                ready_to_craft = all_full
            else:
                ready_to_craft = bool(self._vision.is_craft_button_active(craft_frame, cfg))

            if ready_to_craft:
                self._click_coord(hwnd, "craft_btn", cfg)
                self._last_craft_ts = self._clock()
                self._consecutive_inactive_crafts = 0
                if has_ing_det:
                    consumed = False
                    for wait_ms in (350, 250):
                        if not self._sleep_ms(max(click_delay, wait_ms)):
                            return
                        confirm_frame, conf_status = self._capture_checked(hwnd)
                        if conf_status == "OK" and confirm_frame is not None:
                            if any(
                                self._vision.inspect_cauldron_ingredient_row(confirm_frame, ing.row_y, cfg)
                                != "full"
                                for ing in self.recipe.ingredients
                            ):
                                consumed = True
                                break
                    if consumed:
                        self._on_craft_triggered(True, cfg)
                else:
                    self._on_craft_triggered(True, cfg)
            else:
                self._consecutive_inactive_crafts += 1
                if use_add_everything and self._consecutive_inactive_crafts >= 15:
                    self._consecutive_inactive_crafts = 0
                    if (
                        hasattr(self._vision, "detect_cauldron_modal_open")
                        and not self._vision.detect_cauldron_modal_open(craft_frame, cfg)
                        and hasattr(self._vision, "detect_cauldron_ui_open")
                        and self._vision.detect_cauldron_ui_open(craft_frame, cfg)
                    ):
                        self._reopen_cauldron(hwnd, cfg)
                        return

        if bool(cfg.get("eco_capture_mode", True)):
            now_after = self._clock()
            rem_add = (
                max(0.0, add_interval_sec - (now_after - self._last_add_ts))
                if self._last_add_ts is not None
                else 0.0
            )
            rem_craft = (
                max(0.0, craft_interval_sec - (now_after - self._last_craft_ts))
                if self._last_craft_ts is not None
                else 0.0
            )
            sleep_ms = min(
                1000.0,
                max(min(cycle_delay, 200.0), min(rem_add, rem_craft) * 1000.0),
            )
            self._sleep_ms(sleep_ms)
        else:
            self._sleep_ms(min(cycle_delay, 200.0))
