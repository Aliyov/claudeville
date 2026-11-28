"""Dashboard-only preferences (look and feel), kept in
~/.config/claudeville/dashboard.json. The background service's settings
live in its own config.json and are edited over D-Bus; these never leave
the dashboard.

    view_style: "office" (pixel-art office) | "ops" (Operations Center)

CLAUDEVILLE_VIEW_STYLE overrides view_style for one run (dev tools).
"""
from __future__ import annotations

import json
import logging
import os

from gi.repository import GLib

log = logging.getLogger(__name__)

VIEW_STYLES = ("office", "ops")
DEFAULTS = {"view_style": "office"}
_cache: dict | None = None


def path() -> str:
    return os.path.join(GLib.get_user_config_dir(), "claudeville", "dashboard.json")


def _load() -> dict:
    global _cache
    if _cache is None:
        _cache = dict(DEFAULTS)
        try:
            with open(path()) as f:
                data = json.load(f)
            if isinstance(data, dict):
                _cache.update(data)
        except FileNotFoundError:
            pass
        except (OSError, ValueError) as e:
            log.warning("dashboard preferences unreadable: %s", e)
    return _cache


def get(key: str):
    if key == "view_style":
        env = os.environ.get("CLAUDEVILLE_VIEW_STYLE")
        if env in VIEW_STYLES:
            return env
        v = _load().get(key)
        return v if v in VIEW_STYLES else DEFAULTS[key]
    return _load().get(key, DEFAULTS.get(key))


def set(key: str, value) -> None:
    data = _load()
    if data.get(key) == value:
        return
    data[key] = value
    p = path()
    try:
        os.makedirs(os.path.dirname(p), exist_ok=True)
        tmp = p + ".tmp"
        with open(tmp, "w") as f:
            json.dump(data, f, indent=2)
        os.replace(tmp, p)
    except OSError as e:
        log.warning("could not save dashboard preferences: %s", e)
