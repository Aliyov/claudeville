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
        t.api = None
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

    def test_api_value_merges_by_window(self):
        now = int(time.time())
        reset = (now // 60 + 120) * 60
        t = self.tracker([(5000, rl(19, reset, 3, now + 86400))])
        # endpoint: same window, reset a fraction of a second earlier, higher usage
        t.set_api((4000, {"five_hour": {"used_percentage": 24.0, "resets_at": reset - 1},
                          "seven_day": {"used_percentage": 3.0, "resets_at": now + 86400}}))
        out = t.limits()
        self.assertEqual(out["five_hour"]["used_percentage"], 24.0)
        self.assertEqual(out["seven_day"]["used_percentage"], 3)
        self.assertEqual(out["source"], "statusline")  # freshest pick (5000) came from the status line
        self.assertEqual(out["as_of"], 5000)

    def test_api_only(self):
        now = time.time()
        t = self.tracker([])
        t.set_api((7000, {"five_hour": {"used_percentage": 10.0, "resets_at": now + 3600}}))
        out = t.limits()
        self.assertEqual(out["source"], "api")
        self.assertEqual(out["five_hour"]["used_percentage"], 10.0)
        self.assertIsNone(out["seven_day"])


class ParseTest(unittest.TestCase):
    def test_parse_endpoint_body(self):
        from claudeville.daemon.usage_api import parse
        body = {"five_hour": {"utilization": 24.0, "resets_at": "2026-11-30T20:30:00.327739+00:00"},
                "seven_day": {"utilization": 4.0, "resets_at": "2026-12-07T12:00:00+00:00"},
                "seven_day_opus": None}
        out = parse(body)
        self.assertEqual(out["five_hour"], {"used_percentage": 24.0, "resets_at": 1796070600})
        self.assertEqual(out["seven_day"]["used_percentage"], 4.0)
        self.assertEqual(parse({"five_hour": None}), {})


if __name__ == "__main__":
    unittest.main()
