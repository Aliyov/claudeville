"""OpsCanvas: the Operations Center View (cinematic situation room).

The engine (opsroom.py) returns cheap draw ops in design units; this widget
turns them into GSK nodes: cached cairo surfaces become textures once and the
GPU composites them every frame. Textures are made at the exact pixel scale
of the current zoom (rebuilt shortly after the zoom or size settles), so the
art stays sharp at any size and on HiDPI screens.

Animation: 12 fps while the window is active, 4 fps in the background, 2 fps
when no department is lit (the wall clock still ticks), stopped when hidden or
minimised; one still frame when the desktop asks for reduced animations.
"""
from __future__ import annotations

import time

from gi.repository import Gdk, GLib, Graphene, Gsk, Gtk

from .opsart import DH, DW
from .opsroom import OpsRoom

ZOOM_MIN, ZOOM_MAX = 1.0, 4.0
BG = (0.012, 0.018, 0.035)
RESCALE_DELAY_MS = 180


def _rgba(r, g, b, a=1.0) -> Gdk.RGBA:
    c = Gdk.RGBA()
    c.red, c.green, c.blue, c.alpha = r, g, b, a
    return c


def _rect(x, y, w, h) -> Graphene.Rect:
    return Graphene.Rect().init(x, y, w, h)


def _texture(surf) -> Gdk.Texture:
    surf.flush()
    data = GLib.Bytes.new(bytes(surf.get_data()))
    # cairo ARGB32 is native-endian premultiplied: BGRA bytes on little-endian
    return Gdk.MemoryTexture.new(surf.get_width(), surf.get_height(),
                                 Gdk.MemoryFormat.B8G8R8A8_PREMULTIPLIED, data, surf.get_stride())


class OpsCanvas(Gtk.Widget):
    __gtype_name__ = "CmOpsCanvas"

    def __init__(self, on_person=None, on_zoom=None) -> None:
        super().__init__(hexpand=True, vexpand=True)
        self.add_css_class("cm-ops-canvas")
        self.set_overflow(Gtk.Overflow.HIDDEN)
        self.room = OpsRoom()
        self.focus_slot = None          # API parity with OfficeCanvas (no department focus here)
        self._on_person = on_person
        self._on_zoom = on_zoom
        self._popovers: list = []
        self._tex: dict = {}            # id(surface) -> [surface, texture, last frame]
        self._frame_no = 0
        self._t0 = time.monotonic()
        self._timer = 0
        self._fps = 0
        self._root_handler = None
        self._rescale_id = 0
        self._pending_S = 0.0
        self._lit = False
        self.zoom = 1.0
        self._pan = [0.0, 0.0]
        self._pointer = None
        self._drag0 = None
        self._pinch0 = None
        self._xf = (0.0, 0.0, 1.0)      # widget = design * s + (ox, oy)
        self.last_frame_ms = 0.0
        click = Gtk.GestureClick()
        click.connect("released", self._on_click)
        self.add_controller(click)
        motion = Gtk.EventControllerMotion()
        motion.connect("motion", self._on_motion)
        motion.connect("leave", lambda *_: setattr(self, "_pointer", None))
        self.add_controller(motion)
        scroll = Gtk.EventControllerScroll.new(Gtk.EventControllerScrollFlags.VERTICAL)
        scroll.connect("scroll", self._on_scroll)
        self.add_controller(scroll)
        drag = Gtk.GestureDrag()
        drag.connect("drag-begin", self._on_drag_begin)
        drag.connect("drag-update", self._on_drag_update)
        drag.connect("drag-end", lambda *_: (setattr(self, "_drag0", None), self.set_cursor(None)))
        self.add_controller(drag)
        pinch = Gtk.GestureZoom()
        pinch.connect("begin", self._on_pinch_begin)
        pinch.connect("scale-changed", self._on_pinch)
        self.add_controller(pinch)
        self.connect("map", self._on_map)
        self.connect("unmap", lambda *_: self._update_anim())
        settings = Gtk.Settings.get_default()
        if settings is not None:
            settings.connect("notify::gtk-enable-animations", lambda *_: self._update_anim())

    # ------------------------------------------------------------ popovers
    def add_popover(self, pop: Gtk.Popover) -> None:
        self._popovers.append(pop)
        pop.set_parent(self)

    def do_size_allocate(self, width: int, height: int, baseline: int) -> None:
        for pop in self._popovers:
            pop.present()

    def do_dispose(self) -> None:
        for pop in self._popovers:
            pop.unparent()
        self._popovers = []
        for src in (self._timer, self._rescale_id):
            if src:
                GLib.source_remove(src)
        self._timer = self._rescale_id = 0

    # ------------------------------------------------------------ data
    def set_views(self, views, snap=None) -> None:
        self.room.set_data(views, snap or {})
        self._lit = any(v.lit for v in views)
        self._update_anim()
        self.queue_draw()

    def push_events(self, events, now=None) -> None:
        self.room.push_events(events, time.time() if now is None else now)
        self.queue_draw()

    def set_focus_slot(self, slot) -> None:
        """No department focus in this view."""

    # ------------------------------------------------------------ animation
    @staticmethod
    def animations_enabled() -> bool:
        s = Gtk.Settings.get_default()
        return bool(s.get_property("gtk-enable-animations")) if s is not None else True

    def _on_map(self, *_a) -> None:
        root = self.get_root()
        if root is not None and self._root_handler is None and hasattr(root, "is_suspended"):
            self._root_handler = (root, [root.connect("notify::suspended", lambda *_: self._update_anim()),
                                         root.connect("notify::is-active", lambda *_: self._update_anim())])
        self._update_anim()

    def _wanted_fps(self) -> int:
        self.room.calm = not self.animations_enabled()
        if not self.get_mapped() or self.room.calm:
            return 0
        root = self.get_root()
        if root is not None and hasattr(root, "is_suspended") and root.is_suspended():
            return 0
        if not self._lit:
            return 2
        if root is not None and hasattr(root, "is_active") and not root.is_active():
            return 4
        return 12

    def _update_anim(self) -> None:
        fps = self._wanted_fps()
        if fps == self._fps:
            return
        if self._timer:
            GLib.source_remove(self._timer)
            self._timer = 0
        self._fps = fps
        if fps:
            self._timer = GLib.timeout_add(int(1000 / fps), self._tick)
        self.queue_draw()

    def _tick(self) -> bool:
        self.queue_draw()
        return True

    # ------------------------------------------------------------ geometry
    def _transform(self):
        w, h = self.get_width(), self.get_height()
        s0 = min(w / DW, h / DH) if w > 0 and h > 0 else 1.0
        ox0, oy0 = (w - DW * s0) / 2, (h - DH * s0) / 2
        z = self.zoom
        ox = (ox0 - w / 2) * z + w / 2 + self._pan[0]
        oy = (oy0 - h / 2) * z + h / 2 + self._pan[1]
        return ox, oy, s0 * z

    def _to_widget(self, x, y, w, h):
        ox, oy, s = self._xf
        return ox + x * s, oy + y * s, w * s, h * s

    def person_at(self, x, y):
        """Topmost person (or name tag) under (x, y): (person, view, widget rect)."""
        for hx, hy, hw, hh, person, view in reversed(self.room.last_hits):
            rx, ry, rw, rh = self._to_widget(hx, hy, hw, hh)
            if rx + rw * 0.15 <= x <= rx + rw * 0.85 and ry <= y <= ry + rh:
                return person, view, (rx, ry, rw, rh)
        return None

    def _on_click(self, gesture, n_press, x, y) -> None:
        hit = self.person_at(x, y)
        if hit is not None and self._on_person:
            self._on_person(*hit)

    def _on_motion(self, _ctl, x, y) -> None:
        self._pointer = (x, y)
        if self._drag0 is not None:
            return
        self.set_cursor(Gdk.Cursor.new_from_name("pointer", None) if self.person_at(x, y) else None)

    # ------------------------------------------------------------ zoom/pan
    def reset_view(self) -> None:
        self.zoom, self._pan = 1.0, [0.0, 0.0]
        self.queue_draw()
        if self._on_zoom:
            self._on_zoom(self.zoom)

    def zoom_at(self, factor: float, px=None, py=None) -> None:
        w, h = self.get_width(), self.get_height()
        if px is None:
            px, py = w / 2, h / 2
        z0 = self.zoom
        z1 = max(ZOOM_MIN, min(ZOOM_MAX, z0 * factor))
        if abs(z1 - z0) < 1e-6:
            return
        for k, (p, c) in enumerate(((px, w / 2), (py, h / 2))):
            u = (p - c - self._pan[k]) / z0
            self._pan[k] = p - c - u * z1
        self.zoom = z1
        self._clamp_pan()
        self.queue_draw()
        if self._on_zoom:
            self._on_zoom(self.zoom)

    def _clamp_pan(self) -> None:
        w, h = self.get_width(), self.get_height()
        for k, size in enumerate((w, h)):
            lim = size / 2 * (self.zoom - 1)
            self._pan[k] = max(-lim, min(lim, self._pan[k]))

    def _on_scroll(self, ctl, dx, dy) -> bool:
        if dy == 0:
            return False
        p = self._pointer or (None, None)
        self.zoom_at(1.15 ** (-dy), *p)
        return True

    def _on_drag_begin(self, gesture, x, y) -> None:
        self._drag0 = (self._pan[0], self._pan[1]) if self.zoom > 1.0 else None
        if self._drag0 is not None:
            self.set_cursor(Gdk.Cursor.new_from_name("grabbing", None))

    def _on_drag_update(self, gesture, dx, dy) -> None:
        if self._drag0 is None:
            return
        self._pan = [self._drag0[0] + dx, self._drag0[1] + dy]
        self._clamp_pan()
        self.queue_draw()

    def _on_pinch_begin(self, gesture, _seq) -> None:
        ok, cx, cy = gesture.get_bounding_box_center()
        self._pinch0 = (self.zoom, cx if ok else None, cy if ok else None)

    def _on_pinch(self, gesture, scale) -> None:
        if self._pinch0 is None:
            return
        z0, cx, cy = self._pinch0
        self.zoom_at((z0 * scale) / self.zoom, cx, cy)

    # ------------------------------------------------------------ scale
    def _want_scale(self, S: float) -> None:
        """Re-render the cached art at pixel scale S, right away the first
        time, otherwise once resizing / zooming has paused."""
        room = self.room
        if abs(room.S - S) < 1e-3:
            if self._rescale_id:
                GLib.source_remove(self._rescale_id)
                self._rescale_id = 0
            return
        if not self._tex:
            room.set_scale(S)
            return
        if self._rescale_id and abs(self._pending_S - S) < 1e-3:
            return                      # already scheduled for this scale
        if self._rescale_id:
            GLib.source_remove(self._rescale_id)
        self._pending_S = S

        def apply():
            self._rescale_id = 0
            room.set_scale(self._pending_S)
            self.queue_draw()
            return False
        self._rescale_id = GLib.timeout_add(RESCALE_DELAY_MS, apply)

    # ------------------------------------------------------------ drawing
    def _texture_for(self, surf) -> Gdk.Texture:
        e = self._tex.get(id(surf))
        if e is None or e[0] is not surf:
            e = self._tex[id(surf)] = [surf, _texture(surf), 0]
        e[2] = self._frame_no
        return e[1]

    def do_snapshot(self, snap: Gtk.Snapshot) -> None:
        t0 = time.perf_counter()
        w, h = self.get_width(), self.get_height()
        if w <= 0 or h <= 0:
            return
        self._frame_no += 1
        ox, oy, s = self._xf = self._transform()
        self._want_scale(s * self.get_scale_factor())
        view = (-ox / s, -oy / s, (w - ox) / s, (h - oy) / s)
        ops, _hits = self.room.frame(time.monotonic() - self._t0, time.time(), view, tag_scale=s)

        snap.append_color(_rgba(*BG), _rect(0, 0, w, h))
        snap.push_clip(_rect(0, 0, w, h))
        snap.save()
        snap.translate(Graphene.Point().init(ox, oy))
        snap.scale(s, s)
        depth = 0
        for op in ops:
            kind = op[0]
            if kind == "tex":
                _, surf, x, y, tw, th, a = op
                if a <= 0.01:
                    continue
                tex = self._texture_for(surf)
                if a < 0.999:
                    snap.push_opacity(a)
                    snap.append_texture(tex, _rect(x, y, tw, th))
                    snap.pop()
                else:
                    snap.append_texture(tex, _rect(x, y, tw, th))
            elif kind == "clip":
                snap.push_clip(_rect(*op[1:5]))
                depth += 1
            elif kind == "unclip":
                if depth:
                    snap.pop()
                    depth -= 1
            elif kind == "color":
                snap.append_color(_rgba(*op[1]), _rect(*op[2:6]))
            elif kind == "vgrad":
                _, x, y, gw, gh, stops = op
                gstops = []
                for off, c in stops:
                    st = Gsk.ColorStop()
                    st.offset, st.color = off, _rgba(*c)
                    gstops.append(st)
                snap.append_linear_gradient(_rect(x, y, gw, gh), Graphene.Point().init(x, y),
                                            Graphene.Point().init(x, y + gh), gstops)
        while depth:
            snap.pop()
            depth -= 1
        snap.restore()
        snap.pop()
        # forget textures that were not used for a while (sprites of old frames)
        if self._frame_no % 24 == 0:
            old = self._frame_no - 48
            for k in [k for k, e in self._tex.items() if e[2] < old]:
                del self._tex[k]
        self.last_frame_ms = (time.perf_counter() - t0) * 1000
