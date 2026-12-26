# SPDX-License-Identifier: GPL-3.0-or-later
"""KlipperScreen panel tests.

The panel runs inside a stand-in for KlipperScreen (tools/ks_stub.py) and
talks to the real service, which in turn talks to the Klipper SIMULATOR.
They are skipped where GTK 3 or a display is not available.  Passing here
does not replace trying the panel in a real KlipperScreen.
"""
import json
import os
import socket
import subprocess
import sys
import time
import unittest
import urllib.request

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools"))

try:
    import gi
    gi.require_version("Gtk", "3.0")
    from gi.repository import GLib, Gtk
    HAVE_GTK = bool(Gtk.init_check(None)[0])
except Exception:                                    # pragma: no cover
    HAVE_GTK = False

if HAVE_GTK:
    import ks_stub


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def pump(until, timeout=12.0):
    """Run the GTK main loop until ``until()`` is true."""
    ctx = GLib.MainContext.default()
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        while ctx.pending():
            ctx.iteration(False)
        if until():
            return True
        time.sleep(0.02)
    return False


@unittest.skipUnless(HAVE_GTK, "GTK 3 with a display is needed")
class PanelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.port = free_port()
        cls.url = "http://127.0.0.1:%d" % cls.port
        cls.proc = subprocess.Popen(
            [sys.executable, "-m", "belt_tuner", "demo", "--port", str(cls.port),
             "--auto-pluck", "3", "--freq", "109.8"],
            cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        end = time.monotonic() + 15
        while True:
            try:
                cls.get("state")
                break
            except OSError:
                if time.monotonic() > end or cls.proc.poll() is not None:
                    cls.proc.kill()
                    raise RuntimeError("the demo service did not start")
                time.sleep(0.1)
        os.environ["BELT_TUNER_URL"] = cls.url
        cls.module = ks_stub.load_panel()

    @classmethod
    def tearDownClass(cls):
        os.environ.pop("BELT_TUNER_URL", None)
        cls.proc.terminate()
        try:
            cls.proc.wait(5)
        except subprocess.TimeoutExpired:
            cls.proc.kill()

    @classmethod
    def get(cls, path):
        with urllib.request.urlopen("%s/api/%s" % (cls.url, path), timeout=3) as r:
            return json.loads(r.read().decode())

    @classmethod
    def post(cls, path, body):
        req = urllib.request.Request(
            "%s/api/%s" % (cls.url, path), data=json.dumps(body).encode(),
            headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=5) as r:
            return json.loads(r.read().decode())

    def setUp(self):
        self.post("session", {"action": "stop"})
        self.post("select", {"belt": "a", "mode": "medium", "stage": 2})
        self.screen = ks_stub.FakeScreen(800, 480)
        self.panel = self.module.Panel(self.screen, "Belt Tuner")
        self.win = ks_stub.build_window(self.panel, self.screen, offscreen=True)
        self.win.show_all()
        self.panel.activate()
        self.assertTrue(pump(lambda: self.panel.state is not None
                             and self.panel.state["klipper"]["connected"]),
                        "no state arrived from the service")

    def tearDown(self):
        self.panel.deactivate()
        self.win.destroy()
        pump(lambda: False, 0.1)

    def click(self, name):
        button = self.panel.btn[name]
        self.assertTrue(button.get_sensitive(), "%s is disabled" % name)
        button.clicked()

    def page(self):
        return self.panel.stack.get_visible_child_name()

    # ------------------------------------------------------------------
    def test_idle_screen(self):
        p = self.panel
        self.assertIn("Press Start", p.status.get_text())
        self.assertIn("A", p.btn["belt"].get_label())
        self.assertIn("80 to 150 Hz", p.btn["mode"].get_label())
        self.assertIn("110 Hz", p.btn["stage"].get_label())
        self.assertIn("Start", p.btn["listen"].get_label())
        self.assertFalse(p.btn["relearn"].get_sensitive())
        # No parking position has been set, so nothing can park yet.
        self.assertFalse(p.btn["cycle"].get_sensitive())
        self.assertFalse(p.btn["park"].get_sensitive())
        self.assertIn("No parking position yet", p.more_note.get_text())
        # Opening the panel moved nothing and started nothing.
        state = self.get("state")
        self.assertFalse(state["session"]["active"])
        self.assertIsNone(state["action"]["name"])

    def test_belt_range_and_pass_buttons(self):
        p = self.panel
        self.click("belt")
        self.assertTrue(pump(lambda: p.state["selected"] == "b"))
        self.assertIn("B", p.btn["belt"].get_label())
        for _ in range(2):                      # on to Z0
            before = p.state["selected"]
            self.click("belt")
            self.assertTrue(pump(lambda: p.state["selected"] != before))
        self.assertEqual(p.state["selected"], "z1")
        self.assertIn("105 to 185 Hz", p.btn["mode"].get_label())
        self.assertIn("140 Hz", p.btn["stage"].get_label())
        self.assertFalse(p.motors.get_active())     # Z belts: motors stay on
        self.click("mode")
        self.assertTrue(pump(lambda: p.state["mode"] == "fine"))
        self.click("stage")
        self.assertTrue(pump(lambda: p.state["stage"] == 0))
        self.assertIn("Pass 1 of 3", p.btn["stage"].get_label())
        self.assertIn("130 Hz", p.btn["stage"].get_label())

    def test_listening_shows_and_saves_a_reading(self):
        p = self.panel
        self.click("listen")
        self.assertTrue(pump(lambda: p.state["session"]["active"]))
        self.assertIn("Stop", p.btn["listen"].get_label())
        self.assertTrue(pump(lambda: len(p._belt()["plucks"]) >= 2, 25),
                        "no simulated plucks were measured")
        reading = p._reading()
        self.assertAlmostEqual(reading["freq"], 109.8, delta=1.0)
        self.assertEqual(reading["status"], "ok")
        self.assertIn("Median", p.recent.get_text())
        self.assertGreater(self.screen.screensaver.resets, 0)
        self.assertIsNotNone(p.frame)
        self.draw_everything()
        self.click("save")
        self.assertTrue(pump(lambda: p._belt()["saved"] is not None))
        self.assertTrue(any("Saved" in m for _, m in self.screen.popups))
        self.post("belt", {"belt": "a", "clear_saved": True})
        # Leaving the panel ends the session it started.
        p.deactivate()
        end = time.monotonic() + 5
        while self.get("state")["session"]["active"] and time.monotonic() < end:
            time.sleep(0.1)
        self.assertFalse(self.get("state")["session"]["active"])

    def test_moves_only_after_confirmation(self):
        p = self.panel
        self.click("more")
        self.assertEqual(self.page(), "more")
        self.click("home")
        self.assertEqual(self.page(), "ask")
        self.assertIn("Home all axes", p.ask_label.get_text())
        pump(lambda: False, 0.5)
        self.assertEqual(self.get("state")["klipper"]["homed_axes"], "")
        self.assertTrue(p.back())                       # cancel with Back
        self.assertEqual(self.page(), "main")
        self.assertIsNone(p.pending)
        pump(lambda: False, 0.5)
        self.assertEqual(self.get("state")["klipper"]["homed_axes"], "")
        self.assertFalse(p.back())                      # now Back leaves

        self.click("home")
        p._confirm()
        self.assertTrue(pump(lambda: p.state["klipper"]["homed_axes"] == "xyz", 20))
        # Homed: the current position can become the parking position ...
        self.click("here")
        self.assertTrue(pump(
            lambda: p.state["kinds"]["ab"]["park"] is not None))
        self.assertTrue(pump(lambda: p.btn["cycle"].get_sensitive()))
        # ... and the whole routine asks first, listing what it will do.
        self.click("cycle")
        self.assertEqual(self.page(), "ask")
        text = p.ask_label.get_text()
        self.assertIn("park at X", text)
        self.assertIn("turn the motors off", text)
        p._confirm()
        self.assertTrue(pump(lambda: p.state["action"]["name"] == "cycle", 5))
        self.assertIn("printer is moving", p.status.get_text())
        self.assertTrue(pump(lambda: p.state["action"]["name"] is None, 40))
        self.assertFalse(p.state["klipper"]["motors"])
        self.assertIsNone(p.state["action"]["error"])
        self.post("park", {"kind": "ab", "clear": True})

    def test_service_not_running(self):
        os.environ["BELT_TUNER_URL"] = "http://127.0.0.1:%d" % free_port()
        try:
            panel = self.module.Panel(self.screen, "Belt Tuner")
        finally:
            os.environ["BELT_TUNER_URL"] = self.url
        panel.activate()
        try:
            self.assertTrue(pump(
                lambda: "not reachable" in panel.status.get_text(), 8))
            self.assertFalse(panel.btn["listen"].get_sensitive())
            self.assertFalse(panel.btn["home"].get_sensitive())
        finally:
            panel.deactivate()

    def test_can_be_initialised_again_and_reopened(self):
        p = self.panel
        first = p.client
        p.__init__(self.screen, "Belt Tuner")
        self.assertIsNot(p.client, first)
        self.assertIsNone(first._stop)
        p.activate()
        self.assertTrue(pump(lambda: p.state is not None))
        p.deactivate()
        p.activate()
        p.state = None
        self.assertTrue(pump(lambda: p.state is not None))

    def test_portrait_layout_fits(self):
        screen = ks_stub.FakeScreen(480, 800)
        panel = self.module.Panel(screen, "Belt Tuner")
        win = ks_stub.build_window(panel, screen, offscreen=True)
        win.show_all()
        panel.activate()
        try:
            self.assertTrue(pump(lambda: panel.state is not None))
            pump(lambda: False, 0.3)
            self.assertLessEqual(win.get_allocated_width(), 480)
        finally:
            panel.deactivate()
            win.destroy()

    def draw_everything(self):
        try:
            import cairo
        except ImportError:
            return
        surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, 400, 240)
        for draw, widget in ((self.panel._draw_face, self.panel.face),
                             (self.panel._draw_spectrum, self.panel.spec)):
            draw(widget, cairo.Context(surface))
        # Something was actually painted.
        self.assertTrue(any(surface.get_data()))


class ServiceUrl(unittest.TestCase):
    @unittest.skipUnless(HAVE_GTK, "GTK 3 with a display is needed")
    def test_where_the_panel_looks_for_the_service(self):
        module = ks_stub.load_panel()
        saved = os.environ.pop("BELT_TUNER_URL", None)
        home = os.environ.get("HOME")
        os.environ["HOME"] = "/nonexistent"
        try:
            screen = ks_stub.FakeScreen()
            self.assertEqual(module.service_url(screen), "http://127.0.0.1:7136")
            screen.moonraker_endpoint = "http://192.168.1.20:7125"
            self.assertEqual(module.service_url(screen),
                             "http://192.168.1.20:7136")
            os.environ["BELT_TUNER_URL"] = "http://10.0.0.9:8000/"
            self.assertEqual(module.service_url(screen), "http://10.0.0.9:8000")
        finally:
            os.environ.pop("BELT_TUNER_URL", None)
            if saved is not None:
                os.environ["BELT_TUNER_URL"] = saved
            if home is not None:
                os.environ["HOME"] = home


if __name__ == "__main__":
    unittest.main()
