# SPDX-License-Identifier: GPL-3.0-or-later
"""Tests for belt_tuner.conf handling and for recordings (replay)."""
import contextlib
import io
import os
import re
import sys
import tempfile
import unittest

import numpy as np

ROOT = os.path.join(os.path.dirname(__file__), "..")
sys.path.insert(0, ROOT)

from belt_tuner import synth  # noqa: E402
from belt_tuner.__main__ import main as cli  # noqa: E402
from belt_tuner.capture import load_capture, save_capture  # noqa: E402
from belt_tuner.config import Config, ConfigError, load_config  # noqa: E402

EXAMPLE = os.path.join(ROOT, "config", "belt_tuner.conf")


class ConfigFile(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.tmp.cleanup()

    def load(self, text):
        path = os.path.join(self.tmp.name, "belt_tuner.conf")
        with open(path, "w") as f:
            f.write(text)
        return load_config(path)

    def test_missing_file_gives_defaults(self):
        cfg = load_config(os.path.join(self.tmp.name, "nope.conf"))
        self.assertEqual(cfg.port, 7136)
        self.assertEqual(cfg.kinds["ab"].target, 110.0)
        self.assertEqual(cfg.kinds["z"].target, 140.0)
        self.assertEqual(cfg.kinds["ab"].modes["coarse"], (60.0, 220.0))
        self.assertEqual(cfg.kinds["ab"].modes["medium"], (80.0, 150.0))
        self.assertEqual(cfg.kinds["ab"].modes["fine"], (90.0, 130.0))
        self.assertEqual(cfg.stages, (-10.0, -5.0, 0.0))
        self.assertAlmostEqual(cfg.detector.min_concentration, 0.25)
        self.assertEqual(cfg.belt_ids(),
                         ["a", "b", "z0", "z1", "z2", "z3", "custom"])

    def test_no_parking_position_is_built_in(self):
        # Parking coordinates are printer specific and must come from the
        # user, so neither the defaults nor the example file may carry any.
        self.assertFalse(any("park_x" in f or "park_y" in f
                             for f in vars(Config())))
        with open(EXAMPLE) as f:
            text = f.read()
        self.assertNotRegex(text, r"(?mi)^#?\s*(park_?x|park_?y|x175|x:\s*175)")

    def test_example_file_is_all_defaults(self):
        self.assertEqual(load_config(EXAMPLE), load_config(None))

    def test_example_file_documents_real_options_with_real_defaults(self):
        with open(EXAMPLE) as f:
            text = f.read()
        live = re.sub(r"(?m)^#([a-z_0-9]+:)", r"\1", text)
        self.assertGreater(len(re.findall(r"(?m)^[a-z_0-9]+:", live)), 50)
        self.assertEqual(self.load(live), load_config(None))

    def test_values_are_read(self):
        cfg = self.load("""
[server]
port: 7200          # inline comments are fine
host = 127.0.0.1
[tuning]
stages: -20, -10, -5, 0
tolerance: 0.5
[motion]
allow_motion: no
home_gcode: MY_HOME
[belts ab]
target: 105
fine: 95 - 115
motors_off: false
[belts z]
coarse: 90,240
[detector]
min_concentration: 0.3
require_onset: yes
axes: XY
""")
        self.assertEqual((cfg.host, cfg.port), ("127.0.0.1", 7200))
        self.assertEqual(cfg.stages, (-20.0, -10.0, -5.0, 0.0))
        self.assertFalse(cfg.allow_motion)
        self.assertEqual(cfg.home_gcode, "MY_HOME")
        self.assertEqual(cfg.kinds["ab"].target, 105.0)
        self.assertEqual(cfg.kinds["ab"].modes["fine"], (95.0, 115.0))
        self.assertFalse(cfg.kinds["ab"].motors_off)
        self.assertEqual(cfg.kinds["z"].modes["coarse"], (90.0, 240.0))
        self.assertAlmostEqual(cfg.detector.min_concentration, 0.3)
        self.assertTrue(cfg.detector.require_onset)
        self.assertEqual(cfg.detector.axes, "xy")

    def test_search_ranges_follow_a_changed_target(self):
        cfg = self.load("[belts ab]\ntarget: 165\n")
        self.assertEqual(cfg.kinds["ab"].modes["fine"], (135.0, 195.0))
        self.assertEqual(cfg.kinds["ab"].modes["coarse"], (90.0, 330.0))
        self.assertEqual(cfg.kinds["z"].modes["fine"], (120.0, 160.0))
        # ... but not the ones the file sets itself.
        cfg = self.load("[belts ab]\ntarget: 165\nfine: 150-180\n")
        self.assertEqual(cfg.kinds["ab"].modes["fine"], (150.0, 180.0))
        self.assertEqual(cfg.kinds["ab"].modes["medium"], (120.0, 225.0))

    def test_mistakes_are_reported_not_ignored(self):
        for bad in ("[server]\nprot: 7136\n",
                    "[servr]\nport: 7136\n",
                    "[server]\nport: abc\n",
                    "[server]\nport: 99999\n",
                    "[belts ab]\nfine: 130-90\n",
                    "[belts ab]\ntarget: -5\n",
                    "[tuning]\ntolerance: 0\n",
                    "[detector]\nmin_concentration: 1.5\n",
                    "[detector]\nband_lo: 10\n",
                    "[motion]\ntravel_speed: 0\n"):
            with self.assertRaises(ConfigError, msg=bad):
                self.load(bad)

    def test_data_path_sets_the_usual_locations(self):
        cfg = load_config(None, os.path.join(self.tmp.name, "printer_data"))
        base = os.path.join(self.tmp.name, "printer_data")
        self.assertEqual(cfg.socket, os.path.join(base, "comms", "klippy.sock"))
        self.assertEqual(cfg.data_dir, os.path.join(base, "belt_tuner"))
        self.assertEqual(cfg.log_file, os.path.join(base, "logs", "belt-tuner.log"))


class Recordings(unittest.TestCase):
    FS = 3187.3

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        scene = synth.Scene(seed=21)
        scene.pluck(4.0, 108.4, amp=700)
        scene.pluck(7.0, 109.6, amp=700)
        scene.knock(10.0)
        self.t, self.xyz = synth.render_scene(scene, 13.0, self.FS)

    def tearDown(self):
        self.tmp.cleanup()

    def replay(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = cli(["replay", *args])
        return code, out.getvalue()

    def test_npz_round_trip(self):
        path = os.path.join(self.tmp.name, "rec.npz")
        save_capture(path, self.t, self.xyz, {"chip": "adxl345"})
        t, xyz, meta = load_capture(path)
        np.testing.assert_allclose(t, self.t)
        np.testing.assert_allclose(xyz, self.xyz)
        self.assertEqual(meta["chip"], "adxl345")

    def test_replay_of_a_recording(self):
        path = os.path.join(self.tmp.name, "rec.npz")
        save_capture(path, self.t, self.xyz, {})
        code, out = self.replay(path)
        self.assertEqual(code, 0)
        self.assertIn("2 pluck(s)", out)
        freqs = [float(m) for m in re.findall(r"([\d.]+) Hz  concentration", out)]
        self.assertAlmostEqual(freqs[0], 108.4, delta=0.3)
        self.assertAlmostEqual(freqs[1], 109.6, delta=0.3)

    def test_replay_reads_klipper_raw_csv(self):
        # The layout Klipper writes for ACCELEROMETER_MEASURE.
        path = os.path.join(self.tmp.name, "adxl345-test.csv")
        with open(path, "w") as f:
            f.write("#time,accel_x,accel_y,accel_z\n")
            for ti, row in zip(self.t, self.xyz):
                f.write("%.6f,%.6f,%.6f,%.6f\n" % (ti, row[0], row[1], row[2]))
        code, out = self.replay(path, "--band", "80-150", "--windows")
        self.assertEqual(code, 0)
        self.assertIn("2 pluck(s)", out)
        self.assertIn("rejected for", out)

    def test_replay_with_changed_thresholds(self):
        path = os.path.join(self.tmp.name, "rec.npz")
        save_capture(path, self.t, self.xyz, {})
        code, out = self.replay(path, "--set", "min_concentration=0.99")
        self.assertEqual(code, 0)
        self.assertIn("0 pluck(s)", out)
        # A band that excludes the plucks finds nothing either.
        code, out = self.replay(path, "--band", "150-220")
        self.assertIn("0 pluck(s)", out)


if __name__ == "__main__":
    unittest.main()
