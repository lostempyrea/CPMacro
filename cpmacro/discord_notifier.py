"""Background Discord webhook notifier with PNG screenshot support."""

from __future__ import annotations

import json
import queue
import threading
from typing import Any, Callable

import cv2
import numpy as np
import requests


class DiscordNotifier:
    """Non-blocking Discord Webhook sender backed by a background queue worker."""

    def __init__(self, webhook_getter: Callable[[], str]) -> None:
        self._webhook_getter = webhook_getter
        self._queue: queue.Queue[dict[str, Any] | None] = queue.Queue(maxsize=64)
        self._stop_event = threading.Event()
        self._thread = threading.Thread(
            target=self._worker,
            name="DiscordNotifier",
            daemon=True,
        )
        self._thread.start()

    def send_status(self, title: str, description: str, color: int = 0x10B981) -> None:
        """Enqueue a status embed notification."""
        url = (self._webhook_getter() or "").strip()
        if not url:
            return
        payload = {
            "embeds": [
                {
                    "title": title,
                    "description": description,
                    "color": int(color),
                }
            ]
        }
        self._enqueue({"url": url, "payload": payload, "png_bytes": None})

    def send_rare_aura_emergency(self, frame_bgr: np.ndarray | None, reason: str) -> None:
        """Enqueue an @everyone emergency alert with PNG screenshot attachment."""
        url = (self._webhook_getter() or "").strip()
        if not url:
            return
        png_bytes: bytes | None = None
        if frame_bgr is not None and frame_bgr.size > 0:
            ok, encoded = cv2.imencode(".png", frame_bgr)
            if ok:
                png_bytes = encoded.tobytes()

        payload = {
            "content": "@everyone **CPMacro EMERGENCY PAUSE — RARE / UNKNOWN AURA DETECTED!**",
            "embeds": [
                {
                    "title": "RARE_AURA_PAUSED (Fail-Closed Protection)",
                    "description": reason,
                    "color": 0xEF4444,
                }
            ],
        }
        self._enqueue({"url": url, "payload": payload, "png_bytes": png_bytes})

    def _enqueue(self, item: dict[str, Any]) -> None:
        if self._stop_event.is_set():
            return
        try:
            self._queue.put_nowait(item)
        except queue.Full:
            pass

    def _worker(self) -> None:
        while not self._stop_event.is_set():
            try:
                item = self._queue.get(timeout=1.0)
            except queue.Empty:
                continue
            if item is None:
                self._queue.task_done()
                break
            try:
                self._post_item(item)
            except Exception:
                pass
            finally:
                self._queue.task_done()

    def _post_item(self, item: dict[str, Any]) -> None:
        url = item["url"]
        payload = item["payload"]
        png_bytes = item.get("png_bytes")
        try:
            if png_bytes:
                files = {
                    "payload_json": (None, json.dumps(payload), "application/json"),
                    "file": ("rare_aura.png", png_bytes, "image/png"),
                }
                requests.post(url, files=files, timeout=8)
            else:
                requests.post(url, json=payload, timeout=8)
        except Exception:
            pass

    def stop(self) -> None:
        """Stop the background worker cleanly."""
        self._stop_event.set()
        try:
            self._queue.put_nowait(None)
        except queue.Full:
            pass
        if self._thread.is_alive():
            self._thread.join(timeout=1.5)
