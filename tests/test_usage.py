import time
import unittest

from claudeville.daemon.usage import UsageTracker


def rl(five, five_reset, week, week_reset):
    return {"rate_limits": {
        "five_hour": {"used_percentage": five, "resets_at": five_reset},
        "seven_day": {"used_percentage": week, "resets_at": week_reset}}}


class LimitsTest(unittest.TestCase):
    def tracker(self, entries):
        t = UsageTracker.__new__(UsageTracker)
        t.installed = True
        t.by_session = {f"s{i}": e for i, e in enumerate(entries)}
        return t

    def test_stale_idle_session_does_not_override(self):
        now = time.time()
        fresh = rl(40, now + 3600, 10, now + 86400)
        stale = rl(20, now + 3600, 8, now + 86400)
        # the stale session re-rendered its status line later
        out = self.tracker([(1000, fresh), (2000, stale)]).limits()
        self.assertEqual(out["five_hour"]["used_percentage"], 40)
        self.assertEqual(out["seven_day"]["used_percentage"], 10)
        self.assertEqual(out["as_of"], 1000)

    def test_newer_window_wins_even_if_lower(self):
        now = time.time()
        old_window = rl(90, now + 60, 50, now + 86400)
        new_window = rl(5, now + 5 * 3600, 50, now + 86400)
        out = self.tracker([(2000, old_window), (1000, new_window)]).limits()
        self.assertEqual(out["five_hour"]["used_percentage"], 5)

    def test_expired_window_dropped(self):
        now = time.time()
        out = self.tracker([(1000, rl(90, now - 10, 50, now + 86400))]).limits()
        self.assertIsNone(out["five_hour"])
        self.assertEqual(out["seven_day"]["used_percentage"], 50)
        self.assertEqual(out["source"], "statusline")

    def test_no_data(self):
        out = self.tracker([(1000, {"session_id": "x"})]).limits()
        self.assertEqual(out["source"], "none")
        self.assertIsNone(out["as_of"])


if __name__ == "__main__":
    unittest.main()
