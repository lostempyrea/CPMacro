"""Independent Roblox ClientAppSettings FPS cap synchronization."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from cpmacro.resource_optimizer import _atomic_write_json, find_roblox_client_settings_dirs


def sync_roblox_fps_cap(
    cfg: dict[str, Any],
    local_appdata: Path | None = None,
) -> dict[str, Any]:
    """Sync ``DFIntTaskSchedulerTargetFps`` into Roblox ``ClientAppSettings.json``."""
    try:
        fps = int(((cfg or {}).get("resource_opt") or {}).get("roblox_fps_cap", 0))
    except (TypeError, ValueError):
        fps = 0

    if fps < 10 or fps > 240:
        return {
            "synced": False,
            "fps": fps,
            "reason": "disabled_or_out_of_range",
            "updated_files": [],
        }

    dirs = find_roblox_client_settings_dirs(local_appdata=local_appdata)
    if not dirs:
        return {
            "synced": False,
            "fps": fps,
            "reason": "no_client_settings_dirs",
            "updated_files": [],
        }

    updated_files: list[str] = []
    for settings_dir in dirs:
        json_path = settings_dir / "ClientAppSettings.json"
        data: dict[str, Any] = {}
        if json_path.is_file():
            try:
                raw = json.loads(json_path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    data = raw
            except (OSError, ValueError):
                data = {}
        if data.get("DFIntTaskSchedulerTargetFps") == fps:
            continue
        data["DFIntTaskSchedulerTargetFps"] = fps
        _atomic_write_json(json_path, data)
        updated_files.append(str(json_path))

    return {
        "synced": True,
        "fps": fps,
        "reason": "updated" if updated_files else "already_synced",
        "updated_files": updated_files,
    }
