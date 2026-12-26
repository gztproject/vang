# SPDX-License-Identifier: GPL-3.0-or-later
"""Service tests against the built-in Klipper SIMULATOR (no hardware)."""
import asyncio
import json
import os
import sys
import tempfile
import unittest
import urllib.error
import urllib.request

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from belt_tuner.config import Config  # noqa: E402
from belt_tuner.httpd import HttpServer  # noqa: E402
from belt_tuner.klippy import KlippyConnection, KlippyError  # noqa: E402
from belt_tuner.simulator import SimPrinter  # noqa: E402
from belt_tuner.store import Store  # noqa: E402
from belt_tuner.tuner import Tuner, TunerError  # noqa: E402


async def wait_for(predicate, timeout=12.0, what="condition"):
    end = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < end:
        if predicate():
            return
        await asyncio.sleep(0.05)
    raise AssertionError("timed out waiting for %s" % what)


class Base(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = self.tmp.name
        self.cfg = Config()
        self.cfg.socket = os.path.join(d, "klippy.sock")
        self.cfg.data_dir = os.path.join(d, "data")
        self.cfg.host = "127.0.0.1"
        self.cfg.port = 0
        self.sim = SimPrinter(self.cfg.socket, time_scale=40.0)
        await self.sim.start()
        self.store = Store(os.path.join(self.cfg.data_dir, "state.json"))
        self.tuner = Tuner(self.cfg, self.store)
        await self.tuner.start()

    async def asyncTearDown(self):
        await self.tuner.close()
        await self.sim.stop()
        self.tmp.cleanup()

    async def listening(self):
        await self.tuner.session_start()
        await wait_for(lambda: self.tuner.state()["session"]["state"] == "listening",
                       what="listening state")


class KlippyClient(Base):
    async def test_request_error_and_stream_stop_on_close(self):
        conn = KlippyConnection(self.cfg.socket)
        info = await conn.connect()
        self.assertEqual(info["state"], "ready")
        with self.assertRaises(KlippyError):
            await conn.request("adxl345/dump_adxl345", {"sensor": "nope"})
        got = []
        conn.on("k", lambda p: got.append(len(p["data"])))
        res = await conn.request("adxl345/dump_adxl345", {
            "sensor": "adxl345", "response_template": {"key": "k"}})
        self.assertEqual(res["header"][0], "time")
        await wait_for(lambda: sum(got) > 600, what="samples")
        self.assertEqual(self.sim.active_streams, 1)
        await conn.close()
        # Closing the socket is the only way to stop the dump in Klipper.
        await wait_for(lambda: self.sim.active_streams == 0, what="stream stop")


class Session(Base):
    async def test_no_stream_until_session_and_none_after(self):
        await self.tuner.refresh()
        self.assertEqual(self.sim.stream_starts, 0)
        self.assertEqual(self.tuner.state()["klipper"]["chip"], "adxl345")
        await self.listening()
        self.assertEqual(self.sim.active_streams, 1)
        await self.tuner.session_stop("")
        await wait_for(lambda: self.sim.active_streams == 0, what="stream stop")
        self.assertEqual(self.tuner.state()["session"]["state"], "idle")

    async def test_pluck_is_measured_once_and_held(self):
        await self.listening()
        self.tuner.select(belt="a", mode="medium", stage=2)
        self.sim.pluck(108.4, amp=900)
        await wait_for(lambda: self.tuner.state()["last"] is not None, what="pluck")
        await asyncio.sleep(1.5)
        st = self.tuner.state()
        self.assertAlmostEqual(st["last"]["freq"], 108.4, delta=0.4)
        self.assertEqual(st["last"]["status"], "low")
        self.assertAlmostEqual(st["last"]["dev"], -1.6, delta=0.4)
        a = next(b for b in st["belts"] if b["id"] == "a")
        self.assertEqual(len(a["plucks"]), 1)          # one pluck, one reading
        self.assertAlmostEqual(a["median"], 108.4, delta=0.4)
        # The pluck's spectrum is kept for display after the belt is quiet.
        held = st["held"]
        self.assertEqual(held["id"], st["last"]["id"])
        peak_hz = held["f0"] + held["df"] * max(
            range(len(held["db"])), key=held["db"].__getitem__)
        self.assertAlmostEqual(peak_hz, 108.4, delta=1.0)
        live = self.tuner.frame()["spectrum"]["db"]
        self.assertGreater(max(held["db"]), max(live) + 10)   # live has decayed
        self.tuner.clear_plucks()
        self.assertIsNone(self.tuner.state()["held"])

    async def test_pluck_outside_the_search_range_is_explained(self):
        await self.listening()
        self.tuner.select(belt="a", mode="medium", stage=2)      # 80-150 Hz
        self.assertIsNone(self.tuner.state()["outside"])
        self.sim.pluck(177.6, amp=900)            # some other span of the belt
        await wait_for(lambda: self.tuner.state()["outside"] is not None,
                       what="out-of-range hint")
        st = self.tuner.state()
        self.assertAlmostEqual(st["outside"]["freq"], 177.6, delta=1.5)
        self.assertEqual(st["outside"]["band"], [80.0, 150.0])
        self.assertIsNone(st["last"])                         # not counted
        await asyncio.sleep(1.2)
        # A knock on the frame is broadband: no hint, it is just ignored.
        self.tuner._outside = None
        self.sim.knock(amp=4000)
        await asyncio.sleep(1.5)
        self.assertIsNone(self.tuner.state()["outside"])
        self.assertIsNone(self.tuner.state()["last"])
        self.sim.pluck(109.0, amp=900)            # a proper pluck clears it
        await wait_for(lambda: self.tuner.state()["last"] is not None, what="pluck")
        self.assertIsNone(self.tuner.state()["outside"])
        # In the coarse range the same sound is simply measured.
        self.tuner.select(mode="coarse")
        await asyncio.sleep(1.2)
        n = len(self.tuner._log)
        self.sim.pluck(177.6, amp=900)
        await wait_for(lambda: len(self.tuner._log) > n, what="coarse pluck")
        self.assertAlmostEqual(self.tuner.state()["last"]["freq"], 177.6, delta=0.5)
        self.assertIsNone(self.tuner.state()["outside"])

    async def test_klipper_state_is_unknown_until_asked(self):
        self.assertEqual(self.tuner.state()["klipper"]["state"], "connecting")
        queue = self.tuner.subscribe()            # a screen opens
        await wait_for(lambda: self.tuner.state()["klipper"]["connected"],
                       timeout=0.6, what="prompt first look at Klipper")
        self.assertEqual(self.tuner.state()["klipper"]["state"], "ready")
        self.tuner.unsubscribe(queue)

    async def test_last_three_median_save_and_compare(self):
        await self.listening()
        self.tuner.select(belt="a", stage=2)
        for f in (109.0, 110.0, 110.4, 110.2):
            n = len(self.tuner._log)
            self.sim.pluck(f, amp=900)
            await wait_for(lambda: len(self.tuner._log) > n, what="pluck %s" % f)
            await asyncio.sleep(0.9)
        a = next(b for b in self.tuner.state()["belts"] if b["id"] == "a")
        self.assertEqual(len(a["plucks"]), 3)          # only the last three
        self.assertAlmostEqual(a["median"], 110.2, delta=0.4)
        self.tuner.save_measurement("a")
        self.tuner.select(belt="b")
        n = len(self.tuner._log)
        self.sim.pluck(107.0, amp=900)
        await wait_for(lambda: len(self.tuner._log) > n, what="pluck b")
        self.tuner.save_measurement("b")
        belts = {b["id"]: b for b in self.tuner.state()["belts"]}
        sa, sb = belts["a"]["saved"], belts["b"]["saved"]
        self.assertEqual(sa["status"], "ok")
        self.assertEqual(sb["status"], "low")
        self.assertGreater(sa["vs_group"], 0)
        self.assertLess(sb["vs_group"], 0)
        # ideal-string tension: 4 * 0.0084 kg/m * (0.15 m)^2 * f^2
        self.assertAlmostEqual(sa["tension_n"], 4 * 0.0084 * 0.0225 * sa["freq"] ** 2,
                               delta=0.02)
        # persisted
        again = Store(self.store.path)
        self.assertIn("saved", again.data["belts"]["a"])

    async def test_staged_targets(self):
        st = self.tuner.state()
        a = next(b for b in st["belts"] if b["id"] == "a")
        self.assertEqual(a["stages"], [100.0, 105.0, 110.0])
        self.tuner.select(belt="a", stage=0)
        self.assertEqual(self.tuner.state()["target"], 100.0)
        await self.listening()
        self.sim.pluck(100.3, amp=900)
        await wait_for(lambda: self.tuner.state()["last"] is not None, what="pluck")
        self.assertEqual(self.tuner.state()["last"]["status"], "ok")
        self.tuner.select(stage=1)                      # next stage: 105 Hz
        st = self.tuner.state()
        self.assertEqual(st["target"], 105.0)
        self.assertIsNone(st["last"])                   # stale readings dropped
        z = next(b for b in st["belts"] if b["id"] == "z0")
        self.assertEqual(z["stages"], [130.0, 135.0, 140.0])

    async def test_span_scales_target_and_band(self):
        self.tuner.select(belt="a", mode="fine", stage=2)
        self.assertEqual(self.tuner.state()["band"], [90.0, 130.0])
        self.tuner.set_belt("a", span=165.0)           # longer span, lower pitch
        st = self.tuner.state()
        self.assertAlmostEqual(st["target"], 100.0, delta=0.01)
        self.assertAlmostEqual(st["band"][0], 81.8, delta=0.1)
        self.tuner.set_belt("a", reset=True)
        self.assertEqual(self.tuner.state()["target"], 110.0)
        self.tuner.select(belt="z0", mode="coarse")
        self.assertEqual(self.tuner.state()["band"], [80.0, 250.0])

    async def test_print_start_stops_the_session(self):
        await self.listening()
        self.sim.print_state = "printing"
        await wait_for(lambda: not self.tuner.session_active, what="auto stop")
        await wait_for(lambda: self.sim.active_streams == 0, what="stream stop")
        self.assertIn("print", self.tuner.state()["session"]["reason"].lower())
        with self.assertRaises(TunerError):
            await self.tuner.session_start()

    async def test_listening_stands_by_while_the_printer_is_busy(self):
        # Someone jogs the printer or runs a resonance test from elsewhere.
        await self.listening()
        other = KlippyConnection(self.cfg.socket)
        await other.connect()
        try:
            await other.request("gcode/script", {"script": "G28"}, 30.0)
            move = asyncio.ensure_future(other.request(
                "gcode/script", {"script": "G0 X300 Y300 F150"}, 60.0))
            await wait_for(lambda: self.tuner.state()["session"]["state"] == "paused",
                           what="pause while busy")
            self.sim.pluck(109.0, amp=900)            # must not be counted
            await move
        finally:
            await other.close()
        await wait_for(lambda: self.tuner.state()["session"]["state"] == "listening",
                       timeout=20, what="listening again")
        self.assertIsNone(self.tuner.state()["last"])
        self.assertEqual(self.sim.active_streams, 1)
        self.sim.pluck(108.0, amp=900)
        await wait_for(lambda: self.tuner.state()["last"] is not None, what="pluck")
        self.assertAlmostEqual(self.tuner.state()["last"]["freq"], 108.0, delta=0.4)

    async def test_no_client_stops_the_session(self):
        self.cfg.client_timeout = 1.5
        await self.tuner.session_start()
        await wait_for(lambda: self.sim.active_streams == 1, what="stream")
        await wait_for(lambda: not self.tuner.session_active, timeout=8,
                       what="client watchdog")
        await wait_for(lambda: self.sim.active_streams == 0, what="stream stop")
        self.assertIn("no screen or browser",
                      self.tuner.state()["session"]["reason"])

    async def test_klipper_restart_is_survived(self):
        await self.listening()
        await self.sim.restart(downtime=1.0)
        await wait_for(lambda: self.tuner.state()["session"]["state"] == "reconnecting",
                       what="reconnecting")
        await wait_for(lambda: self.tuner.state()["session"]["state"] == "listening",
                       timeout=20, what="listening again")
        self.sim.pluck(109.0, amp=900)
        await wait_for(lambda: self.tuner.state()["last"] is not None, what="pluck")

    async def test_accelerometer_fault_is_reported_not_retried(self):
        self.sim.fail_stream = "Invalid adxl345 id (got 0 vs e5)"
        await self.tuner.session_start()
        await wait_for(lambda: not self.tuner.session_active, what="give up")
        self.assertIn("Invalid adxl345 id", self.tuner.state()["session"]["error"])

    async def test_klipper_down(self):
        await self.sim.stop()
        with self.assertRaises(TunerError):
            await self.tuner.session_start()
        self.assertFalse(self.tuner.state()["klipper"]["connected"])


class Motion(Base):
    async def run_action(self, name, **kw):
        steps = await self.tuner.request_action(name, confirm=True, **kw)
        await wait_for(lambda: self.tuner.state()["action"]["name"] is None,
                       timeout=20, what="action %s" % name)
        return steps

    async def test_nothing_moves_without_confirmation(self):
        with self.assertRaises(TunerError):
            await self.tuner.request_action("home")
        self.assertEqual(self.sim.gcode_log, [])
        await self.tuner.session_start()
        await asyncio.sleep(0.5)
        self.assertEqual(self.sim.gcode_log, [])        # opening never moves

    async def test_park_needs_position_and_homing(self):
        with self.assertRaises(TunerError):
            await self.tuner.request_action("park", confirm=True)
        await self.tuner.refresh()
        self.tuner.set_park("ab", 175, 100)
        with self.assertRaises(TunerError):             # not homed yet
            await self.tuner.request_action("park", confirm=True)
        with self.assertRaises(TunerError):             # outside the bed
            self.tuner.set_park("ab", 999, 100)
        self.assertEqual(self.sim.gcode_log, [])

    async def test_cycle_homes_settles_parks_and_turns_motors_off(self):
        await self.tuner.refresh()
        self.tuner.set_park("ab", 175, 100)
        self.tuner.select(belt="a")
        steps = await self.run_action("cycle")
        self.assertEqual(steps, ["homing", "settling", "parking", "motors_off"])
        self.assertIsNone(self.tuner.state()["action"]["error"])
        log = self.sim.gcode_log
        self.assertEqual(log[0], "G28")
        self.assertEqual(log[-1], "M84")
        self.assertIn("G0 X175.000 Y100.000 F6000", log)
        self.assertEqual(self.sim.position[:2], [175.0, 100.0])
        self.assertFalse(self.sim.motors)
        diag = [l for l in log if l.startswith("G0 X") and "F9000" in l]
        self.assertEqual(len(diag), 10)                 # two passes of 5 points
        # Park position is remembered for the next session.
        self.assertEqual(Store(self.store.path).data["park"]["ab"],
                         {"x": 175.0, "y": 100.0, "z": None})

    async def test_z_belts_keep_motors_on_by_default(self):
        await self.tuner.refresh()
        self.tuner.set_park("z", 175, 175, 150)
        self.tuner.select(belt="z0")
        steps = await self.run_action("cycle")
        self.assertEqual(steps, ["homing", "settling", "parking"])
        self.assertTrue(self.sim.motors)
        self.assertEqual(self.sim.position[2], 150.0)

    async def test_use_current_position(self):
        await self.run_action("home")
        self.tuner.set_park("ab", use_current=True)
        self.assertEqual(self.tuner.park("ab"), {"x": 175.0, "y": 350.0, "z": 10.0})

    async def test_refused_while_printing_or_disabled(self):
        self.sim.print_state = "printing"
        with self.assertRaises(TunerError):
            await self.tuner.request_action("home", confirm=True)
        self.sim.print_state = "standby"
        self.cfg.allow_motion = False
        with self.assertRaises(TunerError):
            await self.tuner.request_action("home", confirm=True)
        self.assertEqual(self.sim.gcode_log, [])

    async def test_motion_pauses_listening_and_recalibrates(self):
        await self.tuner.refresh()
        self.tuner.set_park("ab", 175, 100)
        self.sim.time_scale = 3.0
        await self.listening()
        self.sim.pluck(109.0, amp=900)
        await wait_for(lambda: self.tuner.state()["last"] is not None, what="pluck")
        seen = set()
        q = self.tuner.subscribe()
        await self.tuner.request_action("cycle", confirm=True)
        await wait_for(lambda: self.tuner.state()["action"]["name"] is None,
                       timeout=30, what="cycle")
        await wait_for(lambda: self.tuner.state()["session"]["state"] == "listening",
                       timeout=15, what="listening again")
        while not q.empty():
            ev, data = q.get_nowait()
            if ev == "state":
                seen.add(data["session"]["state"])
        self.assertIn("paused", seen)
        self.assertIn("calibrating", seen)
        st = self.tuner.state()
        self.assertIsNone(st["last"])                   # old reading discarded
        self.assertEqual(self.tuner._log.__len__(), 1)  # shaking made no plucks
        self.sim.pluck(105.0, amp=900)
        await wait_for(lambda: self.tuner.state()["last"] is not None, what="pluck")


class Http(Base):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.http = HttpServer(self.tuner, "127.0.0.1", 0)
        await self.http.start()
        self.url = "http://127.0.0.1:%d" % self.http.port

    async def asyncTearDown(self):
        await self.http.stop()
        await super().asyncTearDown()

    async def call(self, path, body=None, headers=None):
        def do():
            data = None if body is None else json.dumps(body).encode()
            hdrs = {"Content-Type": "application/json"} if body is not None else {}
            hdrs.update(headers or {})
            req = urllib.request.Request(self.url + path, data=data, headers=hdrs)
            try:
                with urllib.request.urlopen(req, timeout=10) as r:
                    return r.status, r.read(), dict(r.headers)
            except urllib.error.HTTPError as e:
                return e.code, e.read(), dict(e.headers)
        return await asyncio.get_running_loop().run_in_executor(None, do)

    async def test_page_and_state(self):
        status, body, headers = await self.call("/")
        self.assertEqual(status, 200)
        self.assertIn("text/html", headers["Content-Type"])
        status, body, _ = await self.call("/api/state")
        self.assertEqual(json.loads(body)["selected"], "a")
        status, _, _ = await self.call("/api/nope")
        self.assertEqual(status, 404)

    async def test_no_path_traversal(self):
        for path in ("/../config.py", "/%2e%2e/config.py", "/..%2f__init__.py"):
            status, body, _ = await self.call(path)
            self.assertEqual(status, 404, path)

    async def test_cross_site_posts_are_refused(self):
        status, _, _ = await self.call("/api/select", {"mode": "fine"},
                                       {"Origin": "http://evil.example"})
        self.assertEqual(status, 403)
        status, _, _ = await self.call("/api/select", {"mode": "fine"},
                                       {"Content-Type": "text/plain"})
        self.assertEqual(status, 400)
        self.assertEqual(self.tuner.state()["mode"], "medium")
        same = {"Origin": self.url}
        status, _, _ = await self.call("/api/select", {"mode": "fine"}, same)
        self.assertEqual(status, 200)
        self.assertEqual(self.tuner.state()["mode"], "fine")

    async def test_errors_are_readable(self):
        status, body, _ = await self.call("/api/printer", {"action": "home"})
        self.assertEqual(status, 409)
        self.assertIn("confirmed", json.loads(body)["error"])
        status, body, _ = await self.call("/api/belt", {"belt": "a", "save": True})
        self.assertEqual(status, 409)

    async def test_session_events_and_capture(self):
        status, _, _ = await self.call("/api/session", {"action": "start"})
        self.assertEqual(status, 200)
        reader, writer = await asyncio.open_connection("127.0.0.1", self.http.port)
        writer.write(b"GET /api/events HTTP/1.1\r\nHost: x\r\n\r\n")
        await writer.drain()
        events = set()
        buf = b""
        plucked = False
        end = asyncio.get_running_loop().time() + 15
        while asyncio.get_running_loop().time() < end:
            buf += await asyncio.wait_for(reader.read(65536), 5)
            for block in buf.split(b"\n\n")[:-1]:
                if block.startswith(b"event: "):
                    name, data = block.decode().split("\n", 1)
                    events.add(name[7:])
                    payload = json.loads(data[6:])
                    if name[7:] == "frame" and payload.get("state") == "listening" \
                            and not plucked:
                        plucked = True
                        self.assertGreater(len(payload["spectrum"]["db"]), 200)
                        self.sim.pluck(111.0, amp=900)
                    if name[7:] == "state" and payload.get("last"):
                        events.add("pluck")
            buf = buf.split(b"\n\n")[-1]
            if "pluck" in events:
                break
        writer.close()
        self.assertTrue({"state", "frame", "pluck"} <= events, events)
        status, _, _ = await self.call("/api/capture", {"seconds": 1})
        self.assertEqual(status, 200)
        await wait_for(lambda: self.tuner.captures(), what="capture file")
        name = self.tuner.captures()[0]["name"]
        # Old recordings are cleared out; other files in the folder are not.
        cdir = self.tuner._capture_dir()
        for i in range(40):
            open(os.path.join(cdir, "capture-20200101-0000%02d-a.npz" % i), "w").close()
        open(os.path.join(cdir, "my-notes.txt"), "w").close()
        self.tuner._prune_captures()
        left = sorted(os.listdir(cdir))
        self.assertEqual(len([n for n in left if n.endswith(".npz")]), 30)
        self.assertIn(name, left)                   # the newest survives
        self.assertIn("my-notes.txt", left)
        self.assertNotIn("capture-20200101-000000-a.npz", left)
        status, body, _ = await self.call("/api/captures/" + name)
        self.assertEqual(status, 200)
        self.assertEqual(body[:2], b"PK")
        status, body, _ = await self.call("/api/diagnostics")
        diag = json.loads(body)
        self.assertTrue(diag["windows"])
        self.assertEqual(diag["detector"]["min_concentration"], 0.25)

    async def test_detector_overrides(self):
        status, _, _ = await self.call("/api/detector",
                                       {"values": {"min_concentration": 0.3}})
        self.assertEqual(status, 200)
        self.assertEqual(self.tuner.detector.cfg.min_concentration, 0.3)
        status, body, _ = await self.call("/api/detector",
                                          {"values": {"nfft": 1000}})
        self.assertEqual(status, 409)
        status, _, _ = await self.call("/api/detector", {"reset": True})
        self.assertEqual(self.tuner.detector.cfg.min_concentration, 0.25)


if __name__ == "__main__":
    unittest.main()
