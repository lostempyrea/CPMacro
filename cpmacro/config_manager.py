"""PyInstaller-aware configuration management and coordinate helpers."""

from __future__ import annotations

import copy
import json
import os
import shutil
import sys
import tempfile
import threading
from pathlib import Path
from typing import Any

VALID_INPUT_MODES = frozenset({"background", "smart_idle", "win32_background", "turbo_direct"})
VALID_ROBLOX_PRIORITIES = frozenset({"normal", "below_normal", "idle"})
VALID_ROUTE_PRESETS = frozenset({"mmacro_free", "mmacro_vip", "mmacro_abyssal", "custom"})

DEFAULT_RESOURCE_OPT: dict[str, Any] = {
    "enabled": True,
    "roblox_cpu_cap_percent": 35,
    "roblox_priority": "below_normal",
    "roblox_max_cpu_cores": 0,
    "ram_trim_interval_sec": 60,
    "roblox_fps_cap": 0,
    "boost_during_join_and_walk": True,
    "cleanup_webview2": True,
    "kill_child_startup_apps": True,
}

DEFAULT_STELLA_PORTAL_STEPS: list[dict[str, Any]] = [
    {"keys": ["d"], "ms": 700, "wait_ms": 80},
    {"keys": ["w"], "ms": 2800, "wait_ms": 80},
    {"keys": ["w", "a"], "ms": 950, "wait_ms": 80},
    {"keys": ["w"], "ms": 1400, "wait_ms": 120},
    {"action": "wait", "ms": 1800},
    {"keys": ["w"], "ms": 1100, "wait_ms": 150},
]

DEFAULT_AFK_AUTOMATION: dict[str, Any] = {
    "auto_click_play": True,
    "auto_enable_auto_roll": True,
    "auto_open_cauldron_on_start": True,
    "auto_walk_to_cauldron": False,
    "auto_reconnect": True,
    "reset_before_walk": True,
    "respawn_wait_ms": 7000,
    "walkspeed_multiplier": 1.0,
    "route_preset": "mmacro_free",
    "use_collection_camera_align": True,
    "use_camera_tilt_up": True,
    "use_roblox_log_watcher": True,
    "smart_start_detect": True,
    "walk_max_retries": 3,
    "rejoin_grace_sec": 5.0,
    "skip_loading_clicks": False,
    "freeze_timeout_sec": 90.0,
    "join_timeout_sec": 240.0,
    "auto_retry_after_pause_sec": 10.0,
    "verify_cauldron_after_walk": True,
    "re_walk_if_reopen_fails": True,
    "auto_configure_aura_filter": True,
    "aura_filter_targets": ["Rage", "Diaboli"],
    "stella_portal_steps": copy.deepcopy(DEFAULT_STELLA_PORTAL_STEPS),
}

_LEGACY_COORD_MIGRATIONS: dict[str, tuple[tuple[list[float], ...], list[float]]] = {
    "exit_collection_btn": (([0.9651, 0.1635],), [0.2008, 0.1181]),
    "collection_btn": (([0.0177, 0.445],), [0.0177, 0.425]),
    "play_btn": (([0.5, 0.8],), [0.138, 0.9255]),
    "chat_toggle_btn": (([0.0302, 0.0185], [0.0729, 0.0259]), [0.0727, 0.0315]),
    "cauldron_open_recipe_btn": (([0.1049, 0.7597], [0.0698, 0.7546]), [0.1115, 0.7630]),
    "cauldron_search_input": (([0.8581, 0.2448], [0.7505, 0.2417]), [0.8300, 0.2468]),
    "cauldron_rage_recipe": (([0.8578, 0.33],), [0.8500, 0.3200]),
    "storage_search_input": (([0.5578, 0.328],), [0.5727, 0.3398]),
    "storage_close_btn": (([0.7359, 0.2597],), [0.7359, 0.2759]),
    "add_everything_btn": (([0.4414, 0.6333],), [0.4359, 0.6329]),
    "craft_btn": (([0.5586, 0.6333],), [0.5646, 0.6329]),
    "modal_close_btn": (([0.6115, 0.3598],), [0.6117, 0.3630]),
    "esc_respawn_btn": (([0.4970, 0.8090],), [0.5000, 0.8095]),
    "respawn_confirm_btn": (([0.4255, 0.4426],), [0.4430, 0.4495]),
    "storage_slot_1": (([0.4266, 0.3964],), [0.4268, 0.3986]),
    "storage_purge_slot": (([0.6375, 0.3964],), [0.6372, 0.3986]),
    "storage_remove_btn": (([0.325, 0.6323],), [0.3255, 0.6231]),
    "storage_confirm_btn": (([0.45, 0.58],), [0.4492, 0.5463]),
    "storage_lock_indicator": (([0.325, 0.671],), [0.3255, 0.6593]),
    "popup_equip_btn": (([0.42, 0.78],), [0.4003, 0.8532]),
    "popup_skip_btn": (([0.58, 0.78],), [0.6003, 0.8514]),
}

_LEGACY_ROI_MIGRATIONS: dict[str, tuple[tuple[list[float], ...], list[float]]] = {
    "lock_badge_roi": (([0.2599, 0.6571, 0.1302, 0.0278],), [0.2599, 0.6463, 0.1302, 0.0260]),
    "purge_slot_roi": (([0.6208, 0.3657, 0.0333, 0.0624],), [0.6205, 0.3674, 0.0333, 0.0624]),
    "popup_buttons_roi": (([0.34, 0.72, 0.32, 0.12],), [0.30, 0.81, 0.40, 0.08]),
    "popup_aura_title_roi": (
        ([0.30, 0.22, 0.40, 0.16], [0.30, 0.22, 0.40, 0.20]),
        [0.30, 0.22, 0.40, 0.40],
    ),
    "play_btn_roi": (([0.38, 0.72, 0.24, 0.14],), [0.015, 0.85, 0.27, 0.13]),
}


def _migrate_legacy_defaults(cfg: dict[str, Any]) -> bool:
    """Upgrade stale broken default coordinates/ROIs in-place if untouched by user."""
    changed = False
    coords = cfg.get("coords")
    if isinstance(coords, dict):
        for key, (legacy_vals, new_val) in _LEGACY_COORD_MIGRATIONS.items():
            cur = coords.get(key)
            if (
                isinstance(cur, (list, tuple))
                and len(cur) == 2
                and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in cur)
                and [float(cur[0]), float(cur[1])] in legacy_vals
            ):
                coords[key] = list(new_val)
                changed = True

    rois = cfg.get("rois")
    if isinstance(rois, dict):
        for key, (legacy_vals, new_val) in _LEGACY_ROI_MIGRATIONS.items():
            cur = rois.get(key)
            if (
                isinstance(cur, (list, tuple))
                and len(cur) == 4
                and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in cur)
                and [float(v) for v in cur] in legacy_vals
            ):
                rois[key] = list(new_val)
                changed = True

    return changed

REQUIRED_COORD_KEYS = (
    "cauldron_open_recipe_btn",
    "cauldron_search_input",
    "cauldron_rage_recipe",
    "speed_qty_input",
    "speed_add_btn",
    "diaboli_add_btn",
    "rage_add_btn",
    "add_everything_btn",
    "craft_btn",
    "modal_close_btn",
    "cauldron_close_btn",
    "auto_roll_btn",
    "storage_open_btn",
    "storage_search_input",
    "storage_slot_1",
    "storage_purge_slot",
    "storage_lock_indicator",
    "storage_remove_btn",
    "storage_confirm_btn",
    "storage_close_btn",
    "popup_equip_btn",
    "popup_skip_btn",
)

REQUIRED_ROI_KEYS = (
    "popup_aura_title_roi",
    "popup_buttons_roi",
    "craft_btn_roi",
    "purge_slot_roi",
    "lock_badge_roi",
)

OPTIONAL_COORD_KEYS = (
    "play_btn",
    "disconnect_reconnect_btn",
    "collection_btn",
    "exit_collection_btn",
    "chat_toggle_btn",
    "daily_rewards_close_btn",
    "respawn_confirm_btn",
    "esc_respawn_btn",
    "hud_menu_btn",
    "menu_settings_btn",
    "settings_rolling_tab",
    "settings_aura_filter_open_btn",
    "aura_filter_scroll_point",
    "aura_filter_close_btn",
    "skip_loading_btn",
)

OPTIONAL_ROI_KEYS = (
    "play_btn_roi",
    "auto_roll_roi",
    "disconnect_modal_roi",
    "disconnect_btn_roi",
    "collection_scroll_roi",
    "chat_box_roi",
    "aura_filter_list_roi",
)


def get_project_root() -> Path:
    """Return the repository root when running from source."""
    return Path(__file__).resolve().parent.parent


def get_bundle_root() -> Path:
    """Return PyInstaller _MEIPASS directory if bundled, otherwise project root."""
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        return Path(meipass)
    return get_project_root()


def get_mutable_root() -> Path:
    """Return mutable data root (LOCALAPPDATA\\CPMacro or portable exe dir when frozen, else project root)."""
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        if os.environ.get("CPMACRO_PORTABLE") == "1" or (exe_dir / "config").is_dir():
            return exe_dir
        if local_app_data := os.environ.get("LOCALAPPDATA"):
            return Path(local_app_data) / "CPMacro"
        return exe_dir
    return get_project_root()


def _seed_missing_templates(bundle_dir: Path, target_dir: Path) -> int:
    """Copy missing *.png templates from bundle_dir into target_dir without overwriting existing ones."""
    if not bundle_dir.is_dir():
        return 0
    target_dir.mkdir(parents=True, exist_ok=True)
    copied = 0
    for src in sorted(bundle_dir.glob("*.png")):
        if not src.is_file():
            continue
        dst = target_dir / src.name
        if not dst.exists():
            shutil.copy2(src, dst)
            copied += 1
    return copied


def get_static_dir() -> Path:
    """Return bundled read-only webui/static directory."""
    return get_bundle_root() / "webui" / "static"


def get_default_profile_path() -> Path:
    """Return bundled read-only config/default_profile.json path."""
    return get_bundle_root() / "config" / "default_profile.json"


def get_user_profile_path() -> Path:
    """Return mutable config/user_profile.json path."""
    return get_mutable_root() / "config" / "user_profile.json"


def get_templates_dir() -> Path:
    """Return mutable config/templates directory."""
    return get_mutable_root() / "config" / "templates"


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    """Recursively merge override onto a deep copy of base."""
    merged = copy.deepcopy(base)
    for key, val in override.items():
        if (
            key in merged
            and isinstance(merged[key], dict)
            and isinstance(val, dict)
        ):
            merged[key] = _deep_merge(merged[key], val)
        else:
            merged[key] = copy.deepcopy(val)
    return merged


def _validate_norm_point(point: Any, name: str, allow_none: bool = False) -> list[float] | None:
    if point is None and allow_none:
        return None
    if (
        not isinstance(point, (list, tuple))
        or len(point) != 2
        or not all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in point)
    ):
        raise ValueError(f"Coordinate '{name}' must be a [rx, ry] pair")
    rx, ry = float(point[0]), float(point[1])
    if not (0.0 <= rx <= 1.0 and 0.0 <= ry <= 1.0):
        raise ValueError(f"Coordinate '{name}' values must be in [0.0, 1.0], got [{rx}, {ry}]")
    return [rx, ry]


def _validate_norm_roi(roi: Any, name: str) -> list[float]:
    if (
        not isinstance(roi, (list, tuple))
        or len(roi) != 4
        or not all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in roi)
    ):
        raise ValueError(f"ROI '{name}' must be [rx, ry, rw, rh]")
    rx, ry, rw, rh = (float(v) for v in roi)
    if not (0.0 <= rx <= 1.0 and 0.0 <= ry <= 1.0 and 0.0 < rw <= 1.0 and 0.0 < rh <= 1.0):
        raise ValueError(f"ROI '{name}' values out of bounds: {roi}")
    return [rx, ry, rw, rh]


def _validate_int_range(val: Any, name: str, lo: int, hi: int) -> int:
    if isinstance(val, bool) or not isinstance(val, int):
        raise ValueError(f"'{name}' must be an integer")
    if not (lo <= val <= hi):
        raise ValueError(f"'{name}' must be between {lo} and {hi}, got {val}")
    return val


def _validate_resource_opt(raw: Any) -> dict[str, Any]:
    if raw is None:
        return copy.deepcopy(DEFAULT_RESOURCE_OPT)
    if not isinstance(raw, dict):
        raise ValueError("'resource_opt' must be an object")
    ro = _deep_merge(DEFAULT_RESOURCE_OPT, raw)
    if not isinstance(ro.get("enabled"), bool):
        raise ValueError("'resource_opt.enabled' must be a boolean")
    ro["roblox_cpu_cap_percent"] = _validate_int_range(
        ro.get("roblox_cpu_cap_percent"), "resource_opt.roblox_cpu_cap_percent", 5, 100
    )
    prio = ro.get("roblox_priority")
    if not isinstance(prio, str) or prio not in VALID_ROBLOX_PRIORITIES:
        raise ValueError(
            f"'resource_opt.roblox_priority' must be one of {sorted(VALID_ROBLOX_PRIORITIES)}"
        )
    ro["roblox_max_cpu_cores"] = _validate_int_range(
        ro.get("roblox_max_cpu_cores"), "resource_opt.roblox_max_cpu_cores", 0, 64
    )
    ro["ram_trim_interval_sec"] = _validate_int_range(
        ro.get("ram_trim_interval_sec"), "resource_opt.ram_trim_interval_sec", 0, 3600
    )
    fps_cap = _validate_int_range(
        ro.get("roblox_fps_cap"), "resource_opt.roblox_fps_cap", 0, 240
    )
    if fps_cap != 0 and not (10 <= fps_cap <= 240):
        raise ValueError(f"'resource_opt.roblox_fps_cap' must be 0 or between 10 and 240, got {fps_cap}")
    ro["roblox_fps_cap"] = fps_cap
    for bkey in ("boost_during_join_and_walk", "cleanup_webview2", "kill_child_startup_apps"):
        if bkey not in ro:
            ro[bkey] = True
        elif not isinstance(ro.get(bkey), bool):
            raise ValueError(f"'resource_opt.{bkey}' must be a boolean")
    return ro


def _validate_afk_automation(raw: Any) -> dict[str, Any]:
    if raw is None:
        return copy.deepcopy(DEFAULT_AFK_AUTOMATION)
    if not isinstance(raw, dict):
        raise ValueError("'afk_automation' must be an object")
    afk = _deep_merge(DEFAULT_AFK_AUTOMATION, raw)
    for bkey in (
        "auto_click_play",
        "auto_enable_auto_roll",
        "auto_open_cauldron_on_start",
        "auto_walk_to_cauldron",
        "auto_reconnect",
        "reset_before_walk",
        "use_collection_camera_align",
        "use_camera_tilt_up",
        "use_roblox_log_watcher",
        "smart_start_detect",
        "skip_loading_clicks",
        "verify_cauldron_after_walk",
        "re_walk_if_reopen_fails",
        "auto_configure_aura_filter",
    ):
        if bkey not in afk:
            afk[bkey] = True
        elif not isinstance(afk.get(bkey), bool):
            raise ValueError(f"'afk_automation.{bkey}' must be a boolean")
    targets = afk.get("aura_filter_targets")
    if targets is None:
        afk["aura_filter_targets"] = ["Rage", "Diaboli"]
    elif (
        not isinstance(targets, list)
        or not (1 <= len(targets) <= 20)
        or not all(isinstance(t, str) and t.strip() for t in targets)
    ):
        raise ValueError("'afk_automation.aura_filter_targets' must be a list of 1..20 non-empty strings")
    else:
        afk["aura_filter_targets"] = [t.strip() for t in targets]
    route_preset = afk.get("route_preset")
    if route_preset is None:
        afk["route_preset"] = "mmacro_free"
    elif route_preset not in VALID_ROUTE_PRESETS:
        raise ValueError(
            f"Invalid afk_automation.route_preset '{route_preset}'. "
            f"Expected one of {sorted(VALID_ROUTE_PRESETS)}"
        )
    afk["respawn_wait_ms"] = _validate_int_range(
        afk.get("respawn_wait_ms"), "afk_automation.respawn_wait_ms", 1000, 20000
    )
    ws = afk.get("walkspeed_multiplier")
    if isinstance(ws, bool) or not isinstance(ws, (int, float)):
        raise ValueError("'afk_automation.walkspeed_multiplier' must be a number")
    fws = float(ws)
    if not (0.5 <= fws <= 3.0):
        raise ValueError(f"'afk_automation.walkspeed_multiplier' must be between 0.5 and 3.0, got {fws}")
    afk["walkspeed_multiplier"] = fws

    afk["walk_max_retries"] = _validate_int_range(
        afk.get("walk_max_retries"), "afk_automation.walk_max_retries", 1, 5
    )

    for fkey, (flo, fhi) in (
        ("rejoin_grace_sec", (0.0, 30.0)),
        ("freeze_timeout_sec", (0.0, 600.0)),
        ("join_timeout_sec", (10.0, 300.0)),
        ("auto_retry_after_pause_sec", (0.0, 300.0)),
    ):
        raw_f = afk.get(fkey)
        if isinstance(raw_f, bool) or not isinstance(raw_f, (int, float)):
            raise ValueError(f"'afk_automation.{fkey}' must be a number")
        fval = float(raw_f)
        if not (flo <= fval <= fhi):
            raise ValueError(f"'afk_automation.{fkey}' must be between {flo} and {fhi}, got {fval}")
        afk[fkey] = fval

    steps = afk.get("stella_portal_steps")
    if not isinstance(steps, list) or len(steps) > 60 or not all(isinstance(s, dict) for s in steps):
        raise ValueError("'afk_automation.stella_portal_steps' must be a list of <= 60 objects")
    afk["stella_portal_steps"] = copy.deepcopy(steps)
    return afk


def validate_config(cfg: dict[str, Any]) -> dict[str, Any]:
    """Validate and normalize configuration dictionary, raising ValueError on invalid data."""
    if not isinstance(cfg, dict):
        raise ValueError("Configuration must be a JSON object")

    out = copy.deepcopy(cfg)

    mode = out.get("input_mode")
    if mode not in VALID_INPUT_MODES:
        raise ValueError(f"Invalid input_mode '{mode}'. Expected one of {sorted(VALID_INPUT_MODES)}")

    for bool_key in ("send_wm_activate", "type_speed_qty", "use_add_everything", "enable_scheduled_purge"):
        if not isinstance(out.get(bool_key), bool):
            raise ValueError(f"'{bool_key}' must be a boolean")

    if "close_local_roblox_on_bg" not in out:
        out["close_local_roblox_on_bg"] = True
    elif not isinstance(out.get("close_local_roblox_on_bg"), bool):
        raise ValueError("'close_local_roblox_on_bg' must be a boolean")

    if "eco_capture_mode" not in out:
        out["eco_capture_mode"] = True
    elif not isinstance(out.get("eco_capture_mode"), bool):
        raise ValueError("'eco_capture_mode' must be a boolean")

    if "auto_check_updates" not in out:
        out["auto_check_updates"] = True
    elif not isinstance(out.get("auto_check_updates"), bool):
        raise ValueError("'auto_check_updates' must be a boolean")

    out["resource_opt"] = _validate_resource_opt(out.get("resource_opt"))
    out["afk_automation"] = _validate_afk_automation(out.get("afk_automation"))

    if "keep_diaboli_count" not in out:
        out["keep_diaboli_count"] = 3
    if "active_potion" not in out:
        out["active_potion"] = "rage_potion"
    if "add_interval_ms" not in out:
        out["add_interval_ms"] = 1000
    if "craft_interval_ms" not in out:
        out["craft_interval_ms"] = 3000

    int_ranges = {
        "idle_wait_ms": (0, 10000),
        "click_hold_ms": (5, 1000),
        "click_delay_ms": (0, 5000),
        "cycle_delay_ms": (0, 10000),
        "add_interval_ms": (0, 10000),
        "craft_interval_ms": (0, 30000),
        "keep_rage_count": (1, 12),
        "keep_diaboli_count": (1, 12),
        "max_deletes_per_purge": (1, 200),
        "notify_every_n_crafts": (0, 10000),
    }
    for key, (lo, hi) in int_ranges.items():
        val = out.get(key)
        if isinstance(val, bool) or not isinstance(val, (int, float)):
            raise ValueError(f"'{key}' must be an integer")
        ival = int(val)
        if not (lo <= ival <= hi):
            raise ValueError(f"'{key}' must be between {lo} and {hi}, got {ival}")
        out[key] = ival

    float_ranges = {
        "purge_interval_minutes": (0.5, 60.0),
        "anti_afk_interval_sec": (5.0, 600.0),
        "template_match_threshold": (0.5, 0.99),
    }
    for key, (lo, hi) in float_ranges.items():
        val = out.get(key)
        if isinstance(val, bool) or not isinstance(val, (int, float)):
            raise ValueError(f"'{key}' must be a number")
        fval = float(val)
        if not (lo <= fval <= hi):
            raise ValueError(f"'{key}' must be between {lo} and {hi}, got {fval}")
        out[key] = fval

    webhook = out.get("discord_webhook_url", "")
    if not isinstance(webhook, str):
        raise ValueError("'discord_webhook_url' must be a string")
    out["discord_webhook_url"] = webhook.strip()

    ps_link = out.get("private_server_link", "")
    if not isinstance(ps_link, str):
        raise ValueError("'private_server_link' must be a string")
    out["private_server_link"] = ps_link.strip()

    coords = out.get("coords")
    if not isinstance(coords, dict):
        raise ValueError("'coords' must be an object")
    for key in REQUIRED_COORD_KEYS:
        if key not in coords:
            raise ValueError(f"Missing coordinate '{key}'")
        coords[key] = _validate_norm_point(
            coords[key],
            key,
            allow_none=(key in ("storage_purge_slot", "storage_confirm_btn")),
        )
    for key in OPTIONAL_COORD_KEYS:
        if key in coords:
            coords[key] = _validate_norm_point(coords[key], key)

    grid = out.get("storage_grid")
    if not isinstance(grid, dict):
        raise ValueError("'storage_grid' must be an object")
    cols = grid.get("cols")
    if isinstance(cols, bool) or not isinstance(cols, int) or not (1 <= cols <= 12):
        raise ValueError("'storage_grid.cols' must be an int between 1 and 12")
    for step_key in ("dx", "dy"):
        step = grid.get(step_key)
        if isinstance(step, bool) or not isinstance(step, (int, float)) or not (0.0 < float(step) <= 0.5):
            raise ValueError(f"'storage_grid.{step_key}' must be in (0.0, 0.5]")
        grid[step_key] = float(step)

    rois = out.get("rois")
    if not isinstance(rois, dict):
        raise ValueError("'rois' must be an object")
    for key in REQUIRED_ROI_KEYS:
        if key not in rois:
            raise ValueError(f"Missing ROI '{key}'")
        rois[key] = _validate_norm_roi(rois[key], key)
    for key in OPTIONAL_ROI_KEYS:
        if key in rois:
            rois[key] = _validate_norm_roi(rois[key], key)

    return out


def get_purge_slot_coord(
    config: dict[str, Any], keep_count: int | None = None
) -> tuple[float, float]:
    """Return normalized (rx, ry) for the target purge slot (#(keep_count + 1)).

    When ``keep_count`` is None, reads ``keep_rage_count`` and honors any explicit
    ``coords['storage_purge_slot']`` override when ``keep_rage_count == 5``.
    When ``keep_count`` is passed explicitly (e.g. ``keep_diaboli_count = 3``),
    computes slot ``index = keep_count`` on ``storage_grid``.
    """
    use_rage_override = keep_count is None
    eff_keep = int(config.get("keep_rage_count", 5)) if keep_count is None else int(keep_count)
    coords = config["coords"]
    explicit_slot = coords.get("storage_purge_slot")
    if use_rage_override and eff_keep == 5 and explicit_slot is not None:
        return float(explicit_slot[0]), float(explicit_slot[1])

    slot1_x, slot1_y = coords["storage_slot_1"]
    grid = config["storage_grid"]
    cols = int(grid["cols"])
    dx = float(grid["dx"])
    dy = float(grid["dy"])

    index = eff_keep  # 0-based index for slot #(eff_keep + 1)
    row = index // cols
    col = index % cols
    rx = min(1.0, max(0.0, float(slot1_x) + col * dx))
    ry = min(1.0, max(0.0, float(slot1_y) + row * dy))
    return rx, ry


class ConfigManager:
    """Thread-safe configuration loader/saver with default schema migration."""

    def __init__(
        self,
        default_path: Path | str | None = None,
        user_path: Path | str | None = None,
        templates_dir: Path | str | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self.default_path = Path(default_path) if default_path else get_default_profile_path()
        self.user_path = Path(user_path) if user_path else get_user_profile_path()
        self.templates_dir = Path(templates_dir) if templates_dir else get_templates_dir()
        self._config: dict[str, Any] = {}
        self.reload()
        self._seed_bundled_templates()

    def _seed_bundled_templates(self) -> None:
        """Seed bundled config/templates/*.png into mutable templates_dir when frozen."""
        if not getattr(sys, "frozen", False):
            return
        bundle_templates = get_bundle_root() / "config" / "templates"
        if bundle_templates.is_dir():
            _seed_missing_templates(bundle_templates, self.templates_dir)

    def reload(self) -> dict[str, Any]:
        """Load default profile and merge user profile (creating/migrating if needed)."""
        with self._lock:
            with self.default_path.open("r", encoding="utf-8") as f:
                defaults = json.load(f)

            user_data: dict[str, Any] = {}
            needs_write = False
            if self.user_path.exists():
                try:
                    with self.user_path.open("r", encoding="utf-8") as f:
                        loaded = json.load(f)
                    if isinstance(loaded, dict):
                        user_data = loaded
                    else:
                        needs_write = True
                except (OSError, json.JSONDecodeError):
                    needs_write = True
            else:
                needs_write = True

            merged = _deep_merge(defaults, user_data)
            migrated = _migrate_legacy_defaults(merged)
            if self.user_path.is_file() and migrated:
                needs_write = True
            try:
                validated = validate_config(merged)
            except ValueError:
                validated = validate_config(copy.deepcopy(defaults))
                needs_write = True

            if merged != user_data:
                needs_write = True

            self._config = validated
            self.templates_dir.mkdir(parents=True, exist_ok=True)
            if needs_write:
                self._atomic_write(self._config)
            return copy.deepcopy(self._config)

    def get(self) -> dict[str, Any]:
        """Return a deep copy of the active configuration."""
        with self._lock:
            return copy.deepcopy(self._config)

    def update(self, patch: dict[str, Any]) -> dict[str, Any]:
        """Deep-merge patch into config, validate, and atomically persist."""
        if not isinstance(patch, dict):
            raise ValueError("Patch payload must be a JSON object")
        with self._lock:
            candidate = _deep_merge(self._config, patch)
            validated = validate_config(candidate)
            self._config = validated
            self._atomic_write(self._config)
            return copy.deepcopy(self._config)

    def set_coord(self, key: str, rx: float, ry: float) -> dict[str, Any]:
        """Update a single normalized coordinate and save."""
        with self._lock:
            if key not in self._config["coords"]:
                raise ValueError(f"Unknown coordinate key: '{key}'")
            return self.update({"coords": {key: [float(rx), float(ry)]}})

    def reset_to_defaults(self) -> dict[str, Any]:
        """Reset user configuration back to default_profile.json."""
        with self._lock:
            with self.default_path.open("r", encoding="utf-8") as f:
                defaults = json.load(f)
            validated = validate_config(defaults)
            self._config = validated
            self._atomic_write(self._config)
            return copy.deepcopy(self._config)

    def _atomic_write(self, data: dict[str, Any]) -> None:
        """Atomically write user_profile.json via temp file + os.replace."""
        self.user_path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            prefix=".user_profile_",
            suffix=".tmp",
            dir=str(self.user_path.parent),
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as tmp_file:
                json.dump(data, tmp_file, indent=2, ensure_ascii=False)
                tmp_file.flush()
                os.fsync(tmp_file.fileno())
            os.replace(tmp_name, self.user_path)
        except Exception:
            if os.path.exists(tmp_name):
                try:
                    os.unlink(tmp_name)
                except OSError:
                    pass
            raise
