"""Operations Center View: layout, poses, walks, feed, rendering, preferences.

Run: python3 -m unittest discover -s tests -t .
"""
import itertools
import json
import os
import tempfile
import time
import unittest
from unittest import mock

import cairo

from claudeville.dashboard.office import model, opsroom
from claudeville.dashboard.office.opsart import DH, DW, SEAT

from .test_office_view import agent, dep, ra, session


def views_fixture():
    team = [ra("principal", 0, "opus", "max"), ra("implementer", 1), ra("reviewer", 2, "sonnet")]
    a = model.build(dep(team, slot=0, sid="A"),
                    dict(session("busy", [agent("x1", "implementer"), agent("x2", "Explore", built_in=True)],
                                  current={"tool": "Agent", "summary": "", "at": 1}),
                         session_id="A"))
    b = model.build(dep(slot=1, sid="B"), dict(session("waiting", waiting_for="permission"), session_id="B"))
    c = model.build(dep(slot=2, sid="C"), dict(session("idle"), session_id="C"))
    d = model.build(dep(lit=False, slot=3), None)
    for v, title in zip((a, b, c, d), ("alpha", "beta", "gamma", "delta")):
        v.title = title
    return [a, b, c, d]


SNAP = {"usage": {"five_hour": {"used_percentage": 41.0}, "seven_day": None, "tokens_today": None},
        "totals": {"agents_running": 2, "live": 3, "cpu_percent": 12.5},
        "sessions": [{"session_id": "A", "project": "alpha", "cpu_percent": 3.0, "rss_bytes": 300 << 20,
                      "context_percent": None, "current": {"tool": "Bash", "summary": "pytest"}}]}


class PlanTest(unittest.TestCase):
    def test_one_department_per_row_lead_in_the_middle(self):
        views = views_fixture()
        rows = opsroom.plan(views)
        self.assertEqual(len(rows), 4)
        self.assertEqual([r.banks[0][0].title for r in rows], ["alpha", "beta", "gamma", "delta"])
        # slot 0 is nearest the camera and highest on the tiers
        self.assertTrue(all(rows[i].z < rows[i + 1].z for i in range(3)))
        self.assertTrue(all(rows[i].e > rows[i + 1].e for i in range(3)))
        seats = rows[0].banks[0][1]
        xs = [x for _p, x in seats]
        lead_x = next(x for p, x in seats if p.role == "lead")
        self.assertAlmostEqual(lead_x, sum(xs) / len(xs), delta=SEAT)
        # the contractor sits at an end of the bank
        self.assertIn(next(i for i, (p, _x) in enumerate(seats) if p.role == "contractor"), (0, len(seats) - 1))

    def test_rows_are_filled_with_spare_consoles_within_capacity(self):
        for r in opsroom.plan(views_fixture()):
            used = sum(len(s) for _v, s in r.banks)
            self.assertEqual(used + len(r.spares), opsroom.capacity(r.z))
            occupied = sorted([x for _v, s in r.banks for _p, x in s] + r.spares)
            self.assertTrue(all(b - a > SEAT * 0.99 for a, b in itertools.pairwise(occupied)))

    def test_many_departments_share_rows_and_big_teams_fit(self):
        many = [model.build(dep(slot=i, sid=f"S{i}"), dict(session(), session_id=f"S{i}")) for i in range(9)]
        rows = opsroom.plan(many)
        placed = [v.slot for r in rows for v, _s in r.banks]
        self.assertEqual(sorted(placed), list(range(9)))
        # a department bigger than a row continues on the next row: nobody is dropped
        huge = [model.build(dep([ra(f"a{i}", i) for i in range(40)], sid="H"), dict(session(), session_id="H"))]
        rows = opsroom.plan(huge)
        seated = [p for r in rows for _v, s in r.banks for p, _x in s]
        self.assertEqual(len(seated), 41)
        self.assertLessEqual(len(rows), opsroom.MAX_ROWS)
        lead_row = next(r for r in rows for _v, s in r.banks if any(p.role == "lead" for p, _x in s))
        self.assertIs(lead_row, rows[0])                      # the lead's part is nearest
        # more people than the room can seat: counted on the sign, never drawn off-screen
        crowd = [model.build(dep([ra(f"a{i}", i) for i in range(150)], sid="H"), dict(session(), session_id="H"))]
        rows = opsroom.plan(crowd)
        seated = sum(len(s) for r in rows for _v, s in r.banks)
        self.assertEqual(seated + sum(n for r in rows for n in r.more.values()), 151)
        for r in rows:
            xs = [x for _v, s in r.banks for _p, x in s]
            self.assertTrue(all(abs(x) < opsroom.WALL_X - 1.0 for x in xs))


class PoseTest(unittest.TestCase):
    def test_poses_follow_the_lights(self):
        a, b, c, d = views_fixture()
        lead = a.people[0]
        self.assertEqual(opsroom.pose_for(lead, a), "watch")          # lead waiting on its subagents
        self.assertEqual(opsroom.pose_for(b.people[0], b), "stand")   # waiting for the user: stands up
        self.assertEqual(opsroom.pose_for(c.people[0], c), "idle")
        self.assertEqual(opsroom.pose_for(d.people[0], d), "empty")   # dark department: nobody there
        filler = next(p for p in c.people if p.role == "filler")
        self.assertEqual(opsroom.pose_for(filler, c), "filler")
        worker = next(p for p in a.people if p.light == model.RED)
        self.assertEqual(opsroom.pose_for(worker, a), "work")


class WalkTest(unittest.TestCase):
    def test_walks_are_spread_and_return_to_the_seat(self):
        n = 3
        for t in range(200):
            out = [opsroom.walk_state(t * 0.5, 0.0, f"k{i}", i, n) for i in range(n)]
            self.assertLessEqual(sum(o is not None for o in out), 2)
        self.assertIsNone(opsroom.walk_state(5.0, 0.0, "k", 0, 1, calm=True))
        # a big idle team: at most three people out at once, nobody walks into a wall
        for t in range(600):
            out = [opsroom.walk_state(t * 0.7, -8.0 + i * 0.4, f"m{i}", i, 40) for i in range(40)]
            self.assertLessEqual(sum(o is not None for o in out), 3)
            self.assertTrue(all(abs(o[0]) < opsroom.WALL_X - 1.5 for o in out if o is not None))
        xs = [opsroom.walk_state(t * 0.1, 3.0, "k", 0, 1) for t in range(400)]
        moving = [w for w in xs if w is not None]
        self.assertTrue(moving)
        self.assertTrue(all(abs(w[0] - 3.0) <= 4.3 for w in moving))


class EngineTest(unittest.TestCase):
    def setUp(self):
        self.room = opsroom.OpsRoom()
        self.room.set_data(views_fixture(), SNAP)
        self.room.set_scale(0.5)

    def test_frame_renders_and_reports_people(self):
        ops, hits = self.room.frame(1.0, time.time(), tag_scale=0.5)
        self.assertTrue(ops)
        kinds = {op[0] for op in ops}
        self.assertTrue(kinds <= {"tex", "clip", "unclip", "color", "vgrad"})
        roles = {h[4].role for h in hits}
        self.assertIn("lead", roles)
        self.assertNotIn("spare", roles)
        clips = sum(op[0] == "clip" for op in ops)
        self.assertEqual(clips, sum(op[0] == "unclip" for op in ops))
        surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, int(DW / 4), int(DH / 4))
        cr = cairo.Context(surf)
        cr.scale(0.25, 0.25)
        opsroom.paint_ops(cr, ops)

    def test_layers_are_reused_between_frames(self):
        self.room.frame(1.0, 1000.0)
        back = self.room._layers["backdrop"]
        self.room.frame(1.1, 1000.1)
        self.assertIs(self.room._layers["backdrop"], back)
        self.room.set_data(views_fixture(), SNAP)        # same content: rows stay cached
        rows = {k: v for k, v in self.room._layers.items() if k.startswith("row")}
        self.room.frame(1.2, 1000.2)
        for k, v in rows.items():
            self.assertIs(self.room._layers[k], v)

    def test_calm_mode_is_still(self):
        self.room.calm = True
        a, _ = self.room.frame(1.0, 1000.0)
        b, _ = self.room.frame(7.3, 1000.0)
        self.assertEqual([(o[0], o[2:]) for o in a if o[0] == "tex"], [(o[0], o[2:]) for o in b if o[0] == "tex"])

    def test_missing_usage_is_unavailable_not_invented(self):
        cells = {label: val for label, _kind, val in self.room._gauge_cells()}
        self.assertEqual(cells["5-HOUR LIMIT"], 41.0)
        self.assertIsNone(cells["WEEKLY LIMIT"])
        self.assertEqual(cells["TOKENS TODAY"], "N/A")
        self.room.set_data(views_fixture(), {})
        cells = {label: val for label, _kind, val in self.room._gauge_cells()}
        self.assertEqual((cells["AGENTS RUNNING"], cells["CPU"]), ("N/A", "N/A"))

    def test_feed_keeps_activity_kinds_newest_first(self):
        evs = [{"id": i, "kind": k, "tool": "Bash", "summary": str(i), "ts": i}
               for i, k in enumerate(["tool", "status", "error", "prompt"])]
        self.room.push_events(evs, 1.0)
        self.assertEqual([e["id"] for e in self.room.feed], [3, 2, 0])
        self.room.push_events([{"id": 100 + i, "kind": "tool", "ts": i} for i in range(60)], 2.0)
        self.assertEqual(len(self.room.feed), 40)
        self.assertEqual(self.room.feed[0]["id"], 159)

    def test_tag_size_stays_readable(self):
        for scale in (0.3, 0.5, 1.0, 3.0):
            for fs in (8.0, 11.5):
                px = opsroom._tag_size(fs, scale) * scale
                self.assertGreaterEqual(px, opsroom.TAG_MIN_PX - 0.1)
                self.assertLessEqual(px, opsroom.TAG_MAX_PX + 0.1)


class PrefsTest(unittest.TestCase):
    def test_view_style_saved_locally_with_safe_fallback(self):
        from claudeville.dashboard import prefs
        with tempfile.TemporaryDirectory() as d, mock.patch.object(prefs, "path",
                                                                   lambda: os.path.join(d, "cv", "dash.json")):
            env = {k: v for k, v in os.environ.items() if k != "CLAUDEVILLE_VIEW_STYLE"}
            with mock.patch.dict(os.environ, env, clear=True):
                prefs._cache = None
                self.assertEqual(prefs.get("view_style"), "office")
                prefs.set("view_style", "ops")
                prefs._cache = None
                self.assertEqual(prefs.get("view_style"), "ops")
                with open(os.path.join(d, "cv", "dash.json")) as f:
                    self.assertEqual(json.load(f)["view_style"], "ops")
                prefs._cache = {"view_style": "bogus"}
                self.assertEqual(prefs.get("view_style"), "office")
                with mock.patch.dict(os.environ, {"CLAUDEVILLE_VIEW_STYLE": "ops"}):
                    self.assertEqual(prefs.get("view_style"), "ops")
            prefs._cache = None


if __name__ == "__main__":
    unittest.main()
