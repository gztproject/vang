# SPDX-License-Identifier: GPL-3.0-or-later
# Belt tuner panel for KlipperScreen.
#
# A thin client of the belt-tuner service (see the project README): it shows
# the live reading and sends button presses.  All signal processing and all
# printer control live in the service, so this file needs nothing beyond what
# KlipperScreen already ships with (GTK 3 and the Python standard library).
#
# Installed by linking it into KlipperScreen's "panels" folder and adding a
# menu entry with "panel: belt_tuner".
#
# License: GPL-3.0-or-later
import http.client
import json
import logging
import math
import os
import socket
import threading
import urllib.error
import urllib.request
from urllib.parse import urlsplit

import gi

gi.require_version("Gtk", "3.0")
from gi.repository import GLib, Gtk, Pango  # noqa: E402

from ks_includes.screen_panel import ScreenPanel  # noqa: E402

DEFAULT_PORT = 7136
COLORS = {"low": (0.20, 0.55, 0.93), "high": (0.92, 0.38, 0.39),
          "ok": (0.04, 0.67, 0.14), "none": (0.55, 0.60, 0.65)}
VERDICT = {"ok": "On target", "low": "Low, tighten", "high": "High, loosen"}
STEP = {"homing": "Homing", "settling": "Settling the belts",
        "parking": "Parking", "motors_off": "Motors off"}
MODES = ("coarse", "medium", "fine")


def service_url(screen):
    """Where the belt-tuner service is: env var, local config, or the
    host KlipperScreen is already talking to."""
    url = os.environ.get("BELT_TUNER_URL")
    if url:
        return url.rstrip("/")
    port = DEFAULT_PORT
    conf = os.path.expanduser("~/printer_data/config/belt_tuner.conf")
    try:
        import configparser
        cp = configparser.ConfigParser(delimiters=(":", "="), interpolation=None,
                                       inline_comment_prefixes=("#", ";"))
        cp.read(conf)
        port = cp.getint("server", "port", fallback=DEFAULT_PORT)
    except Exception:
        pass
    host = None
    for candidate in (getattr(screen, "moonraker_endpoint", None),
                      getattr(getattr(screen, "apiclient", None), "endpoint", None)):
        try:
            host = urlsplit(candidate).hostname if candidate else None
        except ValueError:
            host = None
        if host:
            break
    if not host or host == "localhost":
        host = "127.0.0.1"
    return "http://%s:%d" % (host, port)


class TunerClient:
    """Talks to the service from background threads.

    ``deliver(fn, *args)`` must schedule ``fn`` on the GTK main loop.
    """

    def __init__(self, url, on_event, deliver):
        self.url = url
        self.on_event = on_event
        self.deliver = deliver
        self._stop = None
        self._sock = None

    def start(self):
        if self._stop is not None:
            return
        # One stop flag per listener thread, so a quick stop/start can
        # never revive a thread that is still on its way out.
        self._stop = threading.Event()
        threading.Thread(target=self._listen, args=(self._stop,), daemon=True,
                         name="belt-tuner-events").start()

    def stop(self):
        stop, self._stop = self._stop, None
        if stop is None:
            return
        stop.set()
        sock, self._sock = self._sock, None
        if sock is not None:
            try:
                # Wakes the listener at once without waiting on its read.
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def _listen(self, stop):
        parts = urlsplit(self.url)
        while not stop.is_set():
            conn = None
            try:
                conn = http.client.HTTPConnection(
                    parts.hostname, parts.port or 80, timeout=25)
                conn.request("GET", "/api/events",
                             headers={"Accept": "text/event-stream"})
                self._sock = conn.sock
                if stop.is_set():
                    return
                resp = conn.getresponse()
                if resp.status != 200:
                    raise OSError("HTTP %d" % resp.status)
                self.deliver(self._emit, stop, "online", None)
                event, data = None, []
                for raw in resp:
                    if stop.is_set():
                        return
                    line = raw.decode("utf-8", "replace").rstrip("\r\n")
                    if line.startswith("event:"):
                        event = line[6:].strip()
                    elif line.startswith("data:"):
                        data.append(line[5:].lstrip())
                    elif not line:
                        if event and data:
                            try:
                                payload = json.loads("\n".join(data))
                            except ValueError:
                                payload = None
                            if payload is not None:
                                self.deliver(self._emit, stop, event, payload)
                        event, data = None, []
                raise OSError("the service closed the connection")
            except Exception as e:
                if stop.is_set():
                    return
                self.deliver(self._emit, stop, "offline", str(e))
            finally:
                if conn is not None:
                    try:
                        conn.close()
                    except Exception:
                        pass
            stop.wait(2.0)

    def _emit(self, stop, kind, data):
        # Runs on the GTK main loop.  Events from a listener that has been
        # stopped in the meantime are dropped.
        if not stop.is_set():
            self.on_event(kind, data)
        return False

    def post(self, path, body=None, done=None):
        def work():
            error = None
            try:
                req = urllib.request.Request(
                    self.url + "/api/" + path,
                    data=json.dumps(body or {}).encode("utf-8"),
                    headers={"Content-Type": "application/json"})
                with urllib.request.urlopen(req, timeout=10) as resp:
                    resp.read()
            except urllib.error.HTTPError as e:
                try:
                    error = json.loads(e.read().decode("utf-8")).get("error")
                except Exception:
                    error = None
                error = error or "Request failed (%d)" % e.code
            except Exception as e:
                error = "Cannot reach the belt tuner service (%s)" % e
            if done is not None:
                self.deliver(done, error)

        threading.Thread(target=work, daemon=True, name="belt-tuner-post").start()


class Panel(ScreenPanel):
    def __init__(self, screen, title):
        title = title or "Belt Tuner"
        super().__init__(screen, title)
        # KlipperScreen may run __init__ again on the same object.
        previous = getattr(self, "client", None)
        if previous is not None:
            previous.stop()
        self.state = None
        self.frame = None
        self.offline = "Connecting to the belt tuner service…"
        self.started_here = False
        self.pending = None
        self.client = TunerClient(service_url(screen), self._on_event,
                                  GLib.idle_add)

        self.status = Gtk.Label(label=self.offline, xalign=0)
        self.status.set_line_wrap(True)
        self.status.set_ellipsize(Pango.EllipsizeMode.END)
        self.status.set_lines(2)

        self.face = Gtk.DrawingArea(hexpand=True, vexpand=True)
        self.face.connect("draw", self._draw_face)
        self.spec = Gtk.DrawingArea(hexpand=True, vexpand=True)
        self.spec.connect("draw", self._draw_spectrum)
        self.recent = Gtk.Label(label="", xalign=0)
        self.recent.set_line_wrap(True)

        side = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        side.add(self.spec)
        side.add(self.recent)
        vertical = bool(getattr(screen, "vertical_mode", False))
        cols = 2 if vertical else 4
        view = Gtk.Box(spacing=8, homogeneous=False, orientation=(
            Gtk.Orientation.VERTICAL if vertical else Gtk.Orientation.HORIZONTAL))
        view.pack_start(self.face, True, True, 0)
        view.pack_start(side, True, True, 0)
        self.face.set_size_request(240, 120)
        side.set_size_request(150, 80)

        self.btn = {}
        main_rows = Gtk.Grid(column_homogeneous=True, row_homogeneous=True,
                             column_spacing=4, row_spacing=4)
        for i, (key, label, style, cb) in enumerate((
                ("belt", "Belt", "color1", self._next_belt),
                ("mode", "Range", "color2", self._next_mode),
                ("stage", "Target", "color3", self._next_stage),
                ("listen", "Start", "color4", self._toggle_listen),
                ("save", "Save", "color1", self._save),
                ("cycle", "Settle\nand park", "color2", self._cycle),
                ("more", "More", "color3", lambda *_: self._show("more")))):
            self.btn[key] = self._button(label, style, cb)
            main_rows.attach(self.btn[key], i % cols, i // cols, 1, 1)
        self.motors = Gtk.CheckButton(label="Motors off after")
        self.motors.set_active(True)
        main_rows.attach(self.motors, 7 % cols, 7 // cols, 1, 1)
        # The buttons would otherwise claim half of the free height.
        main_rows.set_vexpand(False)
        main_rows.set_size_request(-1, max(100, int(
            getattr(screen, "height", 480) * (0.3 if vertical else 0.26))))

        main = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        main.pack_start(self.status, False, False, 0)
        main.pack_start(view, True, True, 0)
        main.pack_start(main_rows, False, False, 0)

        more = Gtk.Grid(column_homogeneous=True, row_homogeneous=True,
                        column_spacing=4, row_spacing=4, vexpand=True)
        for i, (key, label, style, cb) in enumerate((
                ("home", "Home", "color1", lambda *_: self._action(
                    "home", "Home all axes?")),
                ("park", "Park", "color2", lambda *_: self._action(
                    "park", "Move to the saved parking position?")),
                ("settle", "Settle move", "color3", lambda *_: self._action(
                    "settle", "Sweep the head across the bed to settle the belts?")),
                ("moff", "Motors off", "color4", lambda *_: self._action(
                    "motors_off", "Turn the motors off? The printer must be "
                    "homed again before it can move.")),
                ("here", "Park = here", "color1", self._park_here),
                ("relearn", "Relearn noise", "color2", lambda *_: self._post(
                    "session", {"action": "recalibrate"})),
                ("clear", "Clear plucks", "color3", lambda *_: self._post(
                    "belt", {"clear_plucks": True})),
                ("back", "Back", "color4", lambda *_: self._show("main")))):
            self.btn[key] = self._button(label, style, cb)
            more.attach(self.btn[key], i % cols, i // cols, 1, 1)
        self.more_note = Gtk.Label(
            label="To set the parking position: home, jog the gantry until "
                  "the span you pluck has the right length, then press "
                  "'Park = here'.", xalign=0)
        self.more_note.set_line_wrap(True)
        more_page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        more_page.pack_start(self.more_note, False, False, 0)
        more_page.pack_start(more, True, True, 0)

        self.ask_label = Gtk.Label(label="")
        self.ask_label.set_line_wrap(True)
        self.ask_label.set_justify(Gtk.Justification.CENTER)
        ask_row = Gtk.Box(spacing=8, homogeneous=True)
        ask_row.add(self._button("Yes, go ahead", "color4", self._confirm))
        ask_row.add(self._button("Cancel", "color1", lambda *_: self._show("main")))
        ask = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        ask.pack_start(self.ask_label, True, True, 0)
        ask.pack_start(ask_row, True, True, 0)

        self.stack = Gtk.Stack()
        self.stack.add_named(main, "main")
        self.stack.add_named(more_page, "more")
        self.stack.add_named(ask, "ask")
        self.content.add(self.stack)

    # ------------------------------------------------------------------
    # KlipperScreen hooks
    # ------------------------------------------------------------------
    def activate(self):
        self._show("main")
        self.client.start()

    def deactivate(self):
        # Leaving the panel ends a session it started; the service would
        # stop it anyway once no client is connected.
        if self.started_here and self.state and self.state["session"]["active"]:
            self.client.post("session", {"action": "stop"})
        self.started_here = False
        self.client.stop()

    def back(self):
        if self.stack.get_visible_child_name() != "main":
            self._show("main")
            return True
        return False

    # ------------------------------------------------------------------
    # helpers
    # ------------------------------------------------------------------
    def _button(self, label, style, callback):
        try:
            b = self._gtk.Button(None, label.replace("\n", " "), style)
        except Exception:
            b = Gtk.Button(hexpand=True, vexpand=True)
        self._label(b, label)
        b.connect("clicked", callback)
        return b

    @staticmethod
    def _label(button, text):
        """Set a button's text and keep it wrapped and centred (GTK builds
        a fresh label widget each time the text changes)."""
        if button.get_label() == text:
            return
        button.set_label(text)
        child = button.get_child()
        if isinstance(child, Gtk.Label):
            child.set_line_wrap(True)
            child.set_justify(Gtk.Justification.CENTER)
            child.set_ellipsize(Pango.EllipsizeMode.END)
            child.set_lines(2)

    def _show(self, page):
        if page != "ask":
            self.pending = None      # a question left unanswered is dropped
        self.stack.set_visible_child_name(page)

    def _notify(self, text, level=2):
        try:
            self._screen.show_popup_message(text, level)
        except Exception:
            logging.info("belt tuner: %s", text)

    def _post(self, path, body=None, then=None):
        def done(error):
            if error:
                self._notify(error, 3)
            elif then is not None:
                then()
        self.client.post(path, body, done)

    def _keep_awake(self):
        saver = getattr(self._screen, "screensaver", None)
        try:
            if saver is not None and hasattr(saver, "reset_timeout"):
                saver.reset_timeout()
            elif hasattr(self._screen, "reset_screensaver_timeout"):
                self._screen.reset_screensaver_timeout()
        except Exception:
            pass

    def _belt(self):
        st = self.state
        return next(b for b in st["belts"] if b["id"] == st["selected"])

    def _reading(self):
        st, f = self.state, self.frame
        if st is None or st["action"]["name"] or st["session"]["state"] == "paused":
            return None
        if st["session"]["active"] and f and f.get("provisional"):
            return dict(f["provisional"], pending=True)
        if st["last"] and st["last"]["belt"] == st["selected"]:
            return st["last"]
        plucks = self._belt()["plucks"]
        return plucks[-1] if plucks else None

    # ------------------------------------------------------------------
    # events from the service
    # ------------------------------------------------------------------
    def _on_event(self, kind, data):
        if kind == "offline":
            self.offline = "Belt tuner service not reachable at %s" % self.client.url
            self.state = None
            self.frame = None
        elif kind == "online":
            self.offline = ""
        elif kind == "state":
            before = self.state["last"] if self.state else None
            self.state = data
            if not data["session"]["active"]:
                self.frame = None
            if data["last"] and data["last"] != before:
                self._keep_awake()
        elif kind == "frame":
            self.frame = data
            self.spec.queue_draw()
            self.face.queue_draw()
            return False
        self._refresh()
        return False

    def _refresh(self):
        st = self.state
        if st is None:
            self.status.set_text(self.offline or "Connecting…")
            for b in self.btn.values():
                b.set_sensitive(False)
            self.btn["back"].set_sensitive(True)
            self.face.queue_draw()
            self.spec.queue_draw()
            return
        for b in self.btn.values():
            b.set_sensitive(True)
        k, ses, act = st["klipper"], st["session"], st["action"]
        if act["name"]:
            text = "The printer is moving: %s…" % STEP.get(act["step"], act["step"])
        elif not k["connected"]:
            text = ("Connecting to Klipper…" if k["state"] == "connecting"
                    else "Klipper is not reachable.")
        elif k["state"] != "ready":
            text = "Klipper is %s." % k["state"]
        elif k["print_state"] in ("printing", "paused"):
            text = "A print is running, so tuning is unavailable."
        elif ses["state"] == "calibrating":
            text = "Learning the background noise. Hands off the printer."
        elif ses["state"] == "reconnecting":
            text = "Lost the accelerometer stream. Retrying…"
        elif ses["error"]:
            text = "Listening stopped: %s" % ses["error"]
        elif act["error"]:
            text = "Last step failed: %s" % act["error"]
        elif ses["active"] and st.get("outside"):
            o = st["outside"]
            text = ("Heard %.1f Hz, outside the %d to %d Hz range, so not "
                    "counted. Wider range, or another span of the belt?"
                    % (o["freq"], round(o["band"][0]), round(o["band"][1])))
        elif ses["active"]:
            text = "Listening. Pluck the %s belt." % self._belt()["label"]
        elif ses["reason"]:
            text = ses["reason"]
        else:
            homed = "homed" if set("xyz") <= set(k["homed_axes"]) else "not homed"
            text = "Printer idle, %s, motors %s. Press Start, then pluck." % (
                homed, "on" if k["motors"] else "off")
        self.status.set_text(text)

        belt = self._belt()
        band = st["band"]
        self._label(self.btn["belt"], "Belt\n%s" % belt["label"])
        self._label(self.btn["mode"], "%s\n%d to %d Hz" % (
            st["mode"].capitalize(), round(band[0]), round(band[1])))
        self._label(self.btn["stage"], "Pass %d of %d\n%g Hz" % (
            st["stage"] + 1, len(belt["stages"]), st["target"]))
        self._label(self.btn["listen"],
                    "Stop\nlistening" if ses["active"] else "Start\nlistening")
        self._label(self.btn["save"], "Save\n%s reading" % belt["label"])
        self.btn["save"].set_sensitive(bool(belt["plucks"]))
        park = st["kinds"][st["park_kind"]]["park"]
        can_move = (st["allow_motion"] and k["connected"] and k["state"] == "ready"
                    and k["print_state"] not in ("printing", "paused")
                    and not act["name"])
        self.btn["cycle"].set_sensitive(can_move and park is not None)
        for key in ("home", "settle", "moff"):
            self.btn[key].set_sensitive(can_move)
        self.btn["park"].set_sensitive(can_move and park is not None)
        self.btn["here"].set_sensitive(set("xy") <= set(k["homed_axes"]))
        self.btn["relearn"].set_sensitive(ses["active"])
        how = ("home, jog the gantry until the span you pluck has the "
               "right length, then press 'Park = here'.")
        self.more_note.set_text(
            "Parking position: X %g, Y %g%s. To change it: %s" % (
                park["x"], park["y"],
                "" if park.get("z") is None else ", Z %g" % park["z"], how)
            if park else "No parking position yet. To set it: " + how)
        if belt["plucks"]:
            vals = "  ".join("%.1f" % p["freq"] for p in belt["plucks"])
            self.recent.set_text("Last plucks: %s\nMedian %.1f Hz" % (
                vals, belt["median"]))
        else:
            self.recent.set_text("No plucks yet for %s" % belt["label"])
        kind = st["kinds"][belt["kind"]]
        if getattr(self, "_kind", None) != belt["kind"]:
            self._kind = belt["kind"]
            self.motors.set_active(bool(kind["motors_off"]))
        self.face.queue_draw()
        self.spec.queue_draw()

    # ------------------------------------------------------------------
    # button handlers
    # ------------------------------------------------------------------
    def _next_belt(self, *_):
        ids = [b["id"] for b in self.state["belts"]]
        nxt = ids[(ids.index(self.state["selected"]) + 1) % len(ids)]
        self._post("select", {"belt": nxt})

    def _next_mode(self, *_):
        nxt = MODES[(MODES.index(self.state["mode"]) + 1) % len(MODES)]
        self._post("select", {"mode": nxt})

    def _next_stage(self, *_):
        n = len(self._belt()["stages"])
        self._post("select", {"stage": (self.state["stage"] + 1) % n})

    def _toggle_listen(self, *_):
        active = self.state["session"]["active"]
        self.started_here = not active
        self._post("session", {"action": "stop" if active else "start"})

    def _save(self, *_):
        label = self._belt()["label"]
        self._post("belt", {"belt": self.state["selected"], "save": True},
                   lambda: self._notify("Saved the reading for %s" % label, 1))

    def _park_here(self, *_):
        self._post("park", {"kind": self.state["park_kind"], "use_current": True},
                   lambda: self._notify("Parking position saved", 1))

    def _cycle(self, *_):
        st = self.state
        park = st["kinds"][st["park_kind"]]["park"]
        steps = []
        if not set("xyz") <= set(st["klipper"]["homed_axes"]):
            steps.append("home")
        if st["settle_passes"] > 0:
            steps.append("sweep to settle the belts")
        steps.append("park at X %g, Y %g" % (park["x"], park["y"]))
        if self.motors.get_active():
            steps.append("turn the motors off")
        self._action("cycle", "The printer will: %s.\nIs the bed clear?"
                     % ", ".join(steps), {"motors_off": self.motors.get_active()})

    def _action(self, name, question, extra=None):
        self.ask_label.set_markup(
            "<big>%s</big>" % GLib.markup_escape_text(question))
        self._show("ask")
        self.pending = dict(extra or {}, action=name, confirm=True)

    def _confirm(self, *_):
        body = self.pending
        self._show("main")
        if body:
            self._post("printer", body)

    # ------------------------------------------------------------------
    # drawing
    # ------------------------------------------------------------------
    def _ink(self, widget):
        c = widget.get_style_context().get_color(Gtk.StateFlags.NORMAL)
        return (c.red, c.green, c.blue)

    @staticmethod
    def _text(cr, text, x, y, size, bold=False, align=0.5):
        cr.select_font_face("sans", 0, 1 if bold else 0)
        cr.set_font_size(size)
        ext = cr.text_extents(text)
        cr.move_to(x - ext.width * align - ext.x_bearing, y)
        cr.show_text(text)
        return ext.width

    def _draw_face(self, widget, cr):
        w, h = widget.get_allocated_width(), widget.get_allocated_height()
        ink = self._ink(widget)
        st = self.state
        if st is None:
            cr.set_source_rgba(*ink, 0.6)
            self._text(cr, "No connection", w / 2, h / 2, max(12, h * 0.09))
            return False
        r = self._reading()
        status = r["status"] if r else "none"
        col = COLORS[status]
        # --- the number ---
        size = min(h * 0.40, w * 0.26)
        cr.set_source_rgba(*ink, 0.55 if (r and r.get("pending")) else (1 if r else 0.3))
        num = "%.1f" % r["freq"] if r else "– –"
        nw = self._text(cr, num, w / 2 - size * 0.18, h * 0.40, size, bold=True)
        cr.set_source_rgba(*ink, 0.6)
        self._text(cr, "Hz", w / 2 - size * 0.18 + nw / 2 + size * 0.08, h * 0.40,
                   size * 0.28, align=0)
        # --- verdict ---
        small = max(11, min(h * 0.09, w * 0.055))
        if r:
            cr.set_source_rgb(*col)
            self._text(cr, VERDICT[status], w / 2, h * 0.40 + small * 1.5,
                       small * 1.25, bold=True)
            cr.set_source_rgba(*ink, 0.7)
            self._text(cr, "%+.1f Hz from %g Hz" % (r["dev"], st["target"]),
                       w / 2, h * 0.40 + small * 2.8, small)
        else:
            msg = {"listening": "Listening: pluck the belt",
                   "calibrating": "Hands off: learning noise",
                   "paused": "Paused while the printer moves",
                   "starting": "Starting…",
                   "reconnecting": "Reconnecting…"}.get(
                       st["session"]["state"], "Press Start, then pluck")
            cr.set_source_rgba(*ink, 0.7)
            self._text(cr, msg, w / 2, h * 0.40 + small * 1.6, small)
        # --- gauge: a timing belt seen side-on, teeth as the scale ---
        span, tol, target = st["gauge_span"], st["tolerance"], st["target"]
        x0, x1 = w * 0.05, w * 0.95
        top, bottom = h * 0.72, h * 0.84
        px = (x1 - x0) / (2 * span)
        cx = (x0 + x1) / 2
        belt_ink = (*ink, 0.24)   # readable on dark and on light themes
        cr.set_source_rgba(*belt_ink)
        cr.rectangle(x0, top, x1 - x0, bottom - top)
        cr.fill()
        f = math.ceil(target - span)
        while f <= target + span:
            x = x0 + (f - (target - span)) * px
            major = f % 5 == 0
            tw = max(2.0, px * (0.55 if major else 0.4))
            cr.set_source_rgba(*belt_ink)
            cr.rectangle(x - tw / 2, bottom, tw, (bottom - top) * (0.5 if major else 0.3))
            cr.fill()
            if major:
                cr.set_source_rgba(*ink, 0.7)
                self._text(cr, "%d" % f, x, bottom + (bottom - top) * 0.5 + small * 0.95,
                           small * 0.85)
            f += 1
        cr.set_source_rgba(*COLORS["ok"], 0.7)
        cr.rectangle(cx - tol * px, top, 2 * tol * px, bottom - top)
        cr.fill()
        cr.set_source_rgb(*ink)
        cr.set_line_width(2)
        cr.move_to(cx, top - 4)
        cr.line_to(cx, bottom)
        cr.stroke()
        if r:
            x = cx + max(-span, min(span, r["dev"])) * px
            tri = (bottom - top) * 0.55
            cr.set_source_rgb(*col)
            cr.move_to(x - tri * 0.6, top - tri - 3)
            cr.line_to(x + tri * 0.6, top - tri - 3)
            cr.line_to(x, top - 2)
            cr.close_path()
            cr.fill()
            cr.set_line_width(3)
            cr.move_to(x, top - 3)
            cr.line_to(x, bottom + 2)
            cr.stroke()
        return False

    def _draw_spectrum(self, widget, cr):
        w, h = widget.get_allocated_width(), widget.get_allocated_height()
        ink = self._ink(widget)
        st, f = self.state, self.frame
        sp = f.get("spectrum") if f else None
        fs = max(9, min(h * 0.11, 13))
        if sp and not sp["db"]:
            sp = None
        # The last pluck stays on screen after the belt has gone quiet.
        held = st.get("held") if st else None
        if held and not (st["last"] and st["last"]["belt"] == st["selected"]):
            held = None
        base = sp or held
        if st is None or not base:
            cr.set_source_rgba(*ink, 0.5)
            self._text(cr, "Spectrum: not listening", w / 2, h / 2, fs)
            return False
        db = sp["db"] if sp else []
        noise = sp["noise_db"] if sp else []
        fa, fb = base["f0"], base["f0"] + base["df"] * (len(base["db"]) - 1)
        ref = sorted(noise or db or held["db"])
        lo = math.floor((ref[len(ref) // 2] - 8) / 10) * 10
        top = max(db + (held["db"] if held else []))
        hi = max(math.ceil((top + 4) / 10) * 10, lo + 40)
        ml, mb = 4, fs * 1.5

        def X(freq):
            return ml + (freq - fa) / (fb - fa) * (w - 2 * ml)

        def Y(v):
            return 2 + (hi - min(hi, max(lo, v))) / (hi - lo) * (h - mb - 2)

        cr.set_source_rgba(*ink, 0.09)
        cr.rectangle(X(st["band"][0]), 2, X(st["band"][1]) - X(st["band"][0]), h - mb - 2)
        cr.fill()
        cr.set_source_rgba(*ink, 0.6)
        tick = math.ceil(fa / 50) * 50
        while tick <= fb:
            self._text(cr, "%d" % tick, X(tick), h - 3, fs * 0.9)
            tick += 50
        for src, arr, color, width, dash in (
                (sp, noise, (0.61, 0.61, 0.61), 1.2, []),
                (held, held["db"] if held else [], COLORS["low"], 1.4, [2, 3]),
                (sp, db, COLORS["low"], 1.8, [])):
            if not arr:
                continue
            cr.set_source_rgb(*color)
            cr.set_line_width(width)
            cr.set_dash(dash)
            for i, v in enumerate(arr):
                x, y = X(src["f0"] + i * src["df"]), Y(v)
                if i:
                    cr.line_to(x, y)
                else:
                    cr.move_to(x, y)
            cr.stroke()
        cr.set_dash([])
        cr.set_source_rgba(*ink, 0.7)
        cr.set_line_width(1.2)
        cr.set_dash([5, 4])
        cr.move_to(X(st["target"]), 2)
        cr.line_to(X(st["target"]), h - mb)
        cr.stroke()
        cr.set_dash([])
        return False
