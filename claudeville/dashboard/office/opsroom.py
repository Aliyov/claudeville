"""Operations Center engine: layout, cached layers and the per-frame draw list.

No GTK here (unit-testable). The canvas asks for a frame and gets a list of
cheap draw ops in design units (1920x1080 space):

    ("tex", surface, x, y, w, h, alpha)   a cached cairo surface
    ("clip", x, y, w, h) / ("unclip",)
    ("color", (r, g, b, a), x, y, w, h)
    ("vgrad", x, y, w, h, [(offset, (r, g, b, a)), ...])   vertical gradient

Everything expensive is rendered once into cairo surfaces at the current
pixel scale S (device px per design unit) and reused until its content key
changes: the room backdrop, each row of consoles, the big-screen panels, the
side screens, the foreground. People and monitor contents are small sprites
cached per animation frame. A frame is then mostly texture compositing.

Data rules are the Office View's (model.py): lights, roles, fillers and
contractors. Nothing on the screens is invented: values that are missing are
shown as "N/A" / "UNAVAILABLE".
"""
from __future__ import annotations

import math
import time

import cairo

from . import opsart as A
from .opsart import (
    CAM,
    CYAN,
    DH,
    DIM,
    DW,
    ICE,
    LIGHT,
    ORANGE,
    SCR,
    SEAT,
    TIER_STEP,
    WALL_TOP,
    WALL_X,
    WHITE,
    ZW,
    h01,
    mix,
    quad,
    rrect,
    text,
)

ROW_NEAR, ROW_FAR = 9.5, 15.2
MAX_TEX_W = 3072            # cap for full-width layers (backdrop, rows, foreground)
EXT = (-480.0, -300.0, DW + 480.0, DH + 300.0)   # art drawn beyond 16:9 for other window shapes
TAG_MIN_PX = 7.5            # name tags never get smaller than this on screen (logical px)
TAG_MAX_PX = 12.0
GLOBE_SPEED = 0.09          # rad/s
GLOBE_STEP = math.radians(1.6)   # the globe layer is re-rendered ~3x per second
FEED_KINDS = {"tool", "error", "subagent_start", "subagent_end", "prompt", "turn_end", "limit",
              "compact", "session_start", "session_end"}
KIND_TEXT = {"subagent_start": "AGENT START", "subagent_end": "AGENT DONE", "prompt": "PROMPT",
             "turn_end": "TURN END", "limit": "LIMIT", "compact": "COMPACT",
             "session_start": "SESSION START", "session_end": "SESSION END", "error": "ERROR"}


# ----------------------------------------------------------------- layout
class Row:
    __slots__ = ("banks", "e", "more", "pitch", "spares", "z")


class Spare:
    """An unstaffed console: furniture only."""
    role = "spare"
    light = "off"
    name = model = status = None

    def __init__(self, key):
        self.key = key


MAX_ROWS = 5                 # deeper rooms would put rows into each other
PITCHES = (SEAT, 0.95, 0.8)  # seats move closer together only when a crowd needs it


def plan(views) -> list[Row]:
    """Pack department banks into tiered rows (slot 0 nearest the camera).
    In a bank the lead sits in the middle, the team spreads out by rank and
    contractors take the ends. A department too big for one row continues on
    the next row (lead and top-ranked agents first). If even the tightest
    layout cannot seat everyone, the rest is counted on the department sign
    (Row.more) instead of being drawn off-screen."""
    banks = []
    for v in views:
        lead = [p for p in v.people if p.role == "lead"]
        team = [p for p in v.people if p.role in ("agent", "filler")]
        temps = [p for p in v.people if p.role == "contractor"]
        banks.append((v, lead + team + temps))
    lo = max(2, min(len(banks), 4))
    for pitch in PITCHES:
        for n_rows in range(lo, MAX_ROWS + 1):
            rows = _pack(banks, n_rows, pitch)
            if rows is not None:
                return rows
    return _pack(banks, MAX_ROWS, PITCHES[-1], force=True)


def centre_out(ranked):
    """[lead, a1, a2, a3, ...] -> [... a3, a1, lead, a2, ...]: rank spreads from the middle."""
    order = []
    for i, p in enumerate(ranked):
        if i % 2 == 0:
            order.append(p)
        else:
            order.insert(0, p)
    return order


def row_depths(n_rows: int) -> list[float]:
    far = ROW_FAR if n_rows > 2 else ROW_NEAR + 3.0
    if n_rows == 1:
        return [ROW_NEAR + 1.5]
    return [ROW_NEAR + (far - ROW_NEAR) * i / (n_rows - 1) for i in range(n_rows)]


def capacity(z: float, pitch: float = SEAT) -> int:
    hw = min(WALL_X - 1.4, 0.86 * z - 0.8)
    return int((2 * hw) // pitch)


def _pack(banks, n_rows, pitch, force=False):
    rows = []
    for i, z in enumerate(row_depths(n_rows)):
        r = Row()
        r.z, r.e, r.banks, r.spares, r.pitch, r.more = z, TIER_STEP * (n_rows - 1 - i), [], [], pitch, {}
        rows.append(r)
    one_each = len(banks) <= n_rows
    ri, used = 0, 0
    for v, ranked in banks:
        rest = ranked
        while rest:
            if ri >= n_rows:
                if not force:
                    return None
                last = rows[-1]
                last.more[v.slot] = last.more.get(v.slot, 0) + len(rest)
                break
            cap = capacity(rows[ri].z, pitch)
            gap = 1 if used else 0
            if used and (one_each or len(rest) > cap - used - gap):
                ri, used = ri + 1, 0          # a department starts on a fresh row unless it fits
                continue
            take = rest[:cap - used - gap]
            start = used + gap
            rows[ri].banks.append((v, centre_out(take), start))
            used = start + len(take)
            rest = rest[len(take):]
            if rest:
                ri, used = ri + 1, 0
    for r in rows:
        total = sum(len(o) for _v, o, _s in r.banks) + max(0, len(r.banks) - 1)
        x0 = -total * pitch / 2 + pitch / 2
        r.banks = [(v, [(p, x0 + (s + j) * pitch) for j, p in enumerate(o)]) for v, o, s in r.banks]
        extra = max(0, capacity(r.z, pitch) - total)
        if r.banks:
            first, last = r.banks[0][1][0][1], r.banks[-1][1][-1][1]
        else:
            first, last = (pitch / 2) * (extra % 2 == 0), -(pitch / 2) * (extra % 2 == 0)
            if extra:
                r.spares.append(first if extra % 2 else 0.0)
                extra -= 1
                first = last = r.spares[0]
        left = extra // 2
        r.spares += [first - (i + 1) * pitch for i in range(left)]
        r.spares += [last + (i + 1) * pitch for i in range(extra - left)]
    return rows


def pose_for(p, view) -> str:
    if p.role == "spare":
        return "spare"
    if not view.lit:
        return "empty"
    if p.role == "filler":
        return "filler"
    if p.light == "red":
        return "work"
    if p.light == "yellow":
        return "stand" if p.status == "waiting" else "watch"
    return "idle"


def monitors(x, e, z, role):
    """[(i, left x, screen top y, depth, width)] in metres for one seat."""
    n = 3 if role == "lead" else 2
    mw = 0.46 if n == 2 else 0.36
    top = e + 0.76 + 0.42
    out = []
    for i in range(n):
        off = (i - (n - 1) / 2) * (mw + 0.03)
        zz = z + 0.55 + (0.06 if (n == 3 and i != 1) else 0)
        out.append((i, x + off - mw / 2, top, zz, mw))
    return out


MON_H = 0.28


WALK_SLOT = 14.0   # seconds reserved for one walk (out, pause, back: at most ~12.4 s)


def walk_state(t, x, key, idx, n, calm=False):
    """Idle agents stretch their legs now and then. idx/n spreads the walks of
    one department: at most a third of its idle agents (1..3) are out at the
    same time. Returns (x, dir, moving) while out of the seat, else None."""
    if calm or n <= 0:
        return None
    m = max(1, min(3, n // 3))
    period = max(34.0, (math.ceil(n / m) + 1) * WALK_SLOT)
    start_at = (idx // m) * WALK_SLOT + (idx % m) * (WALK_SLOT / m) + 0.8 * h01(key, "wo")
    u = (t - start_at) % period
    dist = 2.2 + 2.0 * h01(key, "dist")
    d = 1 if h01(key, "dir") > 0.5 else -1
    if abs(x + d * dist) > WALL_X - 1.6:          # never walk into the wall: turn to the middle
        d = -1 if x > 0 else 1
    walk = dist / 0.9
    if u >= 2 * walk + 3.0:
        return None
    if u < walk:
        return (x + d * dist * u / walk, d, True)
    u -= walk
    if u < 3.0:
        return (x + d * dist, d, False)
    u -= 3.0
    return (x + d * dist * (1 - u / walk), -d, True)


# ----------------------------------------------------------------- rasters
class Raster:
    __slots__ = ("h", "key", "surf", "w", "x", "y")

    def __init__(self, surf, x, y, S, key=None):
        self.surf, self.x, self.y, self.key = surf, x, y, key
        self.w, self.h = surf.get_width() / S, surf.get_height() / S

    def op(self, alpha=1.0, dx=0.0, dy=0.0):
        return ("tex", self.surf, self.x + dx, self.y + dy, self.w, self.h, alpha)


def raster(bbox, S, draw, key=None) -> Raster:
    x0, y0, x1, y1 = bbox
    w = max(1, math.ceil((x1 - x0) * S))
    h = max(1, math.ceil((y1 - y0) * S))
    surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, w, h)
    cr = cairo.Context(surf)
    cr.scale(S, S)
    cr.translate(-x0, -y0)
    draw(cr)
    surf.flush()
    return Raster(surf, x0, y0, S, key)


def screen_rect():
    x0, y0 = CAM.p(SCR[0], SCR[3], ZW)
    x1, y1 = CAM.p(SCR[2], SCR[1], ZW)
    return x0, y0, x1 - x0, y1 - y0


def side_quad(sx):
    """Side-wall screen corners tl, tr, br, bl (design px)."""
    P = CAM.p
    x = sx * WALL_X
    za, zb = 14.2, 17.4
    if sx < 0:
        return [P(x, 6.9, za), P(x, 6.9, zb), P(x, 2.7, zb), P(x, 2.7, za)]
    return [P(x, 6.9, zb), P(x, 6.9, za), P(x, 2.7, za), P(x, 2.7, zb)]


def _bbox(pts, pad=0.0):
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    return (min(xs) - pad, min(ys) - pad, max(xs) + pad, max(ys) + pad)


# ----------------------------------------------------------------- engine
class OpsRoom:
    def __init__(self) -> None:
        self.views: list = []
        self.snap: dict = {}
        self.rows: list[Row] = []
        self.feed: list[dict] = []        # newest first
        self.calm = False
        self.S = 1.0
        self._layers: dict = {}           # name -> Raster (key in Raster.key)
        self._sprites: dict = {}          # key -> [surf, ax, ay, w, h, last_used]
        self._looks: dict = {}
        self._walk_idx: dict = {}         # (slot, person key) -> (idx, n)
        self._globe_dots = [_unit(lat, lon) for lat, lon in A.globe_points()]
        self._graticule = ([[_unit(math.radians(la), math.radians(i * 5)) for i in range(73)]
                            for la in range(-60, 61, 30)]
                           + [[_unit(math.radians(-90 + i * 5), math.radians(lo)) for i in range(37)]
                              for lo in range(0, 360, 30)])
        self._arcs: list = []
        self._keys: dict = {}
        self._data_ver = 0
        self._more: dict = {}
        self._tag_meta: dict = {}
        self._clock = 0.0
        self.last_hits: list = []

    # ------------------------------------------------------------ data
    def set_data(self, views, snap) -> None:
        self.views, self.snap = views, snap or {}
        self.rows = plan(views)
        self._more = {}
        for r in self.rows:
            for slot, n in r.more.items():
                self._more[slot] = self._more.get(slot, 0) + n
        self._data_ver += 1
        self._walk_idx = {}
        for v in views:
            idle = [p for p in v.people if p.role == "agent" and pose_for(p, v) == "idle"]
            for i, p in enumerate(idle):
                self._walk_idx[(v.slot, p.key)] = (i, len(idle))
        # content keys of the cached layers: computed once per snapshot
        self._keys = {"screen": self._screen_key(), "side-1": self._side_key(-1), "side1": self._side_key(1),
                      "cards": tuple((v.title, v.lit, tuple(p.light for p in v.people),
                                      v.people[0].status_text if v.people else "") for v in views[:6])}
        for r in self.rows:
            self._keys[id(r)] = self._row_key(r)
        nodes = [self._node(v) for v in views if v.lit]
        self._arcs = []
        for i in range(len(nodes)):
            for j in range(i + 1, len(nodes)):
                pts = _great_arc(nodes[i], nodes[j])
                if pts:
                    self._arcs.append((nodes[i], nodes[j], pts))

    def push_events(self, events, now) -> None:
        for ev in events:
            if ev.get("kind") not in FEED_KINDS:
                continue
            ev = dict(ev)
            ev["arrived"] = now
            self.feed.insert(0, ev)
        del self.feed[40:]

    def set_scale(self, S: float) -> None:
        if abs(S - self.S) > 1e-6:
            self.S = S
            self._layers.clear()
            self._sprites.clear()

    def look(self, p, view):
        k = (view.slot, p.key, p.role, p.model)
        lk = self._looks.get(k)
        if lk is None:
            if len(self._looks) > 500:
                self._looks.clear()
            lk = self._looks[k] = A.Look(p)
        return lk

    @staticmethod
    def _node(v):
        lat = math.radians(-45 + 90 * h01(v.title, "lat"))
        lon = 2 * math.pi * h01(v.title, "lon")
        return (lat, lon, v.title)

    # ------------------------------------------------------------ caching
    def _layer(self, name, key, make) -> Raster:
        r = self._layers.get(name)
        if r is None or r.key != key:
            r = make()
            r.key = key
            self._layers[name] = r
        return r

    def _sprite(self, key, make):
        """make() -> (surf, ax, ay) with the anchor in design units from the top-left."""
        e = self._sprites.get(key)
        if e is None:
            surf, ax, ay = make()
            e = [surf, ax, ay, surf.get_width() / self.S, surf.get_height() / self.S, 0.0]
            self._sprites[key] = e
        e[5] = self._clock
        return e

    def _prune(self) -> None:
        if len(self._sprites) > 600 or int(self._clock) % 3 == 0:
            old = self._clock - 4.0
            for k in [k for k, e in self._sprites.items() if e[5] < old]:
                del self._sprites[k]

    def _local_sprite(self, key, bounds, k_design, draw):
        """Sprite drawn in local metres (y up); anchor = the local origin."""
        def make():
            kp = k_design * self.S
            x0, y0, x1, y1 = bounds
            w = math.ceil((x1 - x0) * kp) + 2
            h = math.ceil((y1 - y0) * kp) + 2
            surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, w, h)
            cr = cairo.Context(surf)
            cr.translate(-x0 * kp + 1, y1 * kp + 1)
            cr.scale(kp, -kp)
            draw(cr)
            surf.flush()
            return surf, (-x0 * kp + 1) / self.S, (y1 * kp + 1) / self.S
        return self._sprite(key, make)

    def _design_sprite(self, key, w, h, ax, ay, draw):
        """Sprite drawn in design px around its anchor (ax, ay inside a w x h box)."""
        def make():
            S = self.S
            surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, max(1, math.ceil(w * S)),
                                      max(1, math.ceil(h * S)))
            cr = cairo.Context(surf)
            cr.scale(S, S)
            cr.translate(ax, ay)
            draw(cr)
            surf.flush()
            return surf, ax, ay
        return self._sprite(key, make)

    @staticmethod
    def _op(e, x, y, alpha=1.0):
        return ("tex", e[0], x - e[1], y - e[2], e[3], e[4], alpha)

    def _glow(self, rgb, r):
        rr = r * 4
        return self._design_sprite(("glow", rgb, round(r, 1)), rr * 2, rr * 2, rr, rr,
                                   lambda cr: A.glow_dot(cr, 0, 0, r, rgb, 1.0))

    def _text_sprite(self, s, px, rgb, weight="Bold", fam="Adwaita Sans", spacing=0.0, alpha=1.0):
        key = ("txt", s, px, rgb, weight, fam, spacing, alpha)
        e = self._sprites.get(key)
        if e is not None:
            e[5] = self._clock
            return e
        w = self._measure(s, px, weight, fam, spacing)
        h = px * 1.6
        return self._design_sprite(key, w + 4, h, 2, h / 2,
                                   lambda cr: text(cr, s, 0, 0, px, rgb, a=alpha, weight=weight, fam=fam,
                                                   spacing=spacing))

    def _measure(self, s, px, weight, fam, spacing):
        """Text width in design units as rendered at the current scale."""
        probe = cairo.Context(cairo.ImageSurface(cairo.FORMAT_ARGB32, 1, 1))
        probe.scale(self.S, self.S)
        return text(probe, s, -9999, -9999, px, WHITE, weight=weight, fam=fam, spacing=spacing) + 2

    # ------------------------------------------------------------ frame
    def frame(self, t: float, now: float, view_rect=None, tag_scale=1.0):
        """Draw ops for time t (animation seconds) at wall-clock `now`.
        view_rect: visible design-space rect (x0, y0, x1, y1) for culling.
        tag_scale: logical px per design unit (hides tags that would be unreadable)."""
        self._clock = time.monotonic()
        vr = view_rect or (0, 0, DW, DH)
        ops: list = []
        hits: list = []
        S = self.S
        Se = min(S, MAX_TEX_W / (EXT[2] - EXT[0]))
        geom = tuple((round(r.z, 3), round(r.e, 3)) for r in self.rows)
        ops.append(self._layer("backdrop", (Se, geom), lambda: raster(EXT, Se, self._draw_backdrop)).op())
        ops += self._rack_leds(t)
        ops += self._big_screen(t, now)
        for sx in (-1, 1):
            key = self._keys.get(f"side{sx}")
            ops.append(self._layer(f"side{sx}", (S, key), lambda sx=sx: self._side_raster(sx)).op())
        ops += self._wall_cards(t)
        tags: list = []
        for r in reversed(self.rows):
            ops += self._row(r, t, tags, hits, vr)
        ops += self._motes(t)
        if tag_scale > 0:
            ops += self._tags(tags, t, hits, tag_scale)
        ops.append(self._layer("front", Se, lambda: raster(EXT, Se, self._draw_front)).op())
        self._prune()
        self.last_hits = hits
        return ops, hits

    # ------------------------------------------------------------ backdrop
    def _draw_backdrop(self, cr) -> None:
        P = CAM.p
        cr.set_source_rgb(0.012, 0.018, 0.035)
        cr.paint()
        # ceiling: dark coffers with light strips converging to the wall
        ct = P(0, WALL_TOP + 3, ZW)[1]
        quad(cr, [P(-WALL_X, WALL_TOP + 3, ZW), P(WALL_X, WALL_TOP + 3, ZW), P(WALL_X, WALL_TOP + 3, 4.0),
                  P(-WALL_X, WALL_TOP + 3, 4.0)])
        g = cairo.LinearGradient(0, ct, 0, EXT[1])
        g.add_color_stop_rgb(0, 0.03, 0.045, 0.075)
        g.add_color_stop_rgb(1, 0.01, 0.014, 0.025)
        cr.set_source(g)
        cr.fill()
        for x in (-6.0, -2.0, 2.0, 6.0):
            _glow_line(cr, [P(x, WALL_TOP + 2.95, ZW), P(x, WALL_TOP + 2.95, 4.0)], ICE,
                       ((7, 0.03), (2.5, 0.12), (1, 0.35)))
        # floor
        quad(cr, [P(-WALL_X, 0, ZW), P(WALL_X, 0, ZW), P(WALL_X, 0, 3.0), P(-WALL_X, 0, 3.0)])
        g = cairo.LinearGradient(0, P(0, 0, ZW)[1], 0, EXT[3])
        g.add_color_stop_rgb(0, 0.05, 0.08, 0.13)
        g.add_color_stop_rgb(0.35, 0.025, 0.04, 0.07)
        g.add_color_stop_rgb(1, 0.012, 0.018, 0.03)
        cr.set_source(g)
        cr.fill()
        cr.set_line_width(1.0)
        cr.set_source_rgba(0.4, 0.7, 1.0, 0.06)
        for x in range(-11, 12):
            cr.move_to(*P(x, 0, ZW))
            cr.line_to(*P(x, 0, 3.0))
        z = ZW
        while z > 3.5:
            cr.move_to(*P(-WALL_X, 0, z))
            cr.line_to(*P(WALL_X, 0, z))
            z -= 1.0
        cr.stroke()
        # side walls with LED strips
        for sx in (-1, 1):
            x = sx * WALL_X
            quad(cr, [P(x, 0, ZW), P(x, WALL_TOP + 3, ZW), P(x, WALL_TOP + 3, 2.5), P(x, 0, 2.5)])
            g = cairo.LinearGradient(P(x, 0, ZW)[0], 0, P(x, 0, 6)[0], 0)
            g.add_color_stop_rgb(0, 0.04, 0.06, 0.1)
            g.add_color_stop_rgb(1, 0.015, 0.02, 0.035)
            cr.set_source(g)
            cr.fill()
            cr.set_source_rgba(0, 0, 0, 0.5)
            cr.set_line_width(3)
            for zz in (16.0, 14.0, 12.0, 10.0):
                cr.move_to(*P(x, 0, zz))
                cr.line_to(*P(x, WALL_TOP + 3, zz))
            cr.stroke()
            for yy, col, a in ((0.9, ORANGE, 0.9), (WALL_TOP - 0.3, CYAN, 0.6)):
                _glow_line(cr, [P(x, yy, ZW), P(x, yy, 3.0)], col, ((10, 0.06), (4, 0.18), (1.6, a)))
        # back wall
        tl, br = P(-WALL_X, WALL_TOP + 3, ZW), P(WALL_X, 0, ZW)
        cr.rectangle(tl[0], tl[1], br[0] - tl[0], br[1] - tl[1])
        g = cairo.LinearGradient(0, tl[1], 0, br[1])
        g.add_color_stop_rgb(0, 0.03, 0.045, 0.08)
        g.add_color_stop_rgb(1, 0.05, 0.07, 0.11)
        cr.set_source(g)
        cr.fill()
        # big-screen bezel
        x0, y0, W, H = screen_rect()
        rrect(cr, x0 - 10, y0 - 10, W + 20, H + 20, 6)
        cr.set_source_rgb(0.02, 0.025, 0.035)
        cr.fill()
        for wdt, al in ((26, 0.05), (12, 0.1), (3, 0.5)):
            cr.set_operator(A.ADD)
            cr.set_source_rgba(*CYAN, al)
            cr.set_line_width(wdt)
            rrect(cr, x0 - 10, y0 - 10, W + 20, H + 20, 6)
            cr.stroke()
            cr.set_operator(A.OVER)
        _glow_line(cr, [P(-WALL_X, 0.25, ZW), P(WALL_X, 0.25, ZW)], ORANGE, ((14, 0.07), (5, 0.2), (2, 1.0)))
        # side-screen frames
        for sx in (-1, 1):
            q = side_quad(sx)
            quad(cr, [(q[0][0] - 6 * sx, q[0][1] - 6), (q[1][0] + 6 * sx, q[1][1] - 6),
                      (q[2][0] + 6 * sx, q[2][1] + 6), (q[3][0] - 6 * sx, q[3][1] + 6)])
            cr.set_source_rgb(0.02, 0.025, 0.035)
            cr.fill()
        for sx in (-1, 1):
            for za in A.RACK_Z:
                A.rack(cr, sx, za)
        # reflection of the wall on the floor
        cr.set_operator(A.ADD)
        g = cairo.LinearGradient(0, P(0, 0, ZW)[1], 0, P(0, 0, 12.0)[1])
        g.add_color_stop_rgba(0, *CYAN, 0.16)
        g.add_color_stop_rgba(1, *CYAN, 0.0)
        quad(cr, [P(SCR[0], 0, ZW), P(SCR[2], 0, ZW), P(SCR[2] * 1.2, 0, 9.0), P(SCR[0] * 1.2, 0, 9.0)])
        cr.set_source(g)
        cr.fill()
        cr.set_operator(A.OVER)
        # tiers, far to near
        for r in reversed(self.rows):
            e, z = r.e, r.z
            zn, zf = z - 1.05, z + 1.0
            quad(cr, [P(-WALL_X, e, zf), P(WALL_X, e, zf), P(WALL_X, e, zn), P(-WALL_X, e, zn)])
            g = cairo.LinearGradient(0, P(0, e, zf)[1], 0, P(0, e, zn)[1])
            g.add_color_stop_rgb(0, 0.035, 0.05, 0.08)
            g.add_color_stop_rgb(1, 0.02, 0.03, 0.05)
            cr.set_source(g)
            cr.fill()
            if e > 0:
                f = 9.0 / z
                _glow_line(cr, [P(-WALL_X, e, zf), P(WALL_X, e, zf)], CYAN,
                           ((8 * f, 0.07), (3 * f, 0.2), (1.2 * f, 0.85)))
        # haze: the light of the wall in the air
        cr.set_operator(A.ADD)
        a, b = P(SCR[0], SCR[1], ZW), P(SCR[2], SCR[1], ZW)
        c, d = P(SCR[2] * 1.3, 0, 8.0), P(SCR[0] * 1.3, 0, 8.0)
        g = cairo.LinearGradient(0, a[1], 0, c[1])
        g.add_color_stop_rgba(0, *CYAN, 0.075)
        g.add_color_stop_rgba(1, *CYAN, 0.0)
        quad(cr, [a, b, c, d])
        cr.set_source(g)
        cr.fill()
        cr.set_operator(A.OVER)

    def _draw_front(self, cr) -> None:
        P = CAM.p
        y = P(0, 4.2, 5.0)[1]
        x0, x1, y1 = EXT[0], EXT[2], EXT[3]
        g = cairo.LinearGradient(0, y, 0, y1)
        g.add_color_stop_rgba(0, 0.05, 0.1, 0.16, 0.45)
        g.add_color_stop_rgba(1, 0.01, 0.02, 0.04, 0.92)
        cr.rectangle(x0, y, x1 - x0, y1 - y)
        cr.set_source(g)
        cr.fill()
        cr.set_operator(A.ADD)
        for i in range(7):
            x = 120 + i * 280 + 40 * math.sin(i * 3.1)
            g = cairo.LinearGradient(x, y, x + 120, DH)
            g.add_color_stop_rgba(0, 1, 1, 1, 0.0)
            g.add_color_stop_rgba(0.5, 1, 1, 1, 0.03)
            g.add_color_stop_rgba(1, 1, 1, 1, 0.0)
            quad(cr, [(x, y), (x + 50, y), (x + 170, y1), (x + 120, y1)])
            cr.set_source(g)
            cr.fill()
        cr.set_operator(A.OVER)
        cr.set_source_rgb(0.03, 0.035, 0.045)
        cr.rectangle(x0, y - 7, x1 - x0, 14)
        cr.fill()
        for i in range(-5, 6):
            cr.rectangle(DW / 2 + i * 330 - 6, y, 12, y1 - y)
        cr.fill()
        _glow_line(cr, [(x0, y - 7), (x1, y - 7)], ORANGE, ((18, 0.05), (7, 0.14), (2, 0.95)))
        g = cairo.RadialGradient(DW / 2, DH * 0.45, DH * 0.35, DW / 2, DH * 0.45, DH * 1.25)
        g.add_color_stop_rgba(0, 0, 0, 0, 0)
        g.add_color_stop_rgba(0.8, 0, 0, 0, 0.5)
        g.add_color_stop_rgba(1, 0, 0, 0, 0.7)
        cr.set_source(g)
        cr.rectangle(EXT[0], EXT[1], EXT[2] - EXT[0], EXT[3] - EXT[1])
        cr.fill()

    def _rack_leds(self, t):
        state = int(t / 0.55) % 3 if not self.calm else 0
        ops = []
        for sx in (-1, 1):
            pts = []
            x = sx * (WALL_X - A.RACK_D)
            for za in A.RACK_Z:
                pts += [CAM.p(x, 0, za), CAM.p(x, A.RACK_H, za + A.RACK_W)]
            box = _bbox(pts, 4)
            r = self._layer(f"leds{sx}:{state}", (self.S, state),
                            lambda sx=sx, box=box, st=state: raster(box, self.S, lambda cr: _draw_leds(cr, sx, st)))
            ops.append(r.op())
        return ops

    # ------------------------------------------------------------ big screen
    def _screen_key(self):
        sessions = {s.get("session_id"): s for s in self.snap.get("sessions") or []}
        rows = []
        for v in self.views:
            lead = v.people[0] if v.people else None
            cur = (sessions.get(v.session_id) or {}).get("current") or {}
            running = sum(1 for p in v.people if p.role in ("agent", "contractor") and p.light == "red")
            rows.append((v.title, v.lit, lead.light if lead else None, lead.status_text if lead else "",
                         (cur.get("tool"), cur.get("summary")) if lead and lead.light == "red" else None, running))
        return (tuple(rows), repr(self._gauge_cells()))

    def _gauge_cells(self):
        usage = self.snap.get("usage") or {}
        tot = self.snap.get("totals") or {}
        cells = []
        for key, label in (("five_hour", "5-HOUR LIMIT"), ("seven_day", "WEEKLY LIMIT")):
            u = usage.get(key)
            cells.append((label, "pct", None if not u else u.get("used_percentage")))
        tok = usage.get("tokens_today")
        ntok = sum(v or 0 for v in tok.values()) if isinstance(tok, dict) else None
        cells.append(("TOKENS TODAY", "txt", A.fmt_n(ntok) if ntok is not None else "N/A"))
        cells.append(("AGENTS RUNNING", "txt", str(tot.get("agents_running", "N/A"))))
        cells.append(("LIVE SESSIONS", "txt", str(tot.get("live", "N/A"))))
        cpu = tot.get("cpu_percent")
        cells.append(("CPU", "txt", f"{cpu:.1f}%" if isinstance(cpu, (int, float)) else "N/A"))
        return cells

    def _big_screen(self, t, now):
        x0, y0, W, H = screen_rect()
        ops = [self._layer("screen", (self.S, self._keys.get("screen")),
                           lambda: raster((x0, y0, x0 + W, y0 + H), self.S, self._draw_screen_base)).op()]
        # globe
        gx, gy, R = self._globe_geom()
        step = 0 if self.calm else int(t * GLOBE_SPEED / GLOBE_STEP)
        rot = step * GLOBE_STEP
        orbits = self._orbits()
        gkey = (self.S, step, tuple(a[0][2] + a[1][2] for a in self._arcs), tuple(o[:3] for o in orbits))
        ext = R * 1.42
        ops.append(self._layer("globe", gkey, lambda: raster((gx - ext, gy - ext, gx + ext, gy + ext), self.S,
                                                             lambda cr: self._draw_globe(cr, gx, gy, R, rot,
                                                                                         orbits))).op())
        ops += self._globe_live(t, gx, gy, R, rot, orbits)
        # feed
        fx, fy, fw, fh = x0 + W - 344, y0 + 40, 330, H - 108
        lh = 21
        box = (fx + 2, fy + 30, fx + fw - 2, fy + fh - 2)
        hl = tuple(min(10, int((now - ev["arrived"]) / 0.12)) for ev in self.feed[:3])
        fkey = (self.S, tuple(ev.get("id", id(ev)) for ev in self.feed[:int((fh - 40) // lh) + 1]), hl)
        feed = self._layer("feed", fkey, lambda: raster(box, self.S, lambda cr: self._draw_feed(
            cr, fx, fy, fw, fh, lh, now)))
        slide = max(0.0, 1 - (now - self.feed[0]["arrived"]) / 0.45) if self.feed and not self.calm else 0.0
        ops.append(("clip", box[0], box[1], box[2] - box[0], box[3] - box[1]))
        ops.append(feed.op(dy=-slide * lh))
        ops.append(("unclip",))
        # header clock + LIVE
        lt, ut = time.localtime(now), time.gmtime(now)
        clock = time.strftime("%H:%M:%S", lt) + " LOCAL   " + time.strftime("%H:%M", ut) + " UTC"
        e = self._text_sprite(clock, 12, ICE, fam="Adwaita Mono")
        ops.append(self._op(e, x0 + W - 92 - e[3] + 2, y0 + 15))
        on = self.calm or (t % 1.2) < 0.8
        ops.append(self._op(self._glow(LIGHT["red"], 4), x0 + W - 72, y0 + 15, 1.0 if on else 0.25))
        # scan sweep
        if not self.calm:
            sy = (t * 60) % (H + 120) - 60
            top, bot = max(y0, y0 + sy - 40), min(y0 + H, y0 + sy + 4)
            if bot > top:
                ops.append(("vgrad", x0, top, W, bot - top,
                            [(0.0, (*CYAN, 0.0)), (1.0, (*CYAN, 0.07))]))
        ops.append(self._layer("screen_over", self.S, lambda: raster((x0, y0, x0 + W, y0 + H), self.S,
                                                                     lambda cr: _draw_screen_over(cr, x0, y0, W, H))).op())
        return ops

    def _globe_geom(self):
        x0, y0, W, H = screen_rect()
        return x0 + W * 0.5, y0 + 40 + (H - 108) / 2 + 6, (H - 108) * 0.44

    def _orbits(self):
        out = []
        for v in self.views:
            running = [p for p in v.people if p.role in ("agent", "contractor") and p.light == "red"]
            for i, p in enumerate(running):
                key = p.key + v.title
                inc = 0.5 + 0.9 * h01(key, "inc")
                rr = 1.16 + 0.07 * (i % 3)
                out.append((key, round(inc, 4), rr, p, v))
        return out

    def _draw_screen_base(self, cr) -> None:
        x0, y0, W, H = screen_rect()
        cr.translate(x0, y0)
        g = cairo.LinearGradient(0, 0, 0, H)
        g.add_color_stop_rgb(0, 0.01, 0.045, 0.09)
        g.add_color_stop_rgb(1, 0.005, 0.025, 0.055)
        cr.set_source(g)
        cr.rectangle(0, 0, W, H)
        cr.fill()
        cr.set_source_rgba(*CYAN, 0.07)
        for gx in range(8, int(W), 16):
            for gy in range(40, int(H) - 4, 16):
                cr.rectangle(gx, gy, 1.2, 1.2)
        cr.fill()
        # header
        cr.set_source_rgba(*CYAN, 0.08)
        cr.rectangle(0, 0, W, 30)
        cr.fill()
        cr.set_source_rgba(*CYAN, 0.5)
        cr.set_line_width(1)
        cr.move_to(0, 30.5)
        cr.line_to(W, 30.5)
        cr.stroke()
        A.emblem(cr, 22, 15, 9, 0.6)
        text(cr, "CLAUDEVILLE  OPERATIONS CENTER", 38, 15, 14, ICE, spacing=1.6)
        text(cr, "AGENT ACTIVITY  //  ALL DEPARTMENTS", W / 2, 15, 11, DIM, spacing=2.0, anchor="c",
             weight="Semibold")
        text(cr, "LIVE", W - 62, 15, 12, LIGHT["red"], spacing=1.5)
        self._draw_depts(cr, 14, 40, 330, H - 108)
        A.panel(cr, W - 344, 40, 330, H - 108, "LIVE FEED")
        if not self.feed:
            text(cr, "Waiting for activity…", W - 330, 62, 10.5, DIM, weight="Medium")
        self._draw_gauges(cr, 14, H - 60, W - 28, 50)

    def _draw_depts(self, cr, x, y, w, h) -> None:
        A.panel(cr, x, y, w, h, "DEPARTMENTS")
        sessions = {s.get("session_id"): s for s in self.snap.get("sessions") or []}
        if not self.views:
            text(cr, "No departments", x + 14, y + 48, 11, DIM)
            return
        yy = y + 34
        rh = min(46, (h - 40) / max(1, len(self.views)))
        for v in self.views:
            if yy + rh > y + h + 2:
                break
            lead = v.people[0] if v.people else None
            col = LIGHT.get(lead.light, LIGHT["off"]) if (lead and v.lit) else LIGHT["off"]
            sess = sessions.get(v.session_id) or {}
            A.glow_dot(cr, x + 16, yy + 10, 3.5, col, 1.0 if v.lit else 0.35)
            text(cr, v.title.upper(), x + 30, yy + 10, 13, WHITE if v.lit else DIM, max_w=w - 120, spacing=0.8)
            running = sum(1 for p in v.people if p.role in ("agent", "contractor") and p.light == "red")
            right = f"{running} AGENT{'S' if running != 1 else ''}" if v.lit else "OFFLINE"
            text(cr, right, x + w - 12, yy + 10, 10, col if v.lit else DIM, anchor="r", spacing=1)
            sub = lead.status_text if lead else ""
            cur = (sess.get("current") or {}) if lead and lead.light == "red" else {}
            if cur.get("tool"):
                sub = f"{cur.get('tool')}  {cur.get('summary') or ''}"
            if rh >= 34:
                text(cr, sub, x + 30, yy + 27, 10.5, DIM, weight="Medium", max_w=w - 44,
                     fam="Adwaita Mono" if cur else "Adwaita Sans")
            cr.set_source_rgba(*CYAN, 0.1)
            cr.rectangle(x + 10, yy + rh - 4, w - 20, 1)
            cr.fill()
            yy += rh

    def _draw_feed(self, cr, x, y, w, h, lh, now) -> None:
        n = int((h - 40) // lh)
        yy = y + 42
        for i, ev in enumerate(self.feed[:n + 1]):
            age = now - ev["arrived"]
            if age < 1.2 and not self.calm:
                cr.set_source_rgba(*CYAN, 0.16 * (1 - age / 1.2))
                cr.rectangle(x + 4, yy - lh / 2 + 1, w - 8, lh - 2)
                cr.fill()
            col = LIGHT["red"] if ev.get("is_error") else (ICE if i < 3 else DIM)
            ts = time.strftime("%H:%M:%S", time.localtime((ev.get("ts") or 0) / 1000))
            text(cr, ts, x + 12, yy, 10, DIM, fam="Adwaita Mono", weight="Regular")
            text(cr, (ev.get("project") or "").upper(), x + 76, yy, 10, ORANGE, max_w=78, spacing=0.5)
            what = ev.get("tool") or KIND_TEXT.get(ev.get("kind"), (ev.get("kind") or "").upper())
            text(cr, f"{what}  {ev.get('summary') or ''}", x + 158, yy, 10.5, col, fam="Adwaita Mono",
                 weight="Regular", max_w=w - 168)
            yy += lh

    def _draw_gauges(self, cr, x, y, w, h) -> None:
        cells = self._gauge_cells()
        cw = w / len(cells)
        for i, (label, kind, val) in enumerate(cells):
            cx = x + i * cw
            cr.set_source_rgba(*CYAN, 0.06)
            rrect(cr, cx + 4, y, cw - 8, h, 4)
            cr.fill()
            cr.set_source_rgba(*CYAN, 0.25)
            cr.set_line_width(1)
            rrect(cr, cx + 4.5, y + 0.5, cw - 9, h - 1, 4)
            cr.stroke()
            text(cr, label, cx + 16, y + 13, 9.5, DIM, spacing=1.5)
            if kind == "pct":
                if not isinstance(val, (int, float)):
                    text(cr, "UNAVAILABLE", cx + 16, y + 33, 12, DIM, spacing=1)
                    continue
                pct = max(0.0, min(100.0, float(val)))
                col = LIGHT["green"] if pct < 60 else LIGHT["yellow"] if pct < 85 else LIGHT["red"]
                segs = 24
                bw = (cw - 90) / segs
                for sgi in range(segs):
                    lit = (sgi + 0.5) / segs * 100 <= pct
                    cr.set_source_rgba(*(col if lit else CYAN), 0.9 if lit else 0.12)
                    cr.rectangle(cx + 16 + sgi * bw, y + 28, bw - 2, 11)
                    cr.fill()
                text(cr, f"{pct:.0f}%", cx + cw - 16, y + 33, 15, col, anchor="r")
            else:
                text(cr, val, cx + 16, y + 34, 18, ICE if val != "N/A" else DIM)

    # ------------------------------------------------------------ globe
    def _draw_globe(self, cr, cx, cy, R, rot, orbits) -> None:
        g = cairo.RadialGradient(cx, cy, R * 0.6, cx, cy, R * 1.35)
        g.add_color_stop_rgba(0, *CYAN, 0.0)
        g.add_color_stop_rgba(0.55, *CYAN, 0.12)
        g.add_color_stop_rgba(1, *CYAN, 0.0)
        cr.set_operator(A.ADD)
        cr.set_source(g)
        cr.arc(cx, cy, R * 1.35, 0, 2 * math.pi)
        cr.fill()
        cr.set_operator(A.OVER)
        g = cairo.RadialGradient(cx - R * 0.3, cy - R * 0.35, 0, cx, cy, R)
        g.add_color_stop_rgba(0, 0.1, 0.35, 0.6, 0.35)
        g.add_color_stop_rgba(1, 0.0, 0.05, 0.12, 0.6)
        cr.set_source(g)
        cr.arc(cx, cy, R, 0, 2 * math.pi)
        cr.fill()
        proj = _globe_proj(cx, cy, R, rot)
        pv = _globe_proj_unit(cx, cy, R, rot)
        cr.set_line_width(0.8)
        cr.set_source_rgba(*CYAN, 0.12)
        for line in self._graticule:
            _polyline(cr, [pv(u) for u in line])
        cr.stroke()
        # land dots, batched by brightness
        buckets = [[] for _ in range(4)]
        for u in self._globe_dots:
            x, y, z = pv(u)
            if z > 0.02:
                buckets[min(3, int(z * 4))].append((x, y, 0.7 + 1.0 * z))
        cr.set_operator(A.ADD)
        for i, b in enumerate(buckets):
            cr.set_source_rgba(0.4, 0.85, 1.0, 0.18 + 0.6 * (i + 0.5) / 4)
            for x, y, r in b:
                cr.rectangle(x - r / 2, y - r / 2, r, r)
            cr.fill()
        cr.set_operator(A.OVER)
        cr.set_source_rgba(*CYAN, 0.55)
        cr.set_line_width(1.2)
        cr.arc(cx, cy, R, 0, 2 * math.pi)
        cr.stroke()
        # network links between live departments
        cr.set_operator(A.ADD)
        cr.set_line_width(1.2)
        cr.set_source_rgba(*ORANGE, 0.45)
        for _a, _b, pts in self._arcs:
            prev = None
            for lat, lon, alt in pts:
                X, Y, vis = _lift(proj, lat, lon, alt, cx, cy, R)
                if prev is not None and vis and prev[2]:
                    cr.move_to(prev[0], prev[1])
                    cr.line_to(X, Y)
                prev = (X, Y, vis)
            cr.stroke()
        # orbits of running subagents
        for _key, inc, rr, p, _v in orbits:
            fc = A.FAMILY.get(A.family(p.model), ICE)
            cr.set_source_rgba(*fc, 0.16)
            cr.set_line_width(0.8)
            for j in range(65):
                ang = j / 64 * 2 * math.pi
                qx, qy = _orbit_xy(cx, cy, R * rr, inc, ang)
                (cr.move_to if j == 0 else cr.line_to)(qx, qy)
            cr.stroke()
        cr.set_operator(A.OVER)

    def _globe_live(self, t, cx, cy, R, rot, orbits):
        ops = []
        proj = _globe_proj(cx, cy, R, rot)
        for v in self.views:
            lat, lon, _ = self._node(v)
            x, y, z = proj(lat, lon)
            if z <= 0:
                continue
            lead = v.people[0] if v.people else None
            col = LIGHT.get(lead.light, CYAN) if (lead and v.lit) else LIGHT["off"]
            a = 0.35 + 0.65 * z
            if v.lit and lead and lead.light in ("red", "yellow") and not self.calm:
                for k in range(2):
                    ph = (t * 0.8 + k * 0.5) % 1.0
                    step = int(ph * 8)
                    rad = 4 + (step + 0.5) / 8 * 22
                    e = self._design_sprite(("ring", col, step), rad * 2 + 4, rad * 2 + 4, rad + 2, rad + 2,
                                            lambda cr, rad=rad, col=col: _ring(cr, rad, col))
                    ops.append(self._op(e, x, y, (1 - ph) * 0.6 * a))
            ops.append(self._op(self._glow(col, 3.5), x, y, a))
            if z > 0.25:
                e = self._text_sprite(v.title.upper(), 10, mix(col, WHITE, 0.4), spacing=1)
                ops.append(self._op(e, x + 9, y - 9, a))
        # packets along the links of working departments
        busy = {v.title for v in self.views if v.lit and any(p.light == "red" for p in v.people)}
        if not self.calm:
            for na, nb, pts in self._arcs:
                if na[2] not in busy and nb[2] not in busy:
                    continue
                for k in range(2):
                    u = (t * 0.35 + k * 0.5 + h01(na[2] + nb[2])) % 1.0
                    lat, lon, alt = pts[int(u * (len(pts) - 1))]
                    X, Y, vis = _lift(proj, lat, lon, alt, cx, cy, R)
                    if vis:
                        ops.append(self._op(self._glow(ORANGE, 2.2), X, Y))
        # satellites
        for key, inc, rr, p, _v in orbits:
            spd = 0.5 + 0.4 * h01(p.key, "spd")
            ang = (0 if self.calm else t * spd) + 2 * math.pi * h01(p.key, "a0")
            sx, sy = _orbit_xy(cx, cy, R * rr, inc, ang)
            if math.sin(ang) < 0 and math.hypot(sx - cx, sy - cy) < R:
                continue
            fc = A.FAMILY.get(A.family(p.model), ICE)
            ops.append(self._op(self._glow(fc, 2.6), sx, sy))
            ops.append(self._op(self._text_sprite(p.name or "agent", 9.5, fc, weight="Semibold"), sx + 7, sy + 1))
        return ops

    # ------------------------------------------------------------ side screens
    def _side_key(self, sx):
        if sx < 0:
            return tuple((v.title, v.lit, tuple((p.role, p.name, p.light) for p in v.people)) for v in self.views)
        return tuple((s.get("project"), s.get("cpu_percent"), s.get("rss_bytes"), s.get("context_percent"))
                     for s in self.snap.get("sessions") or [])

    def _side_raster(self, sx) -> Raster:
        q = side_quad(sx)
        c = max(1.0, self.S * 1.2)
        w, h = 300, 420
        surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, int(w * c), int(h * c))
        c2 = cairo.Context(surf)
        c2.scale(c, c)
        c2.set_source_rgb(0.01, 0.04, 0.085)
        c2.paint()
        if sx < 0:
            self._draw_roster(c2, w, h)
        else:
            self._draw_resources(c2, w, h)
        surf.flush()

        def draw(cr):
            A.warp(cr, surf, *q)
            cr.set_operator(A.ADD)
            for wdt, al in ((10, 0.06), (2, 0.4)):
                cr.set_source_rgba(*CYAN, al)
                cr.set_line_width(wdt)
                quad(cr, q)
                cr.stroke()
            cr.set_operator(A.OVER)
        return raster(_bbox(q, 8), self.S, draw)

    def _draw_roster(self, cr, w, h) -> None:
        text(cr, "PERSONNEL STATUS", 14, 18, 14, ICE, spacing=1.6)
        cr.set_source_rgba(*CYAN, 0.4)
        cr.rectangle(14, 32, w - 28, 1)
        cr.fill()
        y = 46
        for v in self.views:
            text(cr, v.title.upper(), 14, y + 6, 11, ORANGE if v.lit else DIM, max_w=w - 28, spacing=1)
            y += 18
            x = 14
            for p in v.people:
                col = LIGHT.get(p.light, LIGHT["off"])
                if x + 26 > w - 10:
                    x = 14
                    y += 30
                cr.set_source_rgba(*col, 0.21)
                rrect(cr, x, y, 24, 24, 3)
                cr.fill()
                cr.set_source_rgba(*col, 0.95)
                cr.set_line_width(1.4)
                rrect(cr, x + 0.7, y + 0.7, 22.6, 22.6, 3)
                cr.stroke()
                ch = "L" if p.role == "lead" else ("·" if p.role == "filler" else (p.name or "?")[0].upper())
                text(cr, ch, x + 12, y + 12, 12, col, anchor="c")
                x += 30
            y += 38
            if y > h - 30:
                break

    def _draw_resources(self, cr, w, h) -> None:
        text(cr, "SYSTEM RESOURCES", 14, 18, 14, ICE, spacing=1.6)
        cr.set_source_rgba(*CYAN, 0.4)
        cr.rectangle(14, 32, w - 28, 1)
        cr.fill()
        y = 52
        sessions = self.snap.get("sessions") or []
        if not sessions:
            text(cr, "No live sessions", 14, y, 11, DIM)
        for s in sessions:
            text(cr, (s.get("project") or "?").upper(), 14, y, 11, ORANGE, max_w=w - 28, spacing=1)
            cpu, rss, ctx = s.get("cpu_percent"), s.get("rss_bytes"), s.get("context_percent")
            for label, val, frac in (("CPU", f"{cpu:.1f}%" if cpu is not None else "N/A", (cpu or 0) / 100),
                                     ("MEM", f"{rss / 2**20:.0f} MB" if rss else "N/A", (rss or 0) / (1 << 30)),
                                     ("CTX", f"{ctx:.0f}%" if ctx is not None else "N/A", (ctx or 0) / 100)):
                y += 18
                text(cr, label, 14, y, 9.5, DIM, spacing=1)
                cr.set_source_rgba(*CYAN, 0.12)
                cr.rectangle(52, y - 4, w - 140, 8)
                cr.fill()
                cr.set_source_rgba(*CYAN, 0.85)
                cr.rectangle(52, y - 4, (w - 140) * max(0.0, min(1.0, frac)), 8)
                cr.fill()
                text(cr, val, w - 14, y, 10, ICE, anchor="r", fam="Adwaita Mono", weight="Regular")
            y += 30
            if y > h - 40:
                break

    # ------------------------------------------------------------ wall cards
    def _cards(self):
        n, span = 6, 18.0
        w = span / n
        out = []
        for i in range(n):
            xa = -span / 2 + i * w + 0.25
            a, b = CAM.p(xa, 1.75, ZW), CAM.p(xa + w - 0.5, 0.75, ZW)
            out.append((a[0], a[1], b[0] - a[0], b[1] - a[1]))
        return out

    def _wall_cards(self, t):
        cards = self._cards()
        key = (self.S, self._keys.get("cards"))
        box = (cards[0][0] - 4, cards[0][1] - 4, cards[-1][0] + cards[-1][2] + 4, cards[0][1] + cards[0][3] + 4)
        ops = [self._layer("cards", key, lambda: raster(box, self.S, lambda cr: self._draw_cards(cr, cards))).op()]
        if self.calm:
            return ops
        for (x, y, cw, ch), v in zip(cards, self.views):
            bx = x + 8
            for p in v.people:
                if bx > x + cw - 10:
                    break
                if p.light == "red" and v.lit:
                    hh = 6 + 8 * (0.5 + 0.5 * math.sin(t * 6 + h01(p.key) * 6))
                    ops.append(("color", (*LIGHT["red"], 0.85), bx, y + ch - 6 - hh, 5, hh))
                bx += 8
        return ops

    def _draw_cards(self, cr, cards) -> None:
        for i, (x, y, cw, ch) in enumerate(cards):
            rrect(cr, x, y, cw, ch, 3)
            cr.set_source_rgb(0.01, 0.035, 0.07)
            cr.fill_preserve()
            cr.set_source_rgba(*CYAN, 0.35)
            cr.set_line_width(1)
            cr.stroke()
            if i >= len(self.views):
                A.emblem(cr, x + cw / 2, y + ch / 2, 9, 1.0, 0.35)
                continue
            v = self.views[i]
            lead = v.people[0]
            col = LIGHT.get(lead.light, CYAN) if v.lit else LIGHT["off"]
            text(cr, v.title.upper(), x + 8, y + 11, 9, ICE if v.lit else DIM, max_w=cw - 26, spacing=0.8)
            A.glow_dot(cr, x + cw - 10, y + 11, 2.5, col, 1 if v.lit else 0.3)
            text(cr, lead.status_text.upper() if v.lit else "OFFLINE", x + 8, y + 26, 8.5, col, max_w=cw - 14,
                 spacing=0.6)
            bx = x + 8
            for p in v.people:
                if bx > x + cw - 10:
                    break
                if not (p.light == "red" and v.lit):
                    cr.set_source_rgba(*LIGHT.get(p.light if v.lit else "off", LIGHT["off"]), 0.85)
                    cr.rectangle(bx, y + ch - 12, 5, 6)
                    cr.fill()
                bx += 8

    # ------------------------------------------------------------ rows
    def _row_key(self, r):
        seats = []
        for v, ss in r.banks:
            seats.append((v.slot, v.lit, tuple((p.key, p.role, pose_for(p, v), round(x, 3)) for p, x in ss)))
        return (round(r.z, 3), round(r.e, 3), r.pitch, tuple(seats), tuple(round(x, 3) for x in r.spares),
                tuple(sorted(r.more.items())))

    def _row_bbox(self, r):
        P = CAM.p
        top = P(0, r.e + 0.76 + 0.42 + 0.03, r.z + 0.55)[1]
        bot = P(0, r.e - 0.03, r.z - 0.38)[1]
        return (0.0, top - 6, DW, bot + 4)

    def _row(self, r, t, tags, hits, vr):
        P = CAM.p
        e, z = r.e, r.z
        Sb = min(self.S, MAX_TEX_W / DW)
        key = self._keys.get(id(r)) or self._row_key(r)
        bbox = self._row_bbox(r)
        ops = [self._layer(f"row{round(z, 3)}", (Sb, key),
                           lambda: raster(bbox, Sb, lambda cr: self._draw_row_static(cr, r))).op()]
        k = CAM.k(z)
        zc = z - 0.38
        kc = CAM.k(zc)
        for v, seats in r.banks:
            if not seats:
                continue
            xa = seats[0][1] - r.pitch / 2
            sx, sy = P(xa - 0.25, e + 1.05, z + 0.3)
            lead = v.people[0]
            col = LIGHT.get(lead.light, CYAN) if v.lit else LIGHT["off"]
            label = v.title.upper()
            if self._more.get(v.slot):
                label += f"  +{self._more[v.slot]} MORE"
            if any(p.role == "lead" for p, _x in seats):     # one sign per department
                tags.append(("sign", sx, sy, max(9.0, min(13.0, k * 0.1)), label, col, v.lit, None, None))
            if not v.lit:
                continue
            front = []      # standing lead / walkers: drawn after the seated row
            for p, x in seats:
                pose = pose_for(p, v)
                ph = h01(p.key + v.title) * 6.28
                cx, cy = P(x, e, zc)
                visible = vr[0] - 120 < cx < vr[2] + 120 and vr[1] - 200 < cy < vr[3] + 60
                # monitor contents
                if visible:
                    ops += self._monitor_ops(p, pose, x, e, z, t, ph)
                # floor glow (steady ones are part of the row layer)
                if p.light == "red":
                    gx, gy = P(x, e, z - 0.15)
                    pa = 0.3 + (0.12 * math.sin(t * 3 + ph) if not self.calm else 0)
                    ops.append(self._op(self._floor_glow(LIGHT["red"], k), gx, gy, pa))
                wk = None
                if pose == "idle" and p.role == "agent":
                    idx, n = self._walk_idx.get((v.slot, p.key), (0, 0))
                    wk = walk_state(t, x, p.key, idx, n, self.calm)
                lk = self.look(p, v)
                if pose == "stand" or wk is not None:
                    ops.append(self._op(self._chair(kc), cx, cy))
                    front.append((p, lk, pose, x, wk, ph))
                    continue
                if not visible:
                    continue
                e_ = self._seated(lk, p.light, pose, t, ph, kc)
                op = self._op(e_, cx, cy)
                ops.append(op)
                hits.append((op[2], op[3], op[4], op[5], p, v))
                if p.name and p.role != "filler":
                    hx, hy = P(x, e + 1.78, zc)
                    tags.append(("tag", hx, hy, max(8.0, min(11.5, kc * 0.085)), p.name, LIGHT.get(p.light, CYAN),
                                 True, None, (p, v)))
            for p, lk, pose, x, wk, ph in front:
                if pose == "stand":
                    zs = z - 0.85
                    ks = CAM.k(zs)
                    sx2, sy2 = P(x + 0.1, e, zs)
                    pr = 0.5 + (0.15 * math.sin(t * 3) if not self.calm else 0)
                    ring = self._halo(ks)
                    ops.append(("tex", ring[0], sx2 - ring[1] * pr / 0.5, sy2 - ring[2] * pr / 0.5,
                                ring[3] * pr / 0.5, ring[4] * pr / 0.5, 0.9))
                    e_ = self._standing(lk, p.light, t, ph, ks)
                    op = self._op(e_, sx2, sy2)
                    ops.append(op)
                    hits.append((op[2], op[3], op[4], op[5], p, v))
                    hx, hy = P(x + 0.1, e + 2.02, zs)
                    tags.append(("tag", hx, hy, max(8.0, min(12.0, ks * 0.09)), p.name or "Lead", LIGHT["yellow"],
                                 True, "WAITING FOR YOU", (p, v)))
                else:
                    wx, d, moving = wk
                    zw = z - 0.95
                    kw = CAM.k(zw)
                    px_, py_ = P(wx, e, zw)
                    e_ = self._walker(lk, t, ph, d, moving, kw)
                    op = self._op(e_, px_, py_)
                    ops.append(op)
                    hits.append((op[2], op[3], op[4], op[5], p, v))
                    hx, hy = P(wx, e + 1.95, zw)
                    tags.append(("wtag", hx, hy, max(8.0, min(11.5, kw * 0.085)), p.name, LIGHT["green"], True, None,
                                 (p, v)))
        return ops

    def _draw_row_static(self, cr, r) -> None:
        e, z = r.e, r.z
        if r.spares:
            seats = [(Spare(f"s{x:.2f}"), x) for x in sorted(r.spares)]
            run = [seats[0]]
            for it in seats[1:]:
                if abs(it[1] - run[-1][1] - r.pitch) < 1e-6:
                    run.append(it)
                else:
                    self._desk(cr, None, run, e, z, r.pitch)
                    run = [it]
            self._desk(cr, None, run, e, z, r.pitch)
            for _p, x in seats:
                self._chair_at(cr, x, e, z)
        k = CAM.k(z)
        for v, seats in r.banks:
            if seats:
                self._desk(cr, v, seats, e, z, r.pitch)
                if not v.lit:
                    for _p, x in seats:
                        self._chair_at(cr, x, e, z)
                    continue
                for p, x in seats:
                    if p.light != "red":
                        gx, gy = CAM.p(x, e, z - 0.15)
                        _floor_glow(cr, gx, gy, k * 0.55, LIGHT.get(p.light, CYAN), 0.3)

    @staticmethod
    def _chair_at(cr, x, e, z):
        zc = z - 0.38
        kc = CAM.k(zc)
        cx, cy = CAM.p(x, e, zc)
        cr.save()
        cr.translate(cx, cy)
        cr.scale(kc, -kc)
        A.empty_chair(cr)
        cr.restore()

    def _desk(self, cr, v, seats, e, z, pitch=SEAT) -> None:
        P = CAM.p
        lit = v is not None and v.lit
        xa, xb = seats[0][1] - pitch / 2, seats[-1][1] + pitch / 2
        top = e + 0.76
        zf = z + 0.85
        quad(cr, [P(xa, top, zf), P(xb, top, zf), P(xb, top, z), P(xa, top, z)])
        g = cairo.LinearGradient(0, P(0, top, zf)[1], 0, P(0, top, z)[1])
        g.add_color_stop_rgb(0, 0.08, 0.1, 0.14)
        g.add_color_stop_rgb(1, 0.05, 0.06, 0.085)
        cr.set_source(g)
        cr.fill()
        a, b = P(xa, top, z), P(xb, e, z)
        cr.rectangle(a[0], a[1], b[0] - a[0], b[1] - a[1])
        cr.set_source_rgb(0.03, 0.035, 0.05)
        cr.fill()
        f = 9 / z
        _glow_line(cr, [P(xa, top, z), P(xb, top, z)], CYAN if lit else (0.2, 0.3, 0.4),
                   ((5 * f, 0.12 * (1 if lit else 0.3)), (1.5 * f, 0.9 * (1 if lit else 0.3))))
        for p, x in seats:
            pose = pose_for(p, v) if v is not None else "spare"
            for i, mx0, mtop, zz, mw in monitors(x, e, z, p.role):
                kk = CAM.k(zz)
                mx, my = P(mx0, mtop, zz)
                cr.save()
                cr.translate(mx, my)
                cr.scale(kk, kk)
                cr.set_source_rgb(0.04, 0.045, 0.05)
                cr.rectangle(mw / 2 - 0.02, 0.3, 0.04, 0.12)
                cr.fill()
                rrect(cr, -0.012, -0.012, mw + 0.024, MON_H + 0.024, 0.012)
                cr.fill()
                A.monitor_static(cr, mw, MON_H, pose)
                cr.restore()
                if pose not in ("empty", "spare"):
                    sx, sy = P(mx0 + mw / 2, top, zz - 0.2)
                    col = A.mon_tint(pose, p.light)
                    cr.save()
                    cr.translate(sx, sy)
                    cr.scale(1, 0.25)
                    gg = cairo.RadialGradient(0, 0, 0, 0, 0, kk * 0.4)
                    gg.add_color_stop_rgba(0, *col, 0.22)
                    gg.add_color_stop_rgba(1, *col, 0)
                    cr.set_operator(A.ADD)
                    cr.set_source(gg)
                    cr.arc(0, 0, kk * 0.4, 0, 2 * math.pi)
                    cr.fill()
                    cr.set_operator(A.OVER)
                    cr.restore()

    def _monitor_ops(self, p, pose, x, e, z, t, ph):
        ops = []
        P = CAM.p
        for i, mx0, mtop, zz, mw in monitors(x, e, z, p.role):
            kk = CAM.k(zz)
            mx, my = P(mx0, mtop, zz)
            w, h = mw * kk, MON_H * kk
            seed = int(h01(p.key + str(i), "code") * 997)
            if pose in ("work", "filler"):
                dim = pose == "filler"
                strip = self._local_flat(("code", seed, dim, round(mw, 3), round(kk, 2)), mw,
                                         (A.CODE_LINES + int(0.3 / A.CODE_LH) + 2) * A.CODE_LH, kk,
                                         lambda cr, mw=mw, seed=seed, dim=dim: A.code_strip(cr, mw, seed, dim))
                speed = 0.0 if self.calm else (2.2 if pose == "work" else 0.6)
                off = ((t * speed + ph) % A.CODE_LINES) * A.CODE_LH * kk
                ops.append(("clip", mx, my, w, h))
                ops.append(self._op(strip, mx, my - off))
                ops.append(("unclip",))
                if pose == "work" and i == 1:
                    gh = h * 0.45
                    gr = self._local_flat(("graph", seed, round(mw, 3), round(kk, 2)), mw, MON_H * 0.45, kk,
                                          lambda cr, mw=mw, seed=seed: A.mini_graph(cr, mw, MON_H * 0.45, seed))
                    ops.append(self._op(gr, mx, my + h - gh))
                if pose == "work" and i == 0 and (self.calm or (t * 2 + ph) % 1 < 0.6):
                    ops.append(("color", (*ICE, 0.9), mx + w * 0.6, my + h - 0.04 * kk, 0.012 * kk,
                                A.CODE_LH * 0.6 * kk))
            elif pose == "stand":
                on = self.calm or (t * 1.5 + ph) % 1 < 0.6
                c = (*LIGHT["yellow"], 0.9 if on else 0.3)
                ops.append(("color", c, mx + w * 0.48, my + h * 0.34, 0.02 * kk, h * 0.2))
                ops.append(("color", c, mx + w * 0.48, my + h * 0.58, 0.02 * kk, 0.02 * kk))
            elif pose == "watch":
                for j in range(3):
                    fr = 0.6 if self.calm else (t * 0.25 + j * 0.3 + ph) % 1
                    yb = my + h * (0.33 + j * 0.13)
                    ops.append(("color", (*LIGHT["yellow"], 0.25), mx + w * 0.25, yb, w * 0.5, 0.025 * kk))
                    ops.append(("color", (*LIGHT["yellow"], 0.9), mx + w * 0.25, yb, w * 0.5 * fr, 0.025 * kk))
            elif pose == "idle":
                r = 0.05 * kk
                a = 0 if self.calm else t + ph
                ops.append(self._op(self._glow(LIGHT["green"], max(0.6, 0.006 * kk)),
                                    mx + w / 2 + r * math.cos(a), my + h / 2 + r * math.sin(a), 0.8))
        return ops

    def _local_flat(self, key, w_m, h_m, k_design, draw):
        """Sprite in metres, y down, anchor top-left."""
        def make():
            kp = k_design * self.S
            surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, max(1, math.ceil(w_m * kp)),
                                      max(1, math.ceil(h_m * kp)))
            cr = cairo.Context(surf)
            cr.scale(kp, kp)
            draw(cr)
            surf.flush()
            return surf, 0.0, 0.0
        return self._sprite(key, make)

    # ------------------------------------------------------------ people sprites
    def _seated(self, lk, light, pose, t, ph, k):
        bob, turn, fr = 0.0, 0.0, 0
        if pose in ("work", "filler") and not self.calm:
            rate = 11.0 if pose == "work" else 4.0
            fr = int(((t * rate + ph) / (2 * math.pi)) * 4) % 4
            bob = 0.006 * math.sin(fr * math.pi / 2)
        elif pose == "idle" and not self.calm:
            s = math.sin(t * 0.35 + ph * 3)
            turn = (1.0 if s > 0 else -1.0) if abs(s) > 0.7 else 0.0
            fr = int(turn)
        key = ("sit", id(lk), light, pose, fr, round(k, 2))
        return self._local_sprite(key, (-0.36, -0.03, 0.36, 1.62), k,
                                  lambda cr: A.draw_seated(cr, lk, light, pose, bob, turn))

    def _standing(self, lk, light, t, ph, k):
        fr = 0 if self.calm else int(((t * 5 + ph) / (2 * math.pi)) * 6) % 6
        blink = (not self.calm) and (t * 1.3 + ph) % 3.0 < 0.12
        wave = 0.35 * math.sin(fr * 2 * math.pi / 6)
        key = ("stand", id(lk), light, fr, blink, round(k, 2))
        return self._local_sprite(key, (-0.34, -0.03, 0.56, 1.9), k,
                                  lambda cr: A.draw_standing_front(cr, lk, light, wave, blink))

    def _walker(self, lk, t, ph, d, moving, k):
        fr = int(((t * 5.5 + ph) / (2 * math.pi)) * 8) % 8 if moving else 0
        s = fr * 2 * math.pi / 8
        key = ("walk", id(lk), d, moving, fr, round(k, 2))
        return self._local_sprite(key, (-0.62, -0.06, 0.62, 1.8), k,
                                  lambda cr: A.draw_walker(cr, lk, s, d, moving))

    def _chair(self, k):
        return self._local_sprite(("chair", round(k, 2)), (-0.3, -0.03, 0.3, 1.1), k, A.empty_chair)

    def _halo(self, k):
        def draw(cr):
            cr.save()
            cr.scale(1, 0.3)
            cr.set_operator(A.ADD)
            cr.set_source_rgba(*LIGHT["yellow"], 0.6)
            cr.set_line_width(0.03)
            cr.arc(0, 0, 0.5, 0, 2 * math.pi)
            cr.stroke()
            cr.restore()
        return self._local_sprite(("halo", round(k, 2)), (-0.53, -0.17, 0.53, 0.17), k, draw)

    def _floor_glow(self, col, k):
        r = k * 0.55
        return self._design_sprite(("floor", col, round(k, 2)), r * 2, r * 0.56 + 2, r, r * 0.28 + 1,
                                   lambda cr: _floor_glow(cr, 0, 0, r, col, 1.0))

    # ------------------------------------------------------------ atmosphere
    MOTES = (330.0, 90.0, 1260.0, 700.0)     # dust in the light of the wall: x, y, w, h

    def _motes(self, t):
        if self.calm:
            return []
        mx, my, mw, mh = self.MOTES
        r = self._layer("motes", self.S, lambda: raster((mx, my, mx + mw, my + mh), self.S, _draw_motes))
        off = (t * 9.0) % mh
        return [("clip", mx, my, mw, mh), r.op(0.85, 0, -off), r.op(0.85, 0, mh - off), ("unclip",)]

    # ------------------------------------------------------------ tags
    def _tags(self, tags, t, hits, tag_scale):
        """Signs and the tags of seated people are one cached layer (placed once,
        re-made when data, zoom or the set of walkers changes); the tags of
        walkers follow them every frame."""
        walking = [tg for tg in tags if tg[0] == "wtag"]
        fixed = [tg for tg in tags if tg[0] != "wtag"]
        key = (self.S, round(tag_scale, 4), self._data_ver, tuple(sorted(tg[8][0].key for tg in walking)))
        layer = self._layers.get("tags")
        if layer is None or layer.key != key:
            items, banners, placed, thits = self._place_tags(fixed, tag_scale, [])
            if items:
                box = (min(i[1] for i in items) - 2, min(i[2] for i in items) - 2,
                       max(i[1] + i[3] for i in items) + 2, max(i[2] + i[4] for i in items) + 2)
            else:
                box = (0, 0, 1, 1)
            layer = raster(box, self.S, lambda cr: _paint_items(cr, items))
            layer.key = key
            self._layers["tags"] = layer
            self._tag_meta = {"banners": banners, "placed": placed, "hits": thits}
        meta = self._tag_meta
        ops = [layer.op()]
        hits += meta["hits"]
        a = 1.0 if self.calm else 0.55 + 0.45 * math.sin(t * 5)
        for e, x, y, w, h in meta["banners"]:
            ops.append(("tex", e[0], x, y, w, h, a))
        if walking:
            items, _b, _p, whits = self._place_tags(walking, tag_scale, list(meta["placed"]))
            ops += [("tex", e[0], x, y, w, h, 1.0) for e, x, y, w, h in items]
            hits += whits
        return ops

    def _place_tags(self, tags, tag_scale, placed):
        """Lay out tags (signs first) lifting any that would cover another.
        Returns (items, banners, placed, hits); items are (sprite, x, y, w, h)."""
        items, banners, hits = [], [], []
        for tg in tags:
            if tg[0] != "sign":
                continue
            _, x, y, fs, s, col, lit, _extra, _ref = tg
            fs = _tag_size(fs, tag_scale)
            e = self._design_tag(("sign", s, col, lit, fs), s, fs, col, lit, sign=True)
            bw, bh = e[3], e[4]
            x = x - bw if x - bw > 8 else x + 8
            items.append((e, x, y - bh / 2, bw, bh))
            placed.append((x, y - bh / 2, bw, bh))
        for tg in tags:
            if tg[0] == "sign":
                continue
            _, x, y, fs, name, col, lit, extra, ref = tg
            fs = _tag_size(fs, tag_scale)
            label = name.upper()
            e = self._design_tag(("tag", label, col, fs), label, fs, col, True)
            bw, bh = e[3], e[4]
            bx, by = x - bw / 2, y - bh
            for _ in range(6):
                hit = [q for q in placed if bx < q[0] + q[2] and q[0] < bx + bw and by < q[1] + q[3]
                       and q[1] < by + bh]
                if not hit:
                    break
                by = min(q[1] for q in hit) - bh - 2
            placed.append((bx, by, bw, bh))
            items.append((e, bx, by, bw, bh))
            if ref is not None:
                hits.append((bx, by, bw, bh, ref[0], ref[1]))
            if extra:
                ex = self._design_tag(("extra", extra, col, fs), extra, fs * 0.85, col, True, banner=True)
                banners.append((ex, x - ex[3] / 2, by - ex[4] - 1, ex[3], ex[4]))
                placed.append((x - ex[3] / 2, by - ex[4] - 1, ex[3], ex[4]))
        return items, banners, placed, hits

    def _design_tag(self, key, s, fs, col, lit, sign=False, banner=False):
        e = self._sprites.get(key)
        if e is not None:
            e[5] = self._clock
            return e
        w = self._measure(s, fs, "Bold", "Adwaita Sans", 1.2 if sign else 0.8)
        if sign:
            bw, bh = w + fs * 2.6, fs * 1.9
        elif banner:
            bw, bh = w + fs * 1.6, fs * 1.5
        else:
            bw, bh = w + fs * 2.2, fs * 1.75

        def draw(cr):
            if sign:
                rrect(cr, 0, 0, bw, bh, 3)
                cr.set_source_rgba(0.01, 0.04, 0.08, 0.82)
                cr.fill_preserve()
                cr.set_source_rgba(*ORANGE, 0.85 if lit else 0.3)
                cr.set_line_width(1.2)
                cr.stroke()
                cr.set_source_rgba(*ORANGE, 0.9 if lit else 0.3)
                cr.rectangle(0, 0, 3, bh)
                cr.fill()
                A.glow_dot(cr, fs * 0.95, bh / 2, fs * 0.22, col, 1 if lit else 0.3)
                text(cr, s, fs * 1.7, bh / 2, fs, WHITE if lit else DIM, spacing=1.2)
            elif banner:
                rrect(cr, 0, 0, bw, bh, 3)
                cr.set_source_rgba(*col, 0.3)
                cr.fill()
                text(cr, s, fs * 0.8, bh / 2, fs, mix(col, WHITE, 0.4), spacing=1)
            else:
                cr.set_source_rgba(0.01, 0.03, 0.06, 0.72)
                rrect(cr, 0.5, 0.5, bw - 1, bh - 1, (bh - 1) / 2)
                cr.fill_preserve()
                cr.set_source_rgba(*col, 0.7)
                cr.set_line_width(1)
                cr.stroke()
                A.glow_dot(cr, fs * 0.85, bh / 2, fs * 0.2, col, 1.0)
                text(cr, s, fs * 1.5, bh / 2, fs, WHITE, spacing=0.8)
        return self._design_sprite(key, bw, bh, 0, 0, draw)


# ----------------------------------------------------------------- helpers
def _tag_size(fs, tag_scale):
    """Design font size whose on-screen size stays readable: TAG_MIN_PX..TAG_MAX_PX."""
    on_screen = max(TAG_MIN_PX, min(TAG_MAX_PX, fs * tag_scale))
    return round(on_screen / tag_scale, 1)


def _glow_line(cr, pts, col, passes):
    cr.set_operator(A.ADD)
    for wdt, al in passes:
        cr.set_source_rgba(*col, al)
        cr.set_line_width(wdt)
        cr.move_to(*pts[0])
        for q in pts[1:]:
            cr.line_to(*q)
        cr.stroke()
    cr.set_operator(A.OVER)


def _draw_leds(cr, sx, state):
    P = CAM.p
    x = sx * (WALL_X - A.RACK_D)
    for za in A.RACK_Z:
        for j in range(3):
            for i in range(6):
                u = h01(f"{sx}{za}{i}{j}", "led")
                on = math.sin(state * 2.1 * (1.5 + 4 * u) + u * 40) > (0.2 if j else -0.4)
                if not on:
                    continue
                col = CYAN if u < 0.55 else (LIGHT["green"] if u < 0.85 else ORANGE)
                zz = za + 0.12 + j * 0.22
                px, py = P(x, 0.35 + i * 0.3, zz)
                r = max(0.8, CAM.k(zz) * 0.018)
                cr.set_source_rgba(*col, 0.95)
                cr.rectangle(px - r, py - r * 0.6, r * 2, r * 1.2)
                cr.fill()


def _draw_screen_over(cr, x0, y0, W, H):
    cr.translate(x0, y0)
    cr.set_source_rgba(0, 0, 0, 0.55)
    cr.set_line_width(1.6)
    for i in range(1, 5):
        cr.move_to(W * i / 5, 0)
        cr.line_to(W * i / 5, H)
    cr.move_to(0, H / 2)
    cr.line_to(W, H / 2)
    cr.stroke()
    g = cairo.LinearGradient(0, 0, W, H)
    g.add_color_stop_rgba(0.0, 1, 1, 1, 0.0)
    g.add_color_stop_rgba(0.42, 1, 1, 1, 0.0)
    g.add_color_stop_rgba(0.5, 1, 1, 1, 0.035)
    g.add_color_stop_rgba(0.58, 1, 1, 1, 0.0)
    cr.set_source(g)
    cr.rectangle(0, 0, W, H)
    cr.fill()


def _floor_glow(cr, x, y, r, col, a):
    cr.save()
    cr.translate(x, y)
    cr.scale(1, 0.28)
    g = cairo.RadialGradient(0, 0, 0, 0, 0, r)
    g.add_color_stop_rgba(0, *col, a)
    g.add_color_stop_rgba(1, *col, 0)
    cr.set_source(g)
    cr.arc(0, 0, r, 0, 2 * math.pi)
    cr.fill()
    cr.restore()


def _ring(cr, rad, col):
    cr.set_source_rgba(*col, 1.0)
    cr.set_line_width(1.4)
    cr.arc(0, 0, rad, 0, 2 * math.pi)
    cr.stroke()


def _draw_motes(cr):
    mx, my, mw, mh = OpsRoom.MOTES
    for i in range(40):
        x = mx + h01(str(i), "mx") * mw
        y = my + h01(str(i), "my") * mh
        r = 0.8 + 1.2 * h01(str(i), "mr")
        cr.set_source_rgba(*ICE, 0.1 + 0.22 * h01(str(i), "ma"))
        cr.arc(x, y, r, 0, 2 * math.pi)
        cr.fill()


def _polyline(cr, pts):
    first = True
    for x, y, z in pts:
        if z < 0:
            first = True
            continue
        (cr.move_to if first else cr.line_to)(x, y)
        first = False


def _globe_proj(cx, cy, R, rot, tilt=0.38):
    ct, st = math.cos(tilt), math.sin(tilt)

    def proj(lat, lon):
        x = math.cos(lat) * math.sin(lon + rot)
        z = math.cos(lat) * math.cos(lon + rot)
        y = math.sin(lat)
        return cx + R * x, cy - R * (y * ct - z * st), y * st + z * ct
    return proj


def _unit(lat, lon):
    """(cos lat sin lon, cos lat cos lon, sin lat): a point on the unit sphere."""
    return (math.cos(lat) * math.sin(lon), math.cos(lat) * math.cos(lon), math.sin(lat))


def _globe_proj_unit(cx, cy, R, rot, tilt=0.38):
    """Like _globe_proj for precomputed unit vectors: rotate about the axis, then tilt."""
    ct, st = math.cos(tilt), math.sin(tilt)
    cr_, sr = math.cos(rot), math.sin(rot)

    def proj(u):
        sx, cz, y = u                      # sin(lon) cos(lat), cos(lon) cos(lat), sin(lat)
        x = sx * cr_ + cz * sr             # cos(lat) sin(lon + rot)
        z = cz * cr_ - sx * sr             # cos(lat) cos(lon + rot)
        return cx + R * x, cy - R * (y * ct - z * st), y * st + z * ct
    return proj


def _orbit_xy(cx, cy, rr, inc, ang):
    return (cx + math.cos(ang) * rr,
            cy + math.sin(ang) * rr * math.cos(inc) * 0.55 - math.cos(ang) * rr * 0.18 * math.sin(inc))


def _lift(proj, lat, lon, alt, cx, cy, R):
    x, y, z = proj(lat, lon)
    X, Y = cx + (x - cx) * alt, cy + (y - cy) * alt
    return X, Y, z > -0.05 or math.hypot(X - cx, Y - cy) > R


def _great_arc(a, b, n=48):
    """Points (lat, lon, altitude) of a raised great-circle arc between two nodes."""
    def vec(lat, lon):
        return (math.cos(lat) * math.cos(lon), math.cos(lat) * math.sin(lon), math.sin(lat))
    va, vb = vec(a[0], a[1]), vec(b[0], b[1])
    dot = max(-1.0, min(1.0, sum(va[i] * vb[i] for i in range(3))))
    om = math.acos(dot)
    if om < 1e-3 or abs(om - math.pi) < 1e-3:
        return None
    pts = []
    for i in range(n + 1):
        u = i / n
        s1, s2 = math.sin((1 - u) * om) / math.sin(om), math.sin(u * om) / math.sin(om)
        v = [va[k] * s1 + vb[k] * s2 for k in range(3)]
        pts.append((math.asin(max(-1.0, min(1.0, v[2]))), math.atan2(v[1], v[0]),
                    1 + 0.22 * math.sin(math.pi * u) * min(1.0, om)))
    return pts


def _paint_items(cr, items):
    for e, x, y, w, h in items:
        surf = e[0]
        cr.save()
        cr.translate(x, y)
        cr.scale(w / surf.get_width(), h / surf.get_height())
        cr.set_source_surface(surf, 0, 0)
        cr.paint()
        cr.restore()


def paint_ops(cr, ops) -> None:
    """Composite draw ops with cairo (tests, previews). cr is in design units."""
    for op in ops:
        kind = op[0]
        if kind == "tex":
            _, surf, x, y, w, h, a = op
            cr.save()
            cr.translate(x, y)
            cr.scale(w / surf.get_width(), h / surf.get_height())
            cr.set_source_surface(surf, 0, 0)
            cr.paint_with_alpha(a)
            cr.restore()
        elif kind == "clip":
            cr.save()
            cr.rectangle(*op[1:5])
            cr.clip()
        elif kind == "unclip":
            cr.restore()
        elif kind == "color":
            cr.set_source_rgba(*op[1])
            cr.rectangle(*op[2:6])
            cr.fill()
        elif kind == "vgrad":
            _, x, y, w, h, stops = op
            g = cairo.LinearGradient(0, y, 0, y + h)
            for off, c in stops:
                g.add_color_stop_rgba(off, *c)
            cr.set_source(g)
            cr.rectangle(x, y, w, h)
            cr.fill()
