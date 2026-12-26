#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Open the KlipperScreen belt tuner panel on a desktop.

The panel needs a running belt-tuner service.  The quickest is the built-in
simulator, which needs no printer:

    python3 -m belt_tuner demo --auto-pluck 3
    python3 tools/preview_panel.py

With --screenshot the panel is drawn off-screen and saved as a PNG without
opening a window.
"""
import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ks_stub  # noqa: E402

from gi.repository import GLib, Gtk  # noqa: E402


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--url", default="http://127.0.0.1:7136",
                    help="address of the belt-tuner service")
    ap.add_argument("--size", default="800x480", help="screen size, WxH")
    ap.add_argument("--screenshot", metavar="FILE",
                    help="draw off-screen and save a PNG instead of a window")
    ap.add_argument("--after", type=float, default=4.0,
                    help="seconds to wait before the screenshot")
    ap.add_argument("--click", default="",
                    help="comma-separated button names to press first, "
                         "e.g. listen or more or cycle")
    args = ap.parse_args()
    width, height = (int(v) for v in args.size.lower().split("x"))

    os.environ["BELT_TUNER_URL"] = args.url
    module = ks_stub.load_panel()
    ks_stub.apply_theme()
    screen = ks_stub.FakeScreen(width, height)
    panel = module.Panel(screen, "Belt Tuner")
    win = ks_stub.build_window(panel, screen, offscreen=bool(args.screenshot))

    def finish(*_):
        panel.deactivate()
        Gtk.main_quit()
        return False

    win.connect("destroy", finish)
    win.show_all()
    panel.activate()

    clicks = [c.strip() for c in args.click.split(",") if c.strip()]

    def press(name):
        button = panel.btn.get(name)
        if button is None:
            print("no button called %r; have: %s" % (name, ", ".join(panel.btn)))
        elif button.get_sensitive():
            button.clicked()
        else:
            print("button %r is disabled right now" % name)
        return False

    for i, name in enumerate(clicks):
        GLib.timeout_add(int(1500 + 800 * i), press, name)

    if args.screenshot:
        def shoot():
            pixbuf = win.get_pixbuf()
            pixbuf.savev(args.screenshot, "png", [], [])
            print("saved", args.screenshot)
            return finish()
        GLib.timeout_add(int((args.after + 1.5 + 0.8 * len(clicks)) * 1000), shoot)
    Gtk.main()


if __name__ == "__main__":
    main()
