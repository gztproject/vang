# SPDX-License-Identifier: GPL-3.0-or-later
"""A stand-in for Klipper's API socket, for development and tests.

It speaks just enough of the protocol for the belt tuner: ``info``,
``objects/list``, ``objects/query``, ``gcode/script`` and the ADXL345 dump
endpoint, which streams a synthetic signal (see ``synth.py``).

Nothing here models a real printer's mechanics.  It exists so the service,
the web page and the KlipperScreen panel can be exercised without hardware.

Extra G-code understood by the simulator only::

    SIM_PLUCK FREQ=108.5 [AMP=600] [TAU=0.15] [DELAY=0]
    SIM_KNOCK [AMP=3000]
    SIM_TONE FREQ=96 [AMP=200]     ; add a steady tone
    SIM_TONE_OFF                   ; remove all steady tones
    SIM_PRINT STATE=printing|paused|standby
"""
from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import re
import time
from typing import Dict, List, Optional, Set

import numpy as np

from . import synth

log = logging.getLogger(__name__)


class SimError(Exception):
    pass


class SimPrinter:
    def __init__(self, socket_path: str, fs: float = 3187.3, seed: int = 1,
                 time_scale: float = 1.0, fan_tone: float = 0.0,
                 fan_off_delay: float = 3.0):
        self.socket_path = socket_path
        self.fs = fs
        self.time_scale = time_scale          # >1 makes moves finish sooner
        self.scene = synth.Scene(seed=seed)
        self.state = "ready"
        self.state_message = "Printer is ready"
        self.print_state = "standby"
        self.homed = ""
        self.position = [0.0, 0.0, 0.0, 0.0]
        self.axis_min = [0.0, 0.0, -5.0, 0.0]
        self.axis_max = [350.0, 350.0, 340.0, 0.0]
        self.home_pos = [175.0, 350.0, 10.0]
        self.absolute = True
        self.motors = False
        self.busy = False
        self.sensor = "adxl345"
        self.gcode_log: List[str] = []
        self.responses: List[str] = []
        self.stream_starts = 0
        self.stream_stops = 0
        self.fail_stream: Optional[str] = None  # error text for next dump request
        # A "controller fan" tone that follows the steppers, as on many
        # printers: on while they are energised, off a little after M84.
        self.fan_tone = fan_tone
        self.fan_off_delay = fan_off_delay
        self._fan: Optional[synth.Tone] = None
        self._epoch = time.monotonic()
        self._server: Optional[asyncio.AbstractServer] = None
        self._conns: Set[asyncio.StreamWriter] = set()
        self._streams: Dict[asyncio.StreamWriter, asyncio.Task] = {}
        self._tasks: Set[asyncio.Task] = set()
        self._gcode_lock = asyncio.Lock()

    # ------------------------------------------------------------------
    @property
    def active_streams(self) -> int:
        return len(self._streams)

    def now(self) -> float:
        """Simulated print time in seconds."""
        return time.monotonic() - self._epoch

    def pluck(self, freq: float, amp: float = 600.0, tau: float = 0.15,
              delay: float = 0.0) -> None:
        self.scene.pluck(self.now() + delay, freq, amp=amp, tau=tau)

    def knock(self, amp: float = 3000.0, delay: float = 0.0) -> None:
        self.scene.knock(self.now() + delay, amp=amp)

    # ------------------------------------------------------------------
    async def start(self) -> None:
        if os.path.exists(self.socket_path):
            os.unlink(self.socket_path)
        self._server = await asyncio.start_unix_server(
            self._handle, path=self.socket_path, limit=1 << 20)

    async def _close_server(self) -> None:
        # Since Python 3.12 wait_closed() waits for open connections too,
        # so the clients have to be dropped first.
        server, self._server = self._server, None
        if server is not None:
            server.close()
        await self.drop_clients()
        if server is not None:
            try:
                await asyncio.wait_for(server.wait_closed(), 2.0)
            except asyncio.TimeoutError:
                pass

    async def stop(self) -> None:
        await self._close_server()
        for task in list(self._tasks):
            task.cancel()
        if os.path.exists(self.socket_path):
            os.unlink(self.socket_path)

    async def drop_clients(self) -> None:
        """Close every client connection, as a Klipper restart would."""
        for task in list(self._streams.values()):
            task.cancel()
        for writer in list(self._conns):
            try:
                writer.close()
            except Exception:
                pass
        await asyncio.sleep(0)

    async def restart(self, downtime: float = 0.5) -> None:
        """Simulate RESTART: socket disappears, then comes back unhomed."""
        await self._close_server()
        if os.path.exists(self.socket_path):
            os.unlink(self.socket_path)
        await asyncio.sleep(downtime)
        self.homed = ""
        self.motors = False
        self.print_state = "standby"
        await self.start()

    # ------------------------------------------------------------------
    async def _handle(self, reader: asyncio.StreamReader,
                      writer: asyncio.StreamWriter) -> None:
        self._conns.add(writer)
        try:
            while True:
                raw = await reader.readuntil(b"\x03")
                try:
                    req = json.loads(raw[:-1])
                except ValueError:
                    continue
                task = asyncio.ensure_future(self._serve(req, writer))
                self._tasks.add(task)
                task.add_done_callback(self._tasks.discard)
        except (asyncio.IncompleteReadError, ConnectionError, OSError,
                asyncio.LimitOverrunError):
            pass
        finally:
            self._conns.discard(writer)
            stream = self._streams.pop(writer, None)
            if stream is not None:
                stream.cancel()
            try:
                writer.close()
            except Exception:
                pass

    @staticmethod
    def _send(writer: asyncio.StreamWriter, obj: dict) -> None:
        if writer.is_closing():
            return
        writer.write(json.dumps(obj, separators=(",", ":")).encode() + b"\x03")

    async def _serve(self, req: dict, writer: asyncio.StreamWriter) -> None:
        rid = req.get("id")
        method = req.get("method", "")
        params = req.get("params") or {}
        try:
            result = await self._call(method, params, writer)
            reply = {"id": rid, "result": result}
        except SimError as e:
            reply = {"id": rid, "error": {"error": "WebRequestError",
                                          "message": str(e)}}
        if rid is not None:
            self._send(writer, reply)
            try:
                await writer.drain()
            except (ConnectionError, OSError):
                pass

    async def _call(self, method: str, params: dict,
                    writer: asyncio.StreamWriter) -> dict:
        if method == "info":
            return {"state": self.state, "state_message": self.state_message,
                    "hostname": "simulator", "software_version": "v0.14.0-sim",
                    "process_id": os.getpid()}
        if method == "objects/list":
            return {"objects": sorted(self._status().keys())}
        if method == "objects/query":
            wanted = params.get("objects") or {}
            status = self._status()
            out = {}
            for name, fields in wanted.items():
                if name not in status:
                    continue
                obj = status[name]
                out[name] = (obj if fields is None
                             else {f: obj[f] for f in fields if f in obj})
            return {"eventtime": self.now(), "status": out}
        if method == "gcode/script":
            if self.state != "ready":
                raise SimError("Printer is not ready")
            async with self._gcode_lock:
                await self._run_script(str(params.get("script", "")))
            return {}
        if method == "adxl345/dump_adxl345":
            if params.get("sensor") != self.sensor:
                raise SimError("The value '%s' is not valid for sensor"
                               % (params.get("sensor"),))
            if self.fail_stream:
                raise SimError(self.fail_stream)
            if self.state != "ready":
                raise SimError("Printer is not ready")
            template = params.get("response_template") or {}
            old = self._streams.pop(writer, None)
            if old is not None:
                old.cancel()
            self._streams[writer] = asyncio.ensure_future(
                self._stream(writer, dict(template)))
            return {"header": ["time", "x_acceleration", "y_acceleration",
                               "z_acceleration"]}
        raise SimError("webhooks: No registered callback for path '%s'" % method)

    def _status(self) -> dict:
        steppers = {n: self.motors for n in
                    ("stepper_x", "stepper_y", "stepper_z", "stepper_z1",
                     "stepper_z2", "stepper_z3", "extruder")}
        return {
            "webhooks": {"state": self.state,
                         "state_message": self.state_message},
            "print_stats": {"state": self.print_state, "filename": ""},
            "idle_timeout": {"state": "Printing" if self.busy else "Ready"},
            "toolhead": {"homed_axes": self.homed,
                         "position": list(self.position),
                         "axis_minimum": list(self.axis_min),
                         "axis_maximum": list(self.axis_max)},
            "stepper_enable": {"steppers": steppers},
            "configfile": {"settings": {
                "adxl345": {"rate": 3200, "axes_map": ["x", "y", "z"]},
                "resonance_tester": {"accel_chip": "adxl345"},
                "printer": {"kinematics": "corexy"},
            }},
        }

    # ------------------------------------------------------------------
    async def _stream(self, writer: asyncio.StreamWriter, template: dict) -> None:
        self.stream_starts += 1
        t0 = self.now()
        sent = 0
        try:
            while not writer.is_closing():
                await asyncio.sleep(0.1)
                due = int((self.now() - t0) * self.fs) - sent
                if due <= 0:
                    continue
                times = t0 + (sent + np.arange(due)) / self.fs
                sent += due
                xyz = self.scene.render(times)
                self.scene.prune(float(times[0]) - 1.0)
                data = np.column_stack((np.round(times, 6), np.round(xyz, 6)))
                msg = dict(template)
                msg["params"] = {"data": data.tolist(), "errors": 0,
                                 "overflows": 0}
                self._send(writer, msg)
                await writer.drain()
        except (ConnectionError, OSError, asyncio.CancelledError):
            pass
        finally:
            self.stream_stops += 1
            if self._streams.get(writer) is asyncio.current_task():
                del self._streams[writer]

    # ------------------------------------------------------------------
    def _set_motors(self, on: bool) -> None:
        self.motors = on
        if not self.fan_tone:
            return
        if on and self._fan is None:
            self._fan = self.scene.tone(self.fan_tone, amp=200.0,
                                        t_start=self.now())
        elif not on and self._fan is not None:
            self._fan.t_end = self.now() + self.fan_off_delay
            self._fan = None

    async def _travel(self, seconds: float) -> None:
        """Moving shakes the toolhead: broadband noise for the duration."""
        self.busy = True
        try:
            seconds = max(0.02, seconds / self.time_scale)
            end = time.monotonic() + seconds
            while time.monotonic() < end:
                self.knock(amp=2500.0)
                await asyncio.sleep(min(0.15, max(0.0, end - time.monotonic())))
        finally:
            self.busy = False

    async def _run_script(self, script: str) -> None:
        for line in script.replace("\\n", "\n").splitlines():
            line = line.split(";", 1)[0].strip()
            if not line:
                continue
            self.gcode_log.append(line)
            await self._run_line(line)

    @staticmethod
    def _params(line: str) -> Dict[str, str]:
        return {k.upper(): v for k, v in re.findall(r"(\w+)=(\S+)", line)}

    async def _run_line(self, line: str) -> None:
        cmd = line.split()[0].upper()
        if cmd == "G28":
            axes = "".join(a for a in "xyz" if a.upper() in line.upper()[3:]) or "xyz"
            self._set_motors(True)
            await self._travel(3.0)
            for a in axes:
                self.position["xyz".index(a)] = self.home_pos["xyz".index(a)]
            self.homed = "".join(a for a in "xyz" if a in set(self.homed + axes))
        elif cmd in ("G0", "G1"):
            target = list(self.position)
            feed = None
            for axis, val in re.findall(r"([XYZFE])(-?\d+\.?\d*)", line.upper()):
                if axis == "F":
                    feed = float(val) / 60.0
                elif axis in "XYZ":
                    i = "XYZ".index(axis)
                    target[i] = float(val) if self.absolute else target[i] + float(val)
            for i, a in enumerate("xyz"):
                if target[i] != self.position[i] and a not in self.homed:
                    raise SimError("Must home axis first: %.3f %.3f %.3f [%.3f]"
                                   % tuple(target))
                if not self.axis_min[i] <= target[i] <= self.axis_max[i]:
                    raise SimError("Move out of range: %.3f %.3f %.3f [%.3f]"
                                   % tuple(target))
            dist = math.dist(target[:3], self.position[:3])
            self._set_motors(True)
            await self._travel(dist / max(feed or 50.0, 1.0))
            self.position = target
        elif cmd == "G90":
            self.absolute = True
        elif cmd == "G91":
            self.absolute = False
        elif cmd in ("M84", "M18"):
            self._set_motors(False)
            self.homed = ""
        elif cmd in ("M400", "SAVE_GCODE_STATE", "RESTORE_GCODE_STATE"):
            pass
        elif cmd in ("RESPOND", "M118"):
            self.responses.append(line)
        elif cmd == "SIM_PLUCK":
            p = self._params(line)
            self.pluck(float(p.get("FREQ", 110.0)), float(p.get("AMP", 600.0)),
                       float(p.get("TAU", 0.15)), float(p.get("DELAY", 0.0)))
        elif cmd == "SIM_KNOCK":
            self.knock(float(self._params(line).get("AMP", 3000.0)))
        elif cmd == "SIM_TONE":
            p = self._params(line)
            self.scene.tone(float(p.get("FREQ", 96.0)),
                            amp=float(p.get("AMP", 200.0)), t_start=self.now())
        elif cmd == "SIM_TONE_OFF":
            for tone in self.scene.tones:
                tone.t_end = self.now()
        elif cmd == "SIM_PRINT":
            self.print_state = self._params(line).get("STATE", "printing").lower()
        else:
            raise SimError('Unknown command:"%s"' % cmd)


async def run_forever(socket_path: str, auto_pluck: float = 0.0,
                      freq: float = 104.0, drift: float = 0.0,
                      until: float = 110.0,
                      amp: float = 600.0, fan_tone: float = 0.0,
                      homed: bool = False) -> None:
    """Entry point for ``python -m belt_tuner simulate``."""
    sim = SimPrinter(socket_path, fan_tone=fan_tone, time_scale=4.0)
    if homed:
        sim.homed = "xyz"
        sim.position = [175.0, 100.0, 60.0, 0.0]
        sim._set_motors(True)
    await sim.start()
    log.info("simulated Klipper listening on %s", socket_path)
    rng = np.random.default_rng(0)
    current = freq
    try:
        while True:
            if auto_pluck > 0:
                await asyncio.sleep(auto_pluck)
                if sim.active_streams and not sim.busy:
                    sim.pluck(current + float(rng.normal(0, 0.15)), amp=amp)
                    if (until - current) * drift > 0:
                        current += drift
            else:
                await asyncio.sleep(3600)
    finally:
        await sim.stop()
