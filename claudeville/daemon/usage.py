"""Plan usage limits — only from data Claude Code itself reported.

Source: the optional status-line tee (scripts/claudeville-statusline) saves
the JSON that Claude Code pipes to its status line. That JSON includes
`rate_limits` populated from headers of API responses Claude Code already made,
so reading it costs no tokens and no network requests.
"""
import json
import logging
import os
import time

from . import paths

log = logging.getLogger(__name__)
TEE_NAME = "claudeville-statusline"
# Installs from before the rename point Claude Code at the old name, which
# install.sh keeps as a link to the new script.
TEE_NAMES = (TEE_NAME, "claude-monitor-statusline")


def statusline_installed():
    try:
        with open(paths.CLAUDE_SETTINGS) as f:
            s = json.load(f)
    except (OSError, ValueError):
        return False
    cmd = ((s.get("statusLine") or {}).get("command")) or ""
    return any(n in cmd for n in TEE_NAMES)


class UsageTracker:
    def __init__(self):
        self._mtimes = {}
        self.by_session = {}  # session_id -> (mtime_ms, data)
        self.api = None  # (mtime_ms, rate_limits) from the optional usage endpoint
        self.installed = statusline_installed()
        self._installed_checked = time.time()

    def poll(self):
        changed = False
        now = time.time()
        if now - self._installed_checked > 10:
            inst = statusline_installed()
            changed |= inst != self.installed
            self.installed, self._installed_checked = inst, now
        try:
            entries = list(os.scandir(paths.STATUSLINE_DIR))
        except FileNotFoundError:
            return changed
        for e in entries:
            if not e.name.endswith(".json"):
                continue
            try:
                m = e.stat().st_mtime_ns
            except OSError:
                continue
            if self._mtimes.get(e.path) == m:
                continue
            self._mtimes[e.path] = m
            try:
                with open(e.path) as f:
                    data = json.load(f)
            except (OSError, ValueError):
                continue
            sid = data.get("session_id")
            if not sid:
                continue
            ms = m // 1_000_000
            prev = self.by_session.get(sid)
            if prev is None or prev[0] <= ms:
                self.by_session[sid] = (ms, data)
                changed = True
        return changed

    def cleanup(self, max_age_s=7 * 86400):
        now = time.time()
        try:
            for e in os.scandir(paths.STATUSLINE_DIR):
                if now - e.stat().st_mtime > max_age_s:
                    os.unlink(e.path)
        except OSError:
            pass

    def session_info(self, session_id):
        v = self.by_session.get(session_id)
        if not v:
            return {}
        d = v[1]
        cw = d.get("context_window") or {}
        eff = d.get("effort")
        eff = eff.get("level") if isinstance(eff, dict) else eff
        return {"model": (d.get("model") or {}).get("id"),
                "context_percent": cw.get("used_percentage"),
                "effort": eff if isinstance(eff, str) and eff else None}

    def set_api(self, result):
        """Limits from the optional usage-endpoint poller: (mtime_ms, rate_limits) or None."""
        self.api = result

    def limits(self):
        """Freshest rate limits across sources; drops windows whose reset time passed.

        Each Claude Code session only learns new values from its own API calls,
        and an idle session re-renders its status line (resize, reset timers)
        with the stale values it still holds. So the newest file is not the
        freshest data. Instead, per window: the latest reset time wins (newer
        window), and within one window the highest usage wins (usage never
        goes down inside a window). Reset times are compared to the minute:
        sources report the same reset a fraction of a second apart.
        """
        now = time.time()
        out = {"source": "none", "statusline_installed": self.installed,
               "as_of": None, "five_hour": None, "seven_day": None}
        sources = [(ms, d.get("rate_limits"), "statusline") for ms, d in self.by_session.values()]
        if self.api:
            sources.append((self.api[0], self.api[1], "api"))
        latest = None  # (mtime_ms, source) of the newest report carrying limits
        for k in ("five_hour", "seven_day"):
            best = None  # (window_minute, used, mtime_ms, resets_at, source)
            for ms, rl, src in sources:
                if not isinstance(rl, dict):
                    continue
                if latest is None or ms > latest[0]:
                    latest = (ms, src)
                w = rl.get(k)
                if not isinstance(w, dict) or w.get("used_percentage") is None:
                    continue
                r = w.get("resets_at")
                if r is not None and r <= now:
                    continue
                try:
                    key = (round((r or 0) / 60), float(w["used_percentage"]), ms, r, src)
                except (TypeError, ValueError):
                    continue
                if best is None or key[:3] > best[:3]:
                    best = key
            if best:
                out[k] = {"used_percentage": best[1], "resets_at": best[3]}
                if out["as_of"] is None or best[2] > out["as_of"]:
                    out["as_of"], out["source"] = best[2], best[4]
        if out["as_of"] is None and latest is not None:
            out["as_of"], out["source"] = latest
        return out
