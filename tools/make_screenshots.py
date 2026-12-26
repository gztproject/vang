#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Regenerate the pictures in docs/images.

Everything shown comes from the built-in SIMULATOR: this script starts the
demo (service plus simulated printer), plays a short tuning session by
sending simulated plucks, and photographs the web page with a headless
Chromium and the KlipperScreen panel with tools/preview_panel.py.

    python3 tools/make_screenshots.py

Needs chromium (or google-chrome) for the web pictures and GTK 3 for the
KlipperScreen ones; whichever is missing is skipped.
"""
import glob
import json
import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "docs", "images")
PORT = 7191
URL = "http://127.0.0.1:%d" % PORT


def api(path, body=None):
    req = urllib.request.Request(URL + "/api/" + path)
    if body is not None:
        req.data = json.dumps(body).encode()
        req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req, timeout=5) as r:
        return json.loads(r.read().decode())


def wait(predicate, timeout=30.0, what="condition"):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return
        time.sleep(0.1)
    raise SystemExit("timed out waiting for " + what)


class Sim:
    """Talks straight to the simulated Klipper socket to cause plucks."""

    def __init__(self, path):
        self.path = path

    def gcode(self, script):
        s = socket.socket(socket.AF_UNIX)
        s.settimeout(5)
        s.connect(self.path)
        s.sendall(json.dumps({"id": 1, "method": "gcode/script",
                              "params": {"script": script}}).encode() + b"\x03")
        s.recv(4096)
        s.close()

    def pluck(self, freq, amp=700):
        n = len(api("diagnostics")["plucks"])
        self.gcode("SIM_PLUCK FREQ=%.2f AMP=%d" % (freq, amp))
        wait(lambda: len(api("diagnostics")["plucks"]) > n, 10, "pluck")
        time.sleep(0.8)


def chromium():
    for name in ("chromium", "chromium-browser", "google-chrome"):
        path = shutil.which(name)
        if path:
            return path
    return None


def web_shot(name, query, width, height, dark=True):
    exe = chromium()
    if exe is None:
        print("no chromium: skipping", name)
        return
    out = os.path.join(OUT, name)
    subprocess.run(
        [exe, "--headless=new", "--disable-gpu", "--hide-scrollbars",
         "--force-device-scale-factor=1", "--window-size=%d,%d" % (width, height),
         "--virtual-time-budget=4000", "--screenshot=" + out]
        + (["--force-dark-mode"] if dark else [])
        + ["%s/?snapshot=1%s" % (URL, query)],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60)
    print("wrote", out)


def panel_shot(name, *extra):
    out = os.path.join(OUT, name)
    r = subprocess.run(
        [sys.executable, os.path.join(ROOT, "tools", "preview_panel.py"),
         "--url", URL, "--screenshot", out, "--after", "1.5", *extra],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60)
    print("wrote" if r.returncode == 0 else "skipped (no GTK?)", out)


def main():
    os.makedirs(OUT, exist_ok=True)
    before = set(glob.glob("/tmp/belt-tuner-demo-*"))
    demo = subprocess.Popen(
        [sys.executable, "-m", "belt_tuner", "demo", "--port", str(PORT)],
        cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        wait(lambda: _up(), 15, "the demo service")
        new = set(glob.glob("/tmp/belt-tuner-demo-*")) - before
        sim = Sim(os.path.join(new.pop(), "klippy.sock"))

        # Before anything is set up: no parking position, nothing homed.
        wait(lambda: api("state")["klipper"]["connected"], 10, "Klipper")
        web_shot("web-first-run.png", "&park", 1180, 1180)

        # A parking position, then the routine: home, settle, park, motors off.
        api("printer", {"action": "home", "confirm": True})
        wait(lambda: api("state")["action"]["name"] is None
             and api("state")["klipper"]["homed_axes"] == "xyz", 60, "homing")
        api("park", {"kind": "ab", "x": 175, "y": 100})
        api("printer", {"action": "cycle", "confirm": True, "motors_off": True})
        time.sleep(0.5)
        wait(lambda: api("state")["action"]["name"] is None, 90, "the routine")

        api("session", {"action": "start"})
        wait(lambda: api("state")["session"]["state"] == "listening", 30,
             "listening")
        # Belt A, final pass: three plucks close to the target, then saved.
        api("select", {"belt": "a", "mode": "medium", "stage": 2})
        for f in (109.6, 110.2, 110.4):
            sim.pluck(f)
        api("belt", {"belt": "a", "save": True})
        # Belt B: still a little low.
        api("select", {"belt": "b"})
        for f in (107.6, 108.3):
            sim.pluck(f)
        api("belt", {"belt": "b", "save": True})
        sim.pluck(108.9)
        web_shot("web-tuner.png", "", 1180, 1560)
        web_shot("web-tuner-light.png", "", 1180, 1830, dark=False)
        panel_shot("klipperscreen-tuner.png")
        panel_shot("klipperscreen-more.png", "--click", "more")
        panel_shot("klipperscreen-confirm.png", "--click", "cycle")

        # Something for the diagnostics list: a pluck on another span, well
        # outside the search range, and a knock on the frame.
        sim.gcode("SIM_PLUCK FREQ=177.6 AMP=700")
        wait(lambda: api("state")["outside"] is not None, 5, "the hint")
        web_shot("web-phone.png", "", 390, 1330)
        sim.gcode("SIM_KNOCK AMP=4000")
        time.sleep(1.4)
        web_shot("web-diagnostics.png", "&diag", 1100, 1000)
        api("session", {"action": "stop"})
    finally:
        demo.terminate()
        try:
            demo.wait(5)
        except subprocess.TimeoutExpired:
            demo.kill()


def _up():
    try:
        api("state")
        return True
    except OSError:
        return False


if __name__ == "__main__":
    main()
