"""Operations Center art: vector drawing primitives (original art).

Everything is drawn with cairo in a 1920x1080 design space ("design px") or,
for people and furniture, in local metres (y up) placed by the camera `CAM`.
opsroom.py decides what to draw where; this module only knows how.
"""
from __future__ import annotations

import functools
import hashlib
import math

import cairo
import gi

gi.require_foreign("cairo")
gi.require_version("Pango", "1.0")
gi.require_version("PangoCairo", "1.0")
from gi.repository import Pango, PangoCairo

DW, DH = 1920.0, 1080.0
ZW = 18.0                      # depth of the screen wall
WALL_X = 11.0                  # side walls at x = +-WALL_X
WALL_TOP = 8.6
SCR = (-10.0, 2.05, 10.0, 7.7)  # big screen on the wall: x0, y0, x1, y1 (metres)
SEAT = 1.1                     # seat pitch along a bank
ROW_NEAR, ROW_FAR = 9.5, 15.2
TIER_STEP = 0.14               # each nearer row sits this much higher

CYAN = (0.33, 0.86, 1.0)
ICE = (0.72, 0.93, 1.0)
ORANGE = (1.0, 0.56, 0.2)
WHITE = (0.93, 0.97, 1.0)
DIM = (0.45, 0.6, 0.72)
LIGHT = {"red": (1.0, 0.3, 0.25), "yellow": (1.0, 0.76, 0.22), "green": (0.32, 0.92, 0.5),
         "grey": (0.58, 0.64, 0.72), "off": (0.22, 0.25, 0.3)}
FAMILY = {"fable": (0.72, 0.5, 1.0), "opus": (1.0, 0.72, 0.28), "sonnet": (0.3, 0.88, 0.78),
          "haiku": (0.5, 0.74, 1.0)}
SKINS = [(0.98, 0.86, 0.75), (0.93, 0.76, 0.6), (0.84, 0.64, 0.47), (0.69, 0.48, 0.34),
         (0.49, 0.33, 0.24), (0.38, 0.25, 0.18)]
HAIRS = [(0.17, 0.12, 0.1), (0.36, 0.23, 0.13), (0.73, 0.53, 0.3), (0.08, 0.08, 0.1),
         (0.63, 0.29, 0.16), (0.84, 0.8, 0.73)]
UNIFORM = (0.11, 0.16, 0.26)
FILLER_UNIFORM = (0.2, 0.22, 0.26)
CONTRACTOR = (0.27, 0.28, 0.21)
SUIT = (0.08, 0.085, 0.1)

ADD = cairo.OPERATOR_ADD
OVER = cairo.OPERATOR_OVER


@functools.lru_cache(maxsize=16384)
def h01(s: str, salt: str = "") -> float:
    return int(hashlib.md5((salt + s).encode()).hexdigest()[:8], 16) / 0xFFFFFFFF


def family(m: str | None) -> str | None:
    m = (m or "").lower()
    for f in FAMILY:
        if f in m:
            return f
    return None


def mix(a, b, t):
    return tuple(a[i] + (b[i] - a[i]) * t for i in range(3))


# ----------------------------------------------------------------- camera
class Cam:
    f, cx, cy, h = 1115.0, 960.0, -30.0, 9.0

    def p(self, x, y, z):
        return self.cx + self.f * x / z, self.cy + self.f * (self.h - y) / z

    def k(self, z):
        return self.f / z


CAM = Cam()


def quad(cr, pts):
    cr.move_to(*pts[0])
    for q in pts[1:]:
        cr.line_to(*q)
    cr.close_path()


def rrect(cr, x, y, w, h, r):
    r = min(r, w / 2, h / 2)
    cr.new_sub_path()
    cr.arc(x + w - r, y + r, r, -math.pi / 2, 0)
    cr.arc(x + w - r, y + h - r, r, 0, math.pi / 2)
    cr.arc(x + r, y + h - r, r, math.pi / 2, math.pi)
    cr.arc(x + r, y + r, r, math.pi, 1.5 * math.pi)
    cr.close_path()


_FO = []


def _font_options():
    """Unhinted metrics: text keeps the same width at every zoom level."""
    if not _FO:
        fo = cairo.FontOptions()
        fo.set_hint_metrics(cairo.HINT_METRICS_OFF)
        fo.set_hint_style(cairo.HINT_STYLE_NONE)
        fo.set_antialias(cairo.ANTIALIAS_GRAY)
        _FO.append(fo)
    return _FO[0]


def text(cr, s, x, y, px, rgb, a=1.0, weight="Bold", fam="Adwaita Sans", anchor="l",
         max_w=None, spacing=0.0):
    """Draw text vertically centred on y. Returns the width."""
    lay = PangoCairo.create_layout(cr)
    PangoCairo.context_set_font_options(lay.get_context(), _font_options())
    lay.context_changed()
    fd = Pango.FontDescription.from_string(f"{fam} {weight}")
    fd.set_absolute_size(px * Pango.SCALE)
    lay.set_font_description(fd)
    if spacing:
        al = Pango.AttrList()
        al.insert(Pango.attr_letter_spacing_new(int(spacing * Pango.SCALE)))
        lay.set_attributes(al)
    lay.set_text(s, -1)
    if max_w:
        lay.set_width(int(max_w * Pango.SCALE))
        lay.set_ellipsize(Pango.EllipsizeMode.END)
    _ink, log = lay.get_extents()
    w, h = log.width / Pango.SCALE, log.height / Pango.SCALE
    ox = {"l": 0, "c": -w / 2, "r": -w}[anchor]
    cr.move_to(x + ox, y - h / 2)
    cr.set_source_rgba(*rgb, a)
    PangoCairo.show_layout(cr, lay)
    return w


def glow_dot(cr, x, y, r, rgb, a=1.0):
    g = cairo.RadialGradient(x, y, 0, x, y, r * 4)
    g.add_color_stop_rgba(0, *rgb, 0.55 * a)
    g.add_color_stop_rgba(0.25, *rgb, 0.18 * a)
    g.add_color_stop_rgba(1, *rgb, 0)
    cr.set_operator(ADD)
    cr.set_source(g)
    cr.arc(x, y, r * 4, 0, 2 * math.pi)
    cr.fill()
    cr.set_operator(OVER)
    cr.set_source_rgba(*mix(rgb, WHITE, 0.45), a)
    cr.arc(x, y, r, 0, 2 * math.pi)
    cr.fill()


def warp(cr, surf, tl, tr, br, bl, slices=24):
    """Map a flat surface onto a perspective quad (vertical-slice approximation)."""
    sw, sh = surf.get_width(), surf.get_height()
    for i in range(slices):
        u0, u1 = i / slices, (i + 1) / slices
        x0 = tl[0] + (tr[0] - tl[0]) * u0
        x1 = tl[0] + (tr[0] - tl[0]) * u1
        t0 = tl[1] + (tr[1] - tl[1]) * (u0 + u1) / 2
        b0 = bl[1] + (br[1] - bl[1]) * (u0 + u1) / 2
        cr.save()
        cr.rectangle(x0, t0, x1 - x0 + 0.6, b0 - t0)
        cr.clip()
        cr.translate(x0, t0)
        cr.scale((x1 - x0) / ((u1 - u0) * sw), (b0 - t0) / sh)
        cr.set_source_surface(surf, -u0 * sw, 0)
        cr.paint()
        cr.restore()


# ----------------------------------------------------------------- people
class Look:
    __slots__ = ("board", "hair", "kind", "skin", "style", "uniform")

    def __init__(self, person):
        key = person.name or person.key
        self.skin = SKINS[int(h01(key, "s") * len(SKINS))]
        self.hair = HAIRS[int(h01(key, "h") * len(HAIRS))]
        self.style = int(h01(key, "y") * 4)          # 0 short 1 long 2 bun 3 buzz
        fam = family(person.model)
        self.board = FAMILY.get(fam, (0.75, 0.78, 0.82))
        if person.role == "lead":
            self.kind, self.uniform = "suit", SUIT
            self.skin, self.hair, self.style = SKINS[0], HAIRS[3], 0
        elif person.role == "filler":
            self.kind, self.uniform, self.board = "filler", FILLER_UNIFORM, (0.45, 0.48, 0.52)
        elif person.role == "contractor":
            self.kind, self.uniform, self.board = "contractor", CONTRACTOR, ORANGE
        else:
            self.kind, self.uniform = "uniform", UNIFORM


def _head_back(cr, lk, cx, cy, turn=0.0):
    # ears
    cr.set_source_rgb(*mix(lk.skin, (0, 0, 0), 0.12))
    for s in (-1, 1):
        cr.save()
        cr.translate(cx + s * 0.096 + turn * 0.01, cy - 0.01)
        cr.scale(0.018, 0.03)
        cr.arc(0, 0, 1, 0, 2 * math.pi)
        cr.restore()
        cr.fill()
    # skull (hair)
    cr.save()
    cr.translate(cx + turn * 0.012, cy)
    cr.scale(0.098, 0.12)
    cr.arc(0, 0, 1, 0, 2 * math.pi)
    cr.restore()
    hair = lk.hair if lk.style != 3 else mix(lk.hair, lk.skin, 0.45)
    g = cairo.LinearGradient(0, cy + 0.12, 0, cy - 0.12)
    g.add_color_stop_rgb(0, *mix(hair, WHITE, 0.12))
    g.add_color_stop_rgb(1, *mix(hair, (0, 0, 0), 0.25))
    cr.set_source(g)
    cr.fill()
    # nape skin for short styles
    if lk.style in (0, 3):
        cr.set_source_rgb(*mix(lk.skin, (0, 0, 0), 0.15))
        cr.save()
        cr.translate(cx + turn * 0.01, cy - 0.1)
        cr.scale(0.055, 0.03)
        cr.arc(0, 0, 1, math.pi, 2 * math.pi)
        cr.restore()
        cr.fill()
    elif lk.style == 1:      # long hair over the collar
        cr.set_source_rgb(*mix(hair, (0, 0, 0), 0.2))
        rrect(cr, cx - 0.085, cy - 0.21, 0.17, 0.2, 0.05)
        cr.fill()
    elif lk.style == 2:      # bun
        cr.set_source_rgb(*mix(hair, (0, 0, 0), 0.1))
        cr.arc(cx, cy + 0.02, 0.048, 0, 2 * math.pi)
        cr.fill()
    # rim light from the video wall
    cr.set_operator(ADD)
    cr.set_source_rgba(*CYAN, 0.32)
    cr.set_line_width(0.012)
    cr.save()
    cr.translate(cx + turn * 0.012, cy)
    cr.scale(0.098, 0.12)
    cr.arc(0, 0, 1, math.radians(25), math.radians(155))
    cr.restore()
    cr.stroke()
    cr.set_operator(OVER)


def _headset(cr, cx, cy, led):
    cr.set_source_rgb(0.05, 0.05, 0.06)
    cr.set_line_width(0.016)
    cr.arc(cx, cy, 0.108, math.radians(10), math.radians(170))
    cr.stroke()
    for s in (-1, 1):
        rrect(cr, cx + s * 0.105 - 0.02, cy - 0.05, 0.04, 0.07, 0.015)
        cr.fill()
    glow_dot(cr, cx + 0.106, cy - 0.015, 0.006, led, 0.9)


def draw_seated(cr, lk, light, pose, bob=0.0, turn=0.0):
    """Seated person seen from behind; local metres, y up, origin = floor under the seat.
    bob: typing motion (metres), turn: head turn -1..1."""
    lean = 0.035 if pose in ("idle", "watch") else 0.0
    # chair base
    cr.set_source_rgb(0.04, 0.045, 0.055)
    quad(cr, [(-0.26, 0.02), (0.26, 0.02), (0.2, 0.07), (-0.2, 0.07)])
    cr.fill()
    cr.rectangle(-0.025, 0.06, 0.05, 0.38)
    cr.fill()
    for s in (-0.25, 0, 0.25):
        cr.arc(s, 0.025, 0.022, 0, 2 * math.pi)
        cr.fill()
    rrect(cr, -0.27, 0.42, 0.54, 0.08, 0.03)
    cr.set_source_rgb(0.07, 0.075, 0.09)
    cr.fill()
    # torso
    u = lk.uniform
    y0 = lean
    cr.move_to(-0.18, 0.5)
    cr.line_to(-0.215, 0.98 + y0)
    cr.curve_to(-0.235, 1.14 + y0, -0.2, 1.235 + y0, -0.11, 1.255 + y0)
    cr.line_to(0.11, 1.255 + y0)
    cr.curve_to(0.2, 1.235 + y0, 0.235, 1.14 + y0, 0.215, 0.98 + y0)
    cr.line_to(0.18, 0.5)
    cr.close_path()
    g = cairo.LinearGradient(0, 1.26, 0, 0.5)
    g.add_color_stop_rgb(0, *mix(u, WHITE, 0.14))
    g.add_color_stop_rgb(1, *mix(u, (0, 0, 0), 0.35))
    cr.set_source(g)
    cr.fill()
    # arms
    cr.set_line_cap(cairo.LINE_CAP_ROUND)
    cr.set_line_width(0.092)
    cr.set_source_rgb(*mix(u, (0, 0, 0), 0.12))
    for s in (-1, 1):
        b = bob * (1 if s > 0 else -1)
        cr.move_to(s * 0.2, 1.14 + y0)
        cr.line_to(s * 0.265, 0.88 + b)
        cr.line_to(s * 0.2, 0.8 + b)
        cr.stroke()
    # contractor hi-vis band / shoulder boards
    if lk.kind == "contractor":
        cr.set_source_rgb(*ORANGE)
        cr.set_line_width(0.03)
        for s in (-1, 1):
            cr.move_to(s * 0.215, 1.02 + y0)
            cr.line_to(s * 0.255, 0.95 + y0)
            cr.stroke()
    elif lk.kind in ("uniform", "filler"):
        cr.set_source_rgb(*lk.board)
        for s in (-1, 1):
            rrect(cr, s * 0.165 - 0.045, 1.215 + y0, 0.09, 0.03, 0.01)
            cr.fill()
    else:  # suit: white shirt collar
        cr.set_source_rgb(0.92, 0.93, 0.95)
        quad(cr, [(-0.06, 1.25 + y0), (0.06, 1.25 + y0), (0.045, 1.22 + y0), (-0.045, 1.22 + y0)])
        cr.fill()
    # rim light on the shoulders
    cr.set_operator(ADD)
    cr.set_source_rgba(*CYAN, 0.28)
    cr.set_line_width(0.012)
    cr.move_to(-0.225, 1.12 + y0)
    cr.curve_to(-0.2, 1.235 + y0, -0.11, 1.255 + y0, 0, 1.255 + y0)
    cr.curve_to(0.11, 1.255 + y0, 0.2, 1.235 + y0, 0.225, 1.12 + y0)
    cr.stroke()
    cr.set_operator(OVER)
    # chair back (in front of the back)
    rrect(cr, -0.205, 0.52, 0.41, 0.5, 0.06)
    cg = cairo.LinearGradient(0, 1.02, 0, 0.52)
    cg.add_color_stop_rgb(0, 0.1, 0.11, 0.13)
    cg.add_color_stop_rgb(1, 0.03, 0.035, 0.045)
    cr.set_source(cg)
    cr.fill()
    cr.set_source_rgba(1, 1, 1, 0.05)
    cr.set_line_width(0.006)
    for i in range(1, 6):
        cr.move_to(-0.17 + i * 0.057, 0.58)
        cr.line_to(-0.17 + i * 0.057, 0.97)
    cr.stroke()
    cr.set_source_rgba(*CYAN, 0.18)
    cr.set_line_width(0.01)
    cr.move_to(-0.15, 1.018)
    cr.line_to(0.15, 1.018)
    cr.stroke()
    # neck + head
    cr.set_source_rgb(*mix(lk.skin, (0, 0, 0), 0.22))
    cr.rectangle(-0.045, 1.22 + y0, 0.09, 0.1)
    cr.fill()
    hy = 1.42 + y0 + bob * 0.5
    _head_back(cr, lk, 0.0, hy, turn)
    _headset(cr, turn * 0.012, hy, LIGHT.get(light, CYAN))


def draw_standing_front(cr, lk, light, wave_a=None, blink=False):
    """Standing, facing the camera (lead waiting for the user). wave_a: arm angle or None."""
    wave = wave_a is not None
    u = lk.uniform
    cr.set_source_rgb(0.03, 0.03, 0.035)
    for s in (-1, 1):
        rrect(cr, s * 0.075 - 0.055, 0.0, 0.11, 0.05, 0.02)
        cr.fill()
    cr.set_source_rgb(*mix(u, (0, 0, 0), 0.2))
    for s in (-1, 1):
        quad(cr, [(s * 0.02, 0.9), (s * 0.13, 0.9), (s * 0.12, 0.04), (s * 0.03, 0.04)])
        cr.fill()
    # jacket
    cr.move_to(-0.17, 0.86)
    cr.line_to(-0.215, 1.38)
    cr.curve_to(-0.22, 1.47, -0.17, 1.5, -0.1, 1.51)
    cr.line_to(0.1, 1.51)
    cr.curve_to(0.17, 1.5, 0.22, 1.47, 0.215, 1.38)
    cr.line_to(0.17, 0.86)
    cr.close_path()
    g = cairo.LinearGradient(0, 1.5, 0, 0.86)
    g.add_color_stop_rgb(0, *mix(u, WHITE, 0.16))
    g.add_color_stop_rgb(1, *mix(u, (0, 0, 0), 0.2))
    cr.set_source(g)
    cr.fill()
    # shirt + tie
    cr.set_source_rgb(0.93, 0.94, 0.96)
    quad(cr, [(-0.06, 1.51), (0.06, 1.51), (0.0, 1.3)])
    cr.fill()
    cr.set_source_rgb(0.55, 0.12, 0.14)
    quad(cr, [(-0.014, 1.49), (0.014, 1.49), (0.022, 1.33), (0.0, 1.29), (-0.022, 1.33)])
    cr.fill()
    # lapels
    cr.set_source_rgba(0, 0, 0, 0.35)
    cr.set_line_width(0.008)
    cr.move_to(-0.065, 1.5)
    cr.line_to(0.0, 1.28)
    cr.line_to(0.065, 1.5)
    cr.stroke()
    # arms: left down, right waving
    cr.set_line_cap(cairo.LINE_CAP_ROUND)
    cr.set_line_width(0.085)
    cr.set_source_rgb(*mix(u, (0, 0, 0), 0.05))
    cr.move_to(-0.21, 1.42)
    cr.line_to(-0.25, 1.12)
    cr.line_to(-0.24, 0.9)
    cr.stroke()
    if wave:
        a = wave_a
        ex, ey = 0.33, 1.32
        hx, hy = ex + 0.06 + 0.12 * math.sin(a), ey + 0.26 * math.cos(a)
    else:
        ex, ey, hx, hy = 0.25, 1.12, 0.24, 0.9
    cr.move_to(0.21, 1.42)
    cr.line_to(ex, ey)
    cr.line_to(hx, hy)
    cr.stroke()
    cr.set_source_rgb(*lk.skin)
    for x, y in ((-0.24, 0.88), (hx, hy + (0.03 if wave else -0.02))):
        cr.arc(x, y, 0.04, 0, 2 * math.pi)
        cr.fill()
    # neck, head, face
    cr.set_source_rgb(*mix(lk.skin, (0, 0, 0), 0.15))
    cr.rectangle(-0.04, 1.48, 0.08, 0.08)
    cr.fill()
    cx, cy = 0.0, 1.66
    cr.save()
    cr.translate(cx, cy)
    cr.scale(0.092, 0.115)
    cr.arc(0, 0, 1, 0, 2 * math.pi)
    cr.restore()
    cr.set_source_rgb(*lk.skin)
    cr.fill()
    cr.set_source_rgb(*lk.hair)
    cr.save()
    cr.translate(cx, cy + 0.02)
    cr.scale(0.1, 0.11)
    cr.arc(0, 0, 1, math.radians(-10), math.radians(190))
    cr.restore()
    cr.close_path()
    cr.fill()
    cr.set_source_rgb(0.1, 0.08, 0.08)
    for s in (-1, 1):
        if blink:
            cr.rectangle(cx + s * 0.035 - 0.014, cy - 0.003, 0.028, 0.006)
        else:
            cr.arc(cx + s * 0.035, cy, 0.011, 0, 2 * math.pi)
        cr.fill()
    cr.set_source_rgba(0.45, 0.2, 0.18, 0.9)
    cr.set_line_width(0.009)
    cr.arc(cx, cy - 0.035, 0.026, math.radians(200), math.radians(340))
    cr.stroke()
    # face lit by the video wall behind the camera? keep a soft key light
    cr.set_operator(ADD)
    cr.set_source_rgba(*LIGHT["yellow"], 0.06)
    cr.save()
    cr.translate(cx, cy)
    cr.scale(0.092, 0.115)
    cr.arc(0, 0, 1, 0, 2 * math.pi)
    cr.restore()
    cr.fill()
    cr.set_operator(OVER)
    _headset(cr, cx, cy + 0.01, LIGHT.get(light, CYAN))


def draw_walker(cr, lk, s, d, moving=True):
    """Side view walking along x (d = +1 right, -1 left), carrying a tablet.
    s: walk-cycle phase in radians."""
    cr.save()
    cr.scale(d, 1)
    if not moving:
        s = 0.0
    u = lk.uniform
    cr.set_line_cap(cairo.LINE_CAP_ROUND)
    for k, shade in ((1, 0.35), (-1, 0.1)):   # far leg first
        a = 0.38 * math.sin(s) * k
        hx, hy = 0.0, 0.9
        kx, ky = hx + 0.45 * math.sin(a), hy - 0.45 * math.cos(a)
        bend = max(0.0, -math.sin(s) * k) * 0.25
        fx, fy = kx + 0.45 * math.sin(a - bend), ky - 0.45 * math.cos(a - bend)
        cr.set_source_rgb(*mix(u, (0, 0, 0), shade + 0.15))
        cr.set_line_width(0.1)
        cr.move_to(hx, hy)
        cr.line_to(kx, ky)
        cr.line_to(fx, fy)
        cr.stroke()
        cr.set_source_rgb(0.03, 0.03, 0.035)
        rrect(cr, fx - 0.04, fy - 0.03, 0.13, 0.05, 0.02)
        cr.fill()
    # far arm
    sw = 0.3 * math.sin(s)
    cr.set_source_rgb(*mix(u, (0, 0, 0), 0.35))
    cr.set_line_width(0.08)
    cr.move_to(0.0, 1.42)
    cr.line_to(0.38 * math.sin(sw), 1.42 - 0.38 * math.cos(sw))
    cr.stroke()
    # torso
    rrect(cr, -0.12, 0.86, 0.25, 0.62, 0.08)
    g = cairo.LinearGradient(-0.12, 0, 0.13, 0)
    g.add_color_stop_rgb(0, *mix(u, (0, 0, 0), 0.3))
    g.add_color_stop_rgb(1, *mix(u, WHITE, 0.12))
    cr.set_source(g)
    cr.fill()
    if lk.kind in ("uniform", "filler"):
        cr.set_source_rgb(*lk.board)
        rrect(cr, -0.06, 1.44, 0.12, 0.03, 0.01)
        cr.fill()
    # near arm holding a tablet
    cr.set_source_rgb(*mix(u, (0, 0, 0), 0.05))
    cr.move_to(0.0, 1.42)
    cr.line_to(0.08, 1.16)
    cr.line_to(0.26, 1.18)
    cr.stroke()
    cr.save()
    cr.translate(0.27, 1.17)
    cr.rotate(0.5)
    rrect(cr, -0.02, -0.11, 0.035, 0.22, 0.01)
    cr.set_source_rgb(0.05, 0.06, 0.08)
    cr.fill()
    cr.restore()
    glow_dot(cr, 0.3, 1.2, 0.012, CYAN, 0.5)
    # head
    cr.set_source_rgb(*mix(lk.skin, (0, 0, 0), 0.1))
    cr.rectangle(-0.035, 1.46, 0.07, 0.08)
    cr.fill()
    cr.set_source_rgb(*lk.skin)
    cr.arc(0.015, 1.62, 0.1, 0, 2 * math.pi)
    cr.fill()
    cr.move_to(0.11, 1.63)
    cr.line_to(0.135, 1.59)
    cr.line_to(0.108, 1.585)
    cr.fill()
    cr.set_source_rgb(*lk.hair)
    cr.arc(-0.005, 1.635, 0.104, math.radians(-12), math.radians(225))
    cr.close_path()
    cr.fill()
    if lk.style == 1:
        rrect(cr, -0.1, 1.45, 0.08, 0.2, 0.03)
        cr.fill()
    cr.set_source_rgb(*mix(lk.skin, (0, 0, 0), 0.2))
    cr.arc(-0.005, 1.6, 0.02, 0, 2 * math.pi)
    cr.fill()
    cr.set_source_rgb(0.1, 0.08, 0.08)
    cr.arc(0.08, 1.635, 0.01, 0, 2 * math.pi)
    cr.fill()
    cr.restore()


# ----------------------------------------------------------------- pieces
def fmt_n(n):
    if n >= 1e9:
        return f"{n / 1e9:.1f}B"
    if n >= 1e6:
        return f"{n / 1e6:.1f}M"
    if n >= 1e3:
        return f"{n / 1e3:.0f}K"
    return str(int(n))


def panel(cr, x, y, w, h, title):
    cr.set_source_rgba(*CYAN, 0.05)
    rrect(cr, x, y, w, h, 4)
    cr.fill()
    cr.set_source_rgba(*CYAN, 0.3)
    cr.set_line_width(1)
    rrect(cr, x + 0.5, y + 0.5, w - 1, h - 1, 4)
    cr.stroke()
    # corner brackets
    cr.set_source_rgba(*CYAN, 0.9)
    cr.set_line_width(2)
    for cx, cy, dx, dy in ((x, y, 1, 1), (x + w, y, -1, 1), (x, y + h, 1, -1), (x + w, y + h, -1, -1)):
        cr.move_to(cx + dx * 12, cy)
        cr.line_to(cx, cy)
        cr.line_to(cx, cy + dy * 12)
    cr.stroke()
    text(cr, title, x + 12, y + 15, 11.5, ICE, spacing=2.0)
    cr.set_source_rgba(*CYAN, 0.25)
    cr.rectangle(x + 10, y + 27, w - 20, 1)
    cr.fill()


def emblem(cr, x, y, r, t, a=1.0):
    """Claudeville ops emblem: a hexagon with an orbiting spark (original)."""
    cr.save()
    cr.translate(x, y)
    cr.set_line_width(max(1.2, r * 0.16))
    cr.set_source_rgba(*ORANGE, a)
    for i in range(7):
        ang = math.pi / 6 + i * math.pi / 3
        (cr.move_to if i == 0 else cr.line_to)(r * math.cos(ang), r * math.sin(ang))
    cr.stroke()
    cr.set_source_rgba(*ICE, a)
    cr.arc(0, 0, r * 0.32, 0, 2 * math.pi)
    cr.fill()
    ang = t * 2.2
    glow_dot(cr, r * 0.68 * math.cos(ang), r * 0.68 * math.sin(ang), r * 0.12, CYAN, a)
    cr.restore()


RACK_Z = (16.4, 15.5, 14.6, 13.7, 12.8, 11.9, 11.0, 10.1)
RACK_D, RACK_H, RACK_W = 0.75, 2.3, 0.85


def rack(cr, sx, za):
    P = CAM.p
    xo, xi = sx * WALL_X, sx * (WALL_X - RACK_D)
    zb = za + RACK_W
    # top
    quad(cr, [P(xo, RACK_H, zb), P(xi, RACK_H, zb), P(xi, RACK_H, za), P(xo, RACK_H, za)])
    cr.set_source_rgb(0.06, 0.08, 0.11)
    cr.fill()
    # inner face (towards the room)
    quad(cr, [P(xi, RACK_H, za), P(xi, RACK_H, zb), P(xi, 0, zb), P(xi, 0, za)])
    g = cairo.LinearGradient(0, P(xi, RACK_H, za)[1], 0, P(xi, 0, za)[1])
    g.add_color_stop_rgb(0, 0.08, 0.1, 0.14)
    g.add_color_stop_rgb(1, 0.035, 0.045, 0.065)
    cr.set_source(g)
    cr.fill()
    # front face (towards the camera)
    quad(cr, [P(xo, RACK_H, za), P(xi, RACK_H, za), P(xi, 0, za), P(xo, 0, za)])
    cr.set_source_rgb(0.03, 0.035, 0.05)
    cr.fill()
    # slots
    cr.set_source_rgba(0, 0, 0, 0.5)
    cr.set_line_width(max(0.6, CAM.k(za) * 0.012))
    for i in range(1, 8):
        y = i * RACK_H / 8
        cr.move_to(*P(xi, y, za + 0.05))
        cr.line_to(*P(xi, y, zb - 0.05))
    cr.stroke()
    # edge highlight
    cr.set_source_rgba(*CYAN, 0.45)
    cr.set_line_width(1.2)
    cr.move_to(*P(xi, RACK_H, za))
    cr.line_to(*P(xi, RACK_H, zb))
    cr.line_to(*P(xi, 0, zb))
    cr.stroke()


def empty_chair(cr):
    cr.set_source_rgb(0.04, 0.045, 0.055)
    quad(cr, [(-0.26, 0.02), (0.26, 0.02), (0.2, 0.07), (-0.2, 0.07)])
    cr.fill()
    cr.rectangle(-0.025, 0.06, 0.05, 0.38)
    cr.fill()
    rrect(cr, -0.27, 0.42, 0.54, 0.08, 0.03)
    cr.set_source_rgb(0.07, 0.075, 0.09)
    cr.fill()
    rrect(cr, -0.205, 0.52, 0.41, 0.5, 0.06)
    cr.set_source_rgb(0.06, 0.065, 0.08)
    cr.fill()
    cr.set_source_rgba(*CYAN, 0.14)
    cr.set_line_width(0.01)
    cr.move_to(-0.15, 1.018)
    cr.line_to(0.15, 1.018)
    cr.stroke()


def mon_tint(pose, light):
    if pose == "work":
        return (0.3, 0.7, 1.0)
    if pose in ("stand", "watch"):
        return LIGHT["yellow"]
    if pose == "filler":
        return (0.4, 0.5, 0.65)
    return (0.25, 0.55, 0.75)


CODE_COLS = [(0.5, 0.85, 1.0), (0.9, 0.95, 1.0), (0.75, 0.6, 1.0), (1.0, 0.7, 0.35), (0.45, 0.9, 0.6)]


MON_BG = {"work": (0.02, 0.06, 0.12), "filler": (0.04, 0.06, 0.09), "stand": (0.09, 0.06, 0.01),
          "watch": (0.08, 0.06, 0.01), "idle": (0.02, 0.05, 0.08), "empty": (0.012, 0.016, 0.022),
          "spare": (0.015, 0.03, 0.05)}
CODE_LH = 0.022           # code line height on a monitor (metres)
CODE_LINES = 24           # one period of the scrolling code strip


def monitor_static(cr, w, h, pose):
    """The parts of a monitor screen that do not move (drawn into the row layer)."""
    cr.set_source_rgb(*MON_BG.get(pose, MON_BG["idle"]))
    cr.rectangle(0, 0, w, h)
    cr.fill()
    if pose == "spare":
        cr.set_source_rgba(*CYAN, 0.18)
        cr.set_line_width(0.006)
        cr.arc(w / 2, h / 2, 0.035, 0, 2 * math.pi)
        cr.stroke()
    elif pose in ("stand", "watch"):
        cr.set_source_rgba(*LIGHT["yellow"], 0.9)
        cr.set_line_width(0.008)
        rrect(cr, w * 0.2, h * 0.25, w * 0.6, h * 0.5, 0.02)
        cr.stroke()
    elif pose == "idle":
        cr.set_source_rgba(*CYAN, 0.25)
        cr.set_line_width(0.006)
        cr.arc(w / 2, h / 2, 0.05, 0, 2 * math.pi)
        cr.stroke()
    if pose in ("empty", "spare"):
        g = cairo.LinearGradient(0, 0, w, h)
        g.add_color_stop_rgba(0.3, 1, 1, 1, 0)
        g.add_color_stop_rgba(0.5, 1, 1, 1, 0.05)
        g.add_color_stop_rgba(0.7, 1, 1, 1, 0)
        cr.set_source(g)
        cr.rectangle(0, 0, w, h)
        cr.fill()


def code_strip(cr, w, seed, dim=False, graph=False):
    """CODE_LINES + a screenful of abstract code lines; the strip scrolls and wraps
    seamlessly every CODE_LINES lines. Coordinates in metres, y down."""
    a = 0.35 if dim else 0.85
    n = CODE_LINES + int(0.3 / CODE_LH) + 2
    for i in range(n):
        line = i % CODE_LINES
        sd = (line * 7919 + seed * 131) % 997
        x = 0.02 + (sd % 4) * 0.03
        for j in range(1 + sd % 4):
            ww = 0.03 + ((sd >> j) % 5) * 0.018
            if x + ww > w - 0.02:
                break
            cr.set_source_rgba(*CODE_COLS[(sd + j) % len(CODE_COLS)], a)
            cr.rectangle(x, 0.012 + i * CODE_LH, ww, CODE_LH * 0.45)
            cr.fill()
            x += ww + 0.012


def mini_graph(cr, w, h, seed):
    """A small live-looking graph panel (bottom of a working monitor)."""
    cr.set_source_rgba(0.02, 0.06, 0.12, 0.94)
    cr.rectangle(0, 0, w, h)
    cr.fill()
    cr.set_source_rgba(*LIGHT["red"], 0.9)
    cr.set_line_width(0.006)
    for i in range(30):
        xx = i / 29 * w
        yy = h * 0.55 - h * 0.35 * math.sin(i * 0.7 + seed) * math.sin(i * 0.31 + seed * 0.5)
        (cr.move_to if i == 0 else cr.line_to)(xx, yy)
    cr.stroke()


def alert_mark(cr, w, h, on):
    """Blinking '!' of a monitor waiting for the user."""
    cr.set_source_rgba(*LIGHT["yellow"], 0.9 if on else 0.3)
    cr.rectangle(w * 0.48, h * 0.34, 0.02, h * 0.2)
    cr.rectangle(w * 0.48, h * 0.58, 0.02, 0.02)
    cr.fill()


def globe_points(n=900):
    pts = []
    ga = math.pi * (3 - math.sqrt(5))
    for i in range(n):
        y = 1 - (i + 0.5) / n * 2
        lat = math.asin(y)
        lon = (i * ga) % (2 * math.pi)
        v = (math.sin(3 * lat + 1.3) * math.cos(2 * lon) + 0.6 * math.sin(5 * lon + 2 * lat)
             + 0.45 * math.cos(7 * lat - 3 * lon))
        if v > 0.35:
            pts.append((lat, lon))
    return pts
