# SPDX-License-Identifier: GPL-3.0-or-later
"""Detector tests on SYNTHETIC signals (see belt_tuner/synth.py).

These check the algorithm's logic and numerical behaviour.  They say nothing
about how a real belt, frame or accelerometer behaves.
"""
import os
import sys
import unittest

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from belt_tuner import dsp, synth  # noqa: E402

FS = 3187.3  # deliberately off the nominal 3200 Hz, like a real ADXL345


def run(scene, duration, cfg=None, fs=FS):
    t, xyz = synth.render_scene(scene, duration, fs)
    return dsp.run_offline(t, xyz, cfg)


class NoiseOnly(unittest.TestCase):
    def test_no_plucks_in_sensor_noise(self):
        analyses, plucks = run(synth.Scene(seed=11), 90)
        self.assertEqual(plucks, [])
        listening = [a for a in analyses if a.state != "calibrating"]
        self.assertGreater(len(listening), 400)
        self.assertFalse(any(a.valid for a in listening))

    def test_calibration_takes_about_two_seconds(self):
        analyses, _ = run(synth.Scene(seed=2), 6)
        first = next(a for a in analyses if a.state != "calibrating")
        self.assertLess(first.t, 3.0)


class Accuracy(unittest.TestCase):
    # The consecutive readings logged on the test printer while tightening.
    SEQUENCE = [103.3, 104.5, 105.6, 106.8, 107.6, 108.4, 109.2, 109.6,
                109.9, 110.3, 110.7]

    def test_tracks_a_tightening_belt(self):
        scene = synth.Scene(seed=4)
        for i, f in enumerate(self.SEQUENCE):
            scene.pluck(4.0 + 2.5 * i + 0.037 * i, f, amp=700)
        _, plucks = run(scene, 4.0 + 2.5 * len(self.SEQUENCE) + 2)
        self.assertEqual(len(plucks), len(self.SEQUENCE))
        for p, f in zip(plucks, self.SEQUENCE):
            self.assertAlmostEqual(p.freq, f, delta=0.3)
            self.assertTrue(p.final)

    def test_sample_rate_comes_from_timestamps(self):
        # If the rate were assumed to be 3200 Hz the reading would be 2 % off.
        for fs in (3136.0, 3264.0):
            scene = synth.Scene(seed=7)
            scene.pluck(4.0, 110.0, amp=1000)
            _, plucks = run(scene, 7, fs=fs)
            self.assertEqual(len(plucks), 1)
            self.assertAlmostEqual(plucks[0].freq, 110.0, delta=0.25)

    def test_whole_coarse_range(self):
        freqs = [62.0, 77.9, 96.4, 131.7, 177.6, 216.0]
        scene = synth.Scene(seed=9)
        for i, f in enumerate(freqs):
            scene.pluck(4.0 + 2.5 * i, f, amp=900)
        _, plucks = run(scene, 4.0 + 2.5 * len(freqs) + 2)
        self.assertEqual(len(plucks), len(freqs))
        for p, f in zip(plucks, freqs):
            self.assertAlmostEqual(p.freq, f, delta=0.4)


class WeakPlucks(unittest.TestCase):
    def test_validated_concentration_regime(self):
        """Plucks scoring 26-43 % (as on the printer) must still be found."""
        scene = synth.Scene(seed=5)
        times = [4.0 + 3.0 * i + 0.013 * (i % 7) for i in range(30)]
        for tt in times:
            scene.pluck(tt, 110.0, amp=270)
        _, plucks = run(scene, times[-1] + 3)
        self.assertGreaterEqual(len(plucks), 27)
        conc = [p.concentration for p in plucks]
        self.assertGreater(min(conc), 0.25)
        self.assertLess(float(np.median(conc)), 0.45)
        err = [abs(p.freq - 110.0) for p in plucks]
        self.assertLess(max(err), 0.6)

    def test_too_weak_is_ignored_not_misread(self):
        scene = synth.Scene(seed=5)
        for i in range(10):
            scene.pluck(4.0 + 3.0 * i, 110.0, amp=90)
        _, plucks = run(scene, 36)
        self.assertEqual(plucks, [])


class IndependentPlucks(unittest.TestCase):
    def test_one_pluck_gives_one_measurement(self):
        for tau in (0.08, 0.15, 0.3, 0.6):
            scene = synth.Scene(seed=3)
            scene.pluck(4.0, 108.0, amp=2500, tau=tau)
            analyses, plucks = run(scene, 12)
            self.assertEqual(len(plucks), 1, "tau=%s" % tau)
            self.assertAlmostEqual(plucks[0].freq, 108.0, delta=0.3)
            # Several overlapping windows saw it, but only one result came out.
            self.assertEqual(sum(a.pluck is not None for a in analyses), 1)

    def test_replucking_one_second_later_is_a_new_measurement(self):
        scene = synth.Scene(seed=3)
        scene.pluck(4.0, 105.0, amp=900)
        scene.pluck(5.0, 108.0, amp=900)
        scene.pluck(6.0, 108.0, amp=900)
        _, plucks = run(scene, 10)
        self.assertEqual(len(plucks), 3)
        self.assertAlmostEqual(plucks[0].freq, 105.0, delta=0.4)
        self.assertAlmostEqual(plucks[1].freq, 108.0, delta=0.4)
        self.assertAlmostEqual(plucks[2].freq, 108.0, delta=0.4)

    def test_result_arrives_within_about_a_second(self):
        scene = synth.Scene(seed=3)
        scene.pluck(4.0, 110.0, amp=900)
        analyses, plucks = run(scene, 8)
        self.assertEqual(len(plucks), 1)
        first_seen = next(a.t for a in analyses if a.provisional is not None)
        final = next(a.t for a in analyses if a.pluck is not None)
        self.assertLess(first_seen - 4.0, 0.7)
        self.assertLess(final - 4.0, 1.5)


class Rejection(unittest.TestCase):
    def test_knocks_are_not_plucks(self):
        scene = synth.Scene(seed=8)
        for i in range(12):
            scene.knock(4.0 + 2.0 * i, amp=1500 + 400 * i)
        analyses, plucks = run(scene, 30)
        self.assertEqual(plucks, [])
        rejected = [a for a in analyses if a.state == "rejected"]
        self.assertTrue(rejected)
        self.assertTrue(any("concentration" in a.reasons for a in rejected))

    def test_steady_tone_is_absorbed_into_the_background(self):
        scene = synth.Scene(seed=6)
        scene.tone(96.0, amp=220, t_start=6.0)       # a fan spins up
        scene.pluck(20.0, 110.0, amp=900)
        scene.pluck(23.0, 110.5, amp=900)
        analyses, plucks = run(scene, 27)
        self.assertEqual([round(p.freq) for p in plucks], [110, 110])
        self.assertTrue(any(a.state == "sustained" for a in analyses))
        # Once absorbed, the tone no longer shows up as a detection.
        late = [a for a in analyses if 12.0 < a.t < 19.5]
        self.assertFalse(any(a.valid for a in late))

    def test_tone_present_from_the_start_never_reported(self):
        scene = synth.Scene(seed=6)
        scene.tone(96.0, amp=220)
        scene.pluck(8.0, 110.0, amp=900)
        analyses, plucks = run(scene, 12)
        self.assertEqual(len(plucks), 1)
        self.assertAlmostEqual(plucks[0].freq, 110.0, delta=0.4)

    def test_out_of_band_pluck(self):
        fine = dsp.DetectorConfig(band_lo=90.0, band_hi=130.0)
        for f in (77.9, 177.6):
            scene = synth.Scene(seed=10)
            scene.pluck(4.0, f, amp=900, harmonic=0.0)
            _, plucks = run(scene, 8, cfg=fine)
            self.assertEqual(plucks, [], "f=%s" % f)
            scene = synth.Scene(seed=10)
            scene.pluck(4.0, f, amp=900, harmonic=0.0)
            _, plucks = run(scene, 8)       # coarse band finds it
            self.assertEqual(len(plucks), 1)
            self.assertAlmostEqual(plucks[0].freq, f, delta=0.4)

    def test_peak_just_outside_the_band_is_not_reported_at_the_edge(self):
        medium = dsp.DetectorConfig(band_lo=80.0, band_hi=150.0)
        scene = synth.Scene(seed=10)
        scene.pluck(4.0, 78.2, amp=1500, harmonic=0.0)
        analyses, plucks = run(scene, 8, cfg=medium)
        self.assertEqual(plucks, [])
        self.assertTrue(any("band_edge" in a.reasons for a in analyses))

    def test_require_onset_option(self):
        cfg = dsp.DetectorConfig(require_onset=True)
        scene = synth.Scene(seed=3)
        scene.pluck(4.0, 110.0, amp=900)
        _, plucks = run(scene, 8, cfg=cfg)
        self.assertEqual(len(plucks), 1)
        self.assertTrue(plucks[0].onset)


class Robustness(unittest.TestCase):
    def test_disturbance_during_calibration_restarts_it(self):
        scene = synth.Scene(seed=12)
        scene.pluck(1.2, 110.0, amp=3000)             # hands on too early
        scene.pluck(9.0, 107.0, amp=900)
        analyses, plucks = run(scene, 13)
        first = next(a for a in analyses if a.state != "calibrating")
        self.assertGreater(first.t, 2.6)              # later than undisturbed
        self.assertEqual(len(plucks), 1)
        self.assertAlmostEqual(plucks[0].freq, 107.0, delta=0.4)

    def test_calibration_cannot_be_held_up_for_ever(self):
        # Something taps the frame every second from the very start.
        scene = synth.Scene(seed=31)
        for i in range(14):
            scene.knock(0.4 + 1.0 * i, amp=1500)
        scene.pluck(24.0, 108.0, amp=900)
        analyses, plucks = run(scene, 28)
        first = next(a for a in analyses if a.state != "calibrating")
        self.assertLess(first.t, 12.0)
        self.assertEqual(len(plucks), 1)
        self.assertAlmostEqual(plucks[0].freq, 108.0, delta=0.4)

    def test_recovers_after_lost_samples(self):
        scene = synth.Scene(seed=13)
        scene.pluck(8.0, 109.0, amp=900)
        t, xyz = synth.render_scene(scene, 12, FS)
        keep = (t < 5.0) | (t > 5.4)                  # 0.4 s of data missing
        det = dsp.Detector()
        step = 320
        tk, xk = t[keep], xyz[keep]
        for i in range(0, tk.size, step):
            det.feed(tk[i:i + step], xk[i:i + step])
        self.assertEqual(det.gaps, 1)
        self.assertEqual(len(det.plucks), 1)
        self.assertAlmostEqual(det.plucks[0].freq, 109.0, delta=0.4)

    def test_manual_recalibration(self):
        scene = synth.Scene(seed=14)
        scene.pluck(9.0, 111.0, amp=900)
        t, xyz = synth.render_scene(scene, 13, FS)
        det = dsp.Detector()
        half = int(5.0 * FS)
        det.feed(t[:half], xyz[:half])
        self.assertTrue(det.calibrated)
        det.recalibrate()
        self.assertFalse(det.calibrated)
        det.feed(t[half:], xyz[half:])
        self.assertTrue(det.calibrated)
        self.assertEqual(len(det.plucks), 1)

    def test_batch_size_does_not_matter(self):
        scene = synth.Scene(seed=15)
        scene.pluck(4.0, 110.0, amp=900)
        t, xyz = synth.render_scene(scene, 8, FS)
        results = []
        for step in (37, 320, 5000):
            det = dsp.Detector()
            for i in range(0, t.size, step):
                det.feed(t[i:i + step], xyz[i:i + step])
            results.append([round(p.freq, 3) for p in det.plucks])
        self.assertEqual(results[0], results[1])
        self.assertEqual(results[1], results[2])
        self.assertEqual(len(results[0]), 1)

    def test_axis_selection_and_share(self):
        scene = synth.Scene(seed=16)
        scene.pluck(4.0, 110.0, amp=1200, gains=(0.0, 1.0, 0.0), attack=0.0)
        analyses, plucks = run(scene, 8, cfg=dsp.DetectorConfig(axes="y"))
        self.assertEqual(len(plucks), 1)
        best = max((a for a in analyses if a.valid), key=lambda a: a.peak_db)
        self.assertGreater(best.axis_share[1], 0.95)
        scene = synth.Scene(seed=16)
        scene.pluck(4.0, 110.0, amp=1200, gains=(0.0, 1.0, 0.0), attack=0.0)
        _, plucks = run(scene, 8, cfg=dsp.DetectorConfig(axes="xz"))
        self.assertEqual(plucks, [])

    def test_bad_config_is_refused(self):
        for kw in ({"nfft": 1000}, {"band_lo": 200.0, "band_hi": 100.0},
                   {"axes": "xq"}, {"min_concentration": 1.5},
                   {"window_s": 0.8, "buffer_s": 1.0}):
            with self.assertRaises(ValueError):
                dsp.Detector(dsp.DetectorConfig(**kw))


class Display(unittest.TestCase):
    def test_display_spectrum(self):
        scene = synth.Scene(seed=17)
        scene.pluck(4.0, 110.0, amp=1500)
        t, xyz = synth.render_scene(scene, 4.5, FS)
        det = dsp.Detector()
        det.feed(t, xyz)
        freqs, power = det.spectrum
        d = dsp.display_spectrum(freqs, power, det.noise, 20.0, 300.0)
        self.assertEqual(len(d["db"]), len(d["noise_db"]))
        self.assertGreater(len(d["db"]), 200)
        peak_f = d["f0"] + d["df"] * int(np.argmax(d["db"]))
        self.assertAlmostEqual(peak_f, 110.0, delta=1.5)


if __name__ == "__main__":
    unittest.main()
