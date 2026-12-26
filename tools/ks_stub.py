# SPDX-License-Identifier: GPL-3.0-or-later
"""A stand-in for the few parts of KlipperScreen that the belt tuner panel
touches, so the panel can be opened on a desktop (or in the tests) without
KlipperScreen or a printer.

It imitates KlipperScreen's panel base class, its button factory and the
rough look of its default theme.  It is a development aid only: a pass here
does not replace trying the panel in a real KlipperScreen.
"""
import importlib.util
import os
import sys
import types

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, Gtk  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
PANEL = os.path.join(os.path.dirname(HERE), "klipperscreen", "belt_tuner.py")

CSS = b"""
* { font-family: "Free Sans", "DejaVu Sans", sans-serif; font-size: 15px;
    color: #ffffff; text-shadow: none; -gtk-icon-shadow: none; }
window, .content, box, grid, stack { background-color: #13181c; }
.chrome { background-color: #1d2327; }
.title { font-size: 17px; padding: 8px 12px; }
button { background-image: none; background-color: #23292e; border: 0;
         border-bottom: 5px solid #40474d; border-radius: 4px; padding: 6px;
         box-shadow: none; }
button:disabled { opacity: 0.4; }
button.color1 { border-color: #ed6500; }
button.color2 { border-color: #b10080; }
button.color3 { border-color: #009384; }
button.color4 { border-color: #a7e100; }
checkbutton { padding: 6px; }
"""


class FakeGtk:
    def __init__(self, screen):
        self.screen = screen

    def Button(self, image_name=None, label=None, style=None, scale=None,
               position=Gtk.PositionType.TOP, lines=2):
        b = Gtk.Button(hexpand=True, vexpand=True, can_focus=False)
        if label is not None:
            b.set_label(label.replace("\n", " "))
        if style is not None:
            b.get_style_context().add_class(style)
        return b


class FakeScreensaver:
    def __init__(self):
        self.resets = 0

    def reset_timeout(self, *args):
        self.resets += 1


class FakeScreen:
    def __init__(self, width=800, height=480,
                 endpoint="http://127.0.0.1:7125"):
        self.width, self.height = width, height
        self.vertical_mode = height > width
        self.moonraker_endpoint = endpoint
        self.gtk = FakeGtk(self)
        self._config = None
        self.files = None
        self.printer = None
        self.screensaver = FakeScreensaver()
        self.popups = []

    def show_popup_message(self, message, level=3, from_ws=False):
        self.popups.append((level, message))
        print("popup[%d]: %s" % (level, message), flush=True)


class ScreenPanel:
    _screen = None
    _config = None
    _files = None
    _printer = None
    _gtk = None
    defer_save_config_prompt = False

    def __init__(self, screen, title, **kwargs):
        ScreenPanel._screen = screen
        ScreenPanel._config = screen._config
        ScreenPanel._files = screen.files
        ScreenPanel._printer = screen.printer
        ScreenPanel._gtk = screen.gtk
        self.menu = None
        self.labels = {}
        self.title = title
        self.content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL,
                               hexpand=True, vexpand=True)
        self.content.get_style_context().add_class("content")


def install():
    """Register the fake ``ks_includes.screen_panel`` module."""
    pkg = types.ModuleType("ks_includes")
    pkg.__path__ = []
    mod = types.ModuleType("ks_includes.screen_panel")
    mod.ScreenPanel = ScreenPanel
    pkg.screen_panel = mod
    sys.modules["ks_includes"] = pkg
    sys.modules["ks_includes.screen_panel"] = mod


def load_panel(path=PANEL):
    """Import the panel file the way KlipperScreen does: by file name."""
    install()
    spec = importlib.util.spec_from_file_location("ks_panel_belt_tuner", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def apply_theme():
    provider = Gtk.CssProvider()
    provider.load_from_data(CSS)
    Gtk.StyleContext.add_provider_for_screen(
        Gdk.Screen.get_default(), provider,
        Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION + 1)
    settings = Gtk.Settings.get_default()
    if settings is not None:
        settings.set_property("gtk-application-prefer-dark-theme", True)


def build_window(panel, screen, offscreen=False):
    """Put the panel inside something shaped like KlipperScreen's frame:
    a title bar on top and the narrow action bar on the left."""
    win = Gtk.OffscreenWindow() if offscreen else Gtk.Window(title="Belt Tuner")
    win.set_default_size(screen.width, screen.height)
    win.set_size_request(screen.width, screen.height)
    title = Gtk.Label(label=panel.title, xalign=0)
    title.get_style_context().add_class("title")
    bar = Gtk.Box()
    bar.get_style_context().add_class("chrome")
    bar.add(title)
    side = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
    side.get_style_context().add_class("chrome")
    side.set_size_request(int(screen.width * 0.1), -1)
    back = Gtk.Button(label="Back", vexpand=True, can_focus=False)

    def go_back(*_):
        if not (hasattr(panel, "back") and panel.back()) and not offscreen:
            win.close()
    back.connect("clicked", go_back)
    side.add(back)
    for name in ("Home", "Stop"):
        side.add(Gtk.Button(label=name, vexpand=True, sensitive=False))
    right = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
    right.add(bar)
    holder = Gtk.Box(margin=6)
    holder.add(panel.content)
    right.pack_start(holder, True, True, 0)
    row = Gtk.Box()
    row.add(side)
    row.pack_start(right, True, True, 0)
    win.add(row)
    return win
