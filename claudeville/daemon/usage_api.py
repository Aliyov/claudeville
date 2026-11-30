"""Optional live plan limits from Claude's usage endpoint (opt-in, off by default).

This is the request Claude Code's own /usage command makes. It spends no
tokens: one small HTTPS request per interval. It uses the login Claude Code
already saved in ~/.claude/.credentials.json and only ever *reads* it. The
token is never refreshed here — refreshing rotates it and would log Claude
Code out. While the token is expired the poller simply waits; Claude Code
renews it the next time it is used.
"""
import datetime
import json
import logging
import os
import threading
import time

from gi.repository import GLib

from . import paths

log = logging.getLogger(__name__)

URL = "https://api.anthropic.com/api/oauth/usage"
CREDENTIALS = paths.CLAUDE_DIR / ".credentials.json"
MIN_INTERVAL = 60
MAX_BACKOFF = 1800
RECHECK = 30  # seconds between cheap credential-file checks while waiting

# state values reported in the snapshot (usage.api.state)
OFF, STARTING, OK, TOKEN_EXPIRED, NO_LOGIN, REJECTED, ERROR = (
    "off", "starting", "ok", "token_expired", "no_login", "rejected", "error")


def _epoch(v):
    if isinstance(v, (int, float)):
        return int(v)
    if isinstance(v, str):
        try:
            return int(datetime.datetime.fromisoformat(v.replace("Z", "+00:00")).timestamp())
        except ValueError:
            return None
    return None


def parse(body):
    """Endpoint JSON -> rate_limits in the status-line shape."""
    out = {}
    for k in ("five_hour", "seven_day"):
        w = body.get(k) if isinstance(body, dict) else None
        if isinstance(w, dict) and isinstance(w.get("utilization"), (int, float)):
            out[k] = {"used_percentage": float(w["utilization"]), "resets_at": _epoch(w.get("resets_at"))}
    return out


class UsageApiPoller:
    def __init__(self, on_result, user_agent="claudeville"):
        self.on_result = on_result  # main thread: (mtime_ms, rate_limits) or None to clear
        self.user_agent = user_agent
        self.state = OFF
        self._enabled = False
        self._busy = False
        self._next = 0.0
        self._backoff = 0
        self._rejected_mtime = None
        self._token_mtime = None

    # -- called every second from the engine's fast tick --------------
    def tick(self, enabled, interval_s):
        if not enabled:
            if self._enabled:
                self._enabled = False
                self._next, self._backoff = 0.0, 0
                self.on_result(None)
            self.state = OFF
            return
        if not self._enabled:
            self._enabled = True
            self.state = STARTING
        now = time.time()
        if self._busy or now < self._next:
            return
        tok = self._token(now)
        if tok is None:
            self._next = now + RECHECK
        else:
            self._busy = True
            interval = max(MIN_INTERVAL, int(interval_s or 0))
            threading.Thread(target=self._fetch, args=(tok, interval), daemon=True,
                             name="usage-api").start()

    def _token(self, now):
        try:
            mtime = os.stat(CREDENTIALS).st_mtime_ns
            with open(CREDENTIALS) as f:
                o = (json.load(f) or {}).get("claudeAiOauth") or {}
        except (OSError, ValueError, AttributeError):
            self.state = NO_LOGIN
            return None
        tok = o.get("accessToken")
        if not isinstance(tok, str) or not tok:
            self.state = NO_LOGIN
            return None
        if mtime == self._rejected_mtime:
            return None  # same login the server refused; wait for Claude Code to replace it
        exp = o.get("expiresAt")
        if isinstance(exp, (int, float)) and exp / 1000 < now + 30:
            self.state = TOKEN_EXPIRED
            return None
        self._token_mtime = mtime
        return tok

    # -- worker thread ---------------------------------------------------
    def _fetch(self, tok, interval):
        import urllib.error
        import urllib.request
        req = urllib.request.Request(URL, headers={
            "Authorization": "Bearer " + tok,
            "anthropic-beta": "oauth-2025-04-20",
            "Content-Type": "application/json",
            "User-Agent": self.user_agent,
        })
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                res = ("ok", parse(json.load(r)))
        except urllib.error.HTTPError as e:
            res = ("http", e.code)
        except Exception as e:  # network down, timeout, bad JSON
            res = ("error", type(e).__name__)
        GLib.idle_add(self._done, res, interval)

    # -- back on the main loop ----------------------------------------------
    def _done(self, res, interval):
        self._busy = False
        if not self._enabled:
            return False
        now = time.time()
        kind, val = res
        if kind == "ok" and val:
            self.state, self._backoff = OK, 0
            self._next = now + interval
            self.on_result((int(now * 1000), val))
        elif kind == "http" and val in (401, 403):
            log.info("usage endpoint refused the saved login (HTTP %s); waiting for Claude Code", val)
            self.state = REJECTED
            self._rejected_mtime = self._token_mtime
            self._next = now + RECHECK
        else:
            self._backoff = min(MAX_BACKOFF, max(interval, self._backoff * 2))
            log.info("usage endpoint failed (%s %s); retry in %ds", kind, val, self._backoff)
            self.state = ERROR
            self._next = now + self._backoff
        return False
