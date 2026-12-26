# SPDX-License-Identifier: GPL-3.0-or-later
"""The tuner service: sessions, belts, staged targets and printer actions.

One instance owns everything that is shared between front ends (the web page
and the KlipperScreen panel are both thin clients of it):

* a *control* connection to Klipper, open only while somebody is looking,
  used to read printer state and to run the few G-code scripts the tuner may
  send (home, settle, park, motors off) -- each only on an explicit request;
* a *stream* connection that exists only during a tuning session; closing it
  is what makes Klipper stop the accelerometer;
* the detector, the per-belt readings and the persistent store.
"""
from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import json
import logging
import math
import os
import re
import time
from collections import deque
from typing import Any, Deque, Dict, List, Optional, Set, Tuple

import numpy as np

from . import __version__
from .config import (Config, ConfigError, DETECTOR_FIELDS, Kind, MODES,
                     coerce_detector_value)
from .dsp import Analysis, Detector, DetectorConfig, Pluck, display_spectrum
from .klippy import (KlippyConnection, KlippyDisconnected, KlippyError,
                     accel_endpoint, find_accel_chips, pick_accel_chip)
from .store import Store

log = logging.getLogger(__name__)

KEEP_CAPTURES = 30      # raw recordings kept; older ones are removed

STREAM_KEY = "belt_tuner_accel"
ACTIONS = ("home", "settle", "park", "motors_off", "cycle")
STEP_LABELS = {"homing": "Homing", "settling": "Moving to settle the belts",
               "parking": "Parking", "motors_off": "Turning motors off"}


class TunerError(Exception):
    """A request cannot be carried out; the message is shown to the user."""


def _round(v: Optional[float], n: int = 2) -> Optional[float]:
    return None if v is None else round(float(v), n)


class Tuner:
    def __init__(self, cfg: Config, store: Optional[Store] = None):
        self.cfg = cfg
        self.store = store or Store(None)
        self._subs: Set[asyncio.Queue] = set()
        self._ctrl: Optional[KlippyConnection] = None
        self._klipper: Dict[str, Any] = self._klipper_defaults()
        self._accel: Optional[Tuple[str, str]] = None
        self._chip: Optional[str] = None
        self._chip_error = ""
        self._chips: List[str] = []
        self._session = {"state": "idle", "reason": "", "error": ""}
        self._session_task: Optional[asyncio.Task] = None
        self._session_started = 0.0
        self._want = False
        self._moving = False
        self._paused = False
        self._stream_ok = False
        self._resume_at = 0.0
        self._action: Dict[str, Any] = {"name": None, "step": None,
                                        "error": None, "last": None,
                                        "finished": None}
        self._action_task: Optional[asyncio.Task] = None
        self._poll_task: Optional[asyncio.Task] = None
        self._polled = False          # has Klipper been asked since waking?
        self._wake: Optional[asyncio.Event] = None
        self._last_client = time.monotonic()
        self._last_activity = time.monotonic()
        self._frame: Optional[dict] = None
        self._last: Optional[dict] = None
        self._held: Optional[dict] = None        # spectrum of the last pluck
        self._held_cand: Optional[dict] = None   # ... of the one in progress
        self._outside: Optional[dict] = None     # pluck heard out of range
        self._plucks: Dict[str, Deque[dict]] = {
            b: deque(maxlen=3) for b in cfg.belt_ids()}
        self._log: Deque[dict] = deque(maxlen=100)
        self._stats = {"batches": 0, "samples": 0, "errors": 0, "overflows": 0}
        self._capture: Optional[dict] = None
        self._published = ""
        self._bg: Set[asyncio.Task] = set()

        belts = cfg.belt_ids()
        self._selected = self.store.get("selected", belts[0])
        if self._selected not in belts:
            self._selected = belts[0]
        self._mode = self.store.get("mode", "medium")
        if self._mode not in MODES:
            self._mode = "medium"
        self._stage = 0
        self._stage = self._clamp_stage(self.store.get("stage", 0))
        self.detector = Detector(self._detector_config())
        self._apply_band()

    # ------------------------------------------------------------------
    # lifecycle and subscribers
    # ------------------------------------------------------------------
    async def start(self) -> None:
        self._wake = asyncio.Event()
        self._poll_task = asyncio.ensure_future(self._poll_loop())

    async def close(self) -> None:
        await self.session_stop("Service stopping")
        for task in [self._poll_task, self._action_task] + list(self._bg):
            if task is not None and not task.done():
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await task
        if self._ctrl is not None:
            await self._ctrl.close()
            self._ctrl = None

    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=40)
        self._subs.add(q)
        self.touch()
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        self._subs.discard(q)
        self.touch()

    def touch(self) -> None:
        """Note that a client is present (keeps the session alive)."""
        self._last_client = time.monotonic()
        if not self._polled and self._wake is not None:
            self._wake.set()          # look at Klipper now, not in a second

    def _publish(self, event: str, data: dict) -> None:
        for q in list(self._subs):
            if q.full():
                with contextlib.suppress(asyncio.QueueEmpty):
                    q.get_nowait()
            with contextlib.suppress(asyncio.QueueFull):
                q.put_nowait((event, data))

    def publish_state(self, force: bool = False) -> None:
        state = self.state()
        text = json.dumps(state, sort_keys=True)
        if force or text != self._published:
            self._published = text
            self._publish("state", state)

    def _spawn(self, coro) -> None:
        task = asyncio.ensure_future(coro)
        self._bg.add(task)
        task.add_done_callback(self._bg.discard)

    # ------------------------------------------------------------------
    # belts, targets, bands
    # ------------------------------------------------------------------
    def _belt_store(self, belt: str) -> dict:
        return self.store.section("belts").setdefault(belt, {})

    def belt_span(self, belt: str) -> float:
        kind = self.cfg.kind_of(belt)
        return float(self._belt_store(belt).get("span") or kind.span)

    def belt_base_target(self, belt: str) -> float:
        """Target at the reference span (what the printer docs quote)."""
        kind = self.cfg.kind_of(belt)
        return float(self._belt_store(belt).get("target") or kind.target)

    def belt_target(self, belt: str) -> float:
        """Final target for the span the user actually measured."""
        kind = self.cfg.kind_of(belt)
        return self.belt_base_target(belt) * kind.span / self.belt_span(belt)

    def stage_targets(self, belt: str) -> List[float]:
        final = self.belt_target(belt)
        out = [final + off for off in self.cfg.stages if final + off > 0]
        return out or [final]

    def _clamp_stage(self, stage: Any) -> int:
        n = len(self.stage_targets(self._selected))
        try:
            stage = int(stage)
        except (TypeError, ValueError):
            stage = n - 1
        return min(max(stage, 0), n - 1)

    def active_target(self) -> float:
        return self.stage_targets(self._selected)[self._clamp_stage(self._stage)]

    def band(self, belt: Optional[str] = None, mode: Optional[str] = None
             ) -> Tuple[float, float]:
        belt = belt or self._selected
        kind = self.cfg.kind_of(belt)
        lo, hi = kind.modes[mode or self._mode]
        scale = self.belt_target(belt) / kind.target
        return round(lo * scale, 1), round(hi * scale, 1)

    def _apply_band(self) -> None:
        lo, hi = self.band()
        self.detector.set_band(lo, hi)

    def tension(self, belt: str, freq: float) -> float:
        """Ideal-string estimate T = 4 m L^2 f^2, in newtons."""
        kind = self.cfg.kind_of(belt)
        span_m = self.belt_span(belt) / 1000.0
        return 4.0 * (kind.belt_mass / 1000.0) * span_m ** 2 * freq ** 2

    def status_of(self, dev: float) -> str:
        if abs(dev) <= self.cfg.tolerance:
            return "ok"
        return "low" if dev < 0 else "high"

    def select(self, belt: Optional[str] = None, mode: Optional[str] = None,
               stage: Optional[int] = None) -> None:
        if belt is not None:
            if belt not in self._plucks:
                raise TunerError("Unknown belt '%s'" % belt)
            self._selected = belt
            self.store.data["selected"] = belt
        if mode is not None:
            if mode not in MODES:
                raise TunerError("Unknown mode '%s'" % mode)
            self._mode = mode
            self.store.data["mode"] = mode
        if stage is not None:
            new = self._clamp_stage(stage)
            if new != self._stage:
                # Readings taken against the previous stage are stale.
                for q in self._plucks.values():
                    q.clear()
                self._last = None
            self._stage = new
            self.store.data["stage"] = new
        self._stage = self._clamp_stage(self._stage)
        self.store.save()
        self._apply_band()
        self._last_activity = time.monotonic()
        self.publish_state()

    def set_belt(self, belt: str, target: Optional[float] = None,
                 span: Optional[float] = None, reset: bool = False) -> None:
        if belt not in self._plucks:
            raise TunerError("Unknown belt '%s'" % belt)
        entry = self._belt_store(belt)
        if reset:
            entry.pop("target", None)
            entry.pop("span", None)
        if target is not None:
            if not 20.0 <= float(target) <= 400.0:
                raise TunerError("Target must be between 20 and 400 Hz")
            entry["target"] = float(target)
        if span is not None:
            if not 30.0 <= float(span) <= 1000.0:
                raise TunerError("Span must be between 30 and 1000 mm")
            entry["span"] = float(span)
        self.store.save()
        self._stage = self._clamp_stage(self._stage)
        self._apply_band()
        self.publish_state()

    def clear_plucks(self, belt: Optional[str] = None) -> None:
        for b, q in self._plucks.items():
            if belt in (None, b):
                q.clear()
        if belt in (None, self._last and self._last.get("belt")):
            self._last = None
        self.publish_state()

    def save_measurement(self, belt: Optional[str] = None) -> dict:
        belt = belt or self._selected
        if belt not in self._plucks:
            raise TunerError("Unknown belt '%s'" % belt)
        plucks = list(self._plucks[belt])
        if not plucks:
            raise TunerError("No measurement for %s yet: pluck it first"
                             % self.cfg.belt_label(belt))
        freqs = [p["freq"] for p in plucks]
        saved = {"freq": round(float(np.median(freqs)), 2), "n": len(freqs),
                 "spread": round(max(freqs) - min(freqs), 2),
                 "time": int(time.time()),
                 "target": round(self.belt_target(belt), 2),
                 "span": self.belt_span(belt)}
        self._belt_store(belt)["saved"] = saved
        self.store.save()
        self.publish_state()
        return saved

    def clear_saved(self, belt: Optional[str] = None) -> None:
        for b in self._plucks:
            if belt in (None, b):
                self._belt_store(b).pop("saved", None)
        self.store.save()
        self.publish_state()

    # ------------------------------------------------------------------
    # detector settings
    # ------------------------------------------------------------------
    def _detector_config(self) -> DetectorConfig:
        cfg = dataclasses.replace(self.cfg.detector)
        for name, value in self.store.section("detector").items():
            if name in DETECTOR_FIELDS:
                with contextlib.suppress(ConfigError):
                    setattr(cfg, name, coerce_detector_value(name, value))
        try:
            cfg.validate()
        except ValueError:
            log.warning("stored detector overrides are invalid; ignoring them")
            cfg = dataclasses.replace(self.cfg.detector)
        return cfg

    def set_detector(self, values: Optional[dict], reset: bool = False) -> None:
        overrides = self.store.section("detector")
        if reset:
            overrides.clear()
        trial = dict(overrides)
        try:
            for name, value in (values or {}).items():
                trial[name] = coerce_detector_value(name, value)
            cfg = dataclasses.replace(self.cfg.detector)
            for name, value in trial.items():
                setattr(cfg, name, value)
            cfg.validate()
        except (ConfigError, ValueError) as e:
            raise TunerError(str(e))
        overrides.clear()
        overrides.update(trial)
        self.store.save()
        self.detector = Detector(cfg)
        self._apply_band()
        self.publish_state()

    # ------------------------------------------------------------------
    # parking positions
    # ------------------------------------------------------------------
    def park(self, kind_id: str) -> Optional[dict]:
        pos = self.store.section("park").get(kind_id)
        return pos if isinstance(pos, dict) and "x" in pos and "y" in pos else None

    def _park_kind(self, belt: Optional[str] = None) -> str:
        kind = self.cfg.kind_of(belt or self._selected).id
        # A custom belt shares the A/B position unless it has its own.
        if kind == "custom" and self.park("custom") is None:
            return "ab"
        return kind

    def set_park(self, kind_id: str, x: Any = None, y: Any = None,
                 z: Any = None, use_current: bool = False,
                 clear: bool = False) -> None:
        if kind_id not in self.cfg.kinds:
            raise TunerError("Unknown belt group '%s'" % kind_id)
        park = self.store.section("park")
        if clear:
            park.pop(kind_id, None)
        else:
            if use_current:
                k = self._klipper
                if not {"x", "y"} <= set(k["homed_axes"]):
                    raise TunerError("Home the printer first: the current "
                                     "position is not known")
                x, y = k["position"][0], k["position"][1]
                z = k["position"][2] if "z" in k["homed_axes"] else None
            try:
                pos = {"x": round(float(x), 2), "y": round(float(y), 2),
                       "z": None if z in (None, "") else round(float(z), 2)}
            except (TypeError, ValueError):
                raise TunerError("Parking coordinates must be numbers")
            self._check_limits(pos["x"], pos["y"], pos["z"])
            park[kind_id] = pos
        self.store.save()
        self.publish_state()

    def _check_limits(self, x: float, y: float, z: Optional[float]) -> None:
        k = self._klipper
        lo, hi = k.get("axis_min"), k.get("axis_max")
        if not lo or not hi:
            return
        for name, val, i in (("X", x, 0), ("Y", y, 1), ("Z", z, 2)):
            if val is None:
                continue
            if not lo[i] <= val <= hi[i]:
                raise TunerError("%s=%.1f is outside the printer's range "
                                 "(%.1f to %.1f)" % (name, val, lo[i], hi[i]))

    # ------------------------------------------------------------------
    # Klipper control connection
    # ------------------------------------------------------------------
    @staticmethod
    def _klipper_defaults() -> Dict[str, Any]:
        return {"connected": False, "state": "disconnected", "message": "",
                "print_state": "standby", "busy": False, "homed_axes": "",
                "position": [0.0, 0.0, 0.0], "axis_min": None,
                "axis_max": None, "motors": False}

    async def _poll_once(self) -> None:
        if self._ctrl is None or not self._ctrl.connected:
            self._ctrl = None
            conn = KlippyConnection(self.cfg.socket, version=__version__)
            await conn.connect()
            self._ctrl = conn
            self._accel = None
            self._chip = None
        ctrl = self._ctrl
        info = await ctrl.request("info", {}, 3.0)
        k = self._klipper_defaults()
        k["connected"] = True
        k["state"] = info.get("state", "unknown")
        k["message"] = (info.get("state_message") or "").strip()
        if k["state"] == "ready":
            if self._accel is None and not self._chip_error:
                await self._detect_chip()
            res = await ctrl.request("objects/query", {"objects": {
                "print_stats": ["state"], "idle_timeout": ["state"],
                "toolhead": ["homed_axes", "position", "axis_minimum",
                             "axis_maximum"],
                "stepper_enable": ["steppers"]}}, 3.0)
            st = res.get("status", {})
            k["print_state"] = (st.get("print_stats") or {}).get("state", "standby")
            k["busy"] = (st.get("idle_timeout") or {}).get("state") == "Printing"
            th = st.get("toolhead") or {}
            k["homed_axes"] = th.get("homed_axes", "")
            if th.get("position"):
                k["position"] = [round(float(v), 3) for v in th["position"][:3]]
            if th.get("axis_minimum") and th.get("axis_maximum"):
                k["axis_min"] = [float(v) for v in th["axis_minimum"][:3]]
                k["axis_max"] = [float(v) for v in th["axis_maximum"][:3]]
            steppers = (st.get("stepper_enable") or {}).get("steppers") or {}
            k["motors"] = any(bool(v) for v in steppers.values())
        else:
            self._chip_error = ""
        self._klipper = k

    async def _detect_chip(self) -> None:
        cfg = self.cfg
        if cfg.endpoint:
            self._accel = (cfg.endpoint, cfg.sensor or cfg.endpoint.split("/")[0])
            self._chip = "%s (%s)" % self._accel
            return
        res = await self._ctrl.request(
            "objects/query", {"objects": {"configfile": ["settings"]}}, 5.0)
        settings = ((res.get("status") or {}).get("configfile") or {}
                    ).get("settings") or {}
        self._chips = find_accel_chips(settings)
        chip = pick_accel_chip(settings, cfg.accel_chip)
        if chip is None:
            if self._chips:
                self._chip_error = ("accel_chip '%s' is not in the printer "
                                    "config (found: %s)"
                                    % (cfg.accel_chip, ", ".join(self._chips)))
            else:
                self._chip_error = ("No accelerometer is configured in Klipper "
                                    "(looked for adxl345, lis2dw, lis3dh, "
                                    "mpu9250, icm20948, bmi160)")
            return
        self._chip = chip
        self._accel = accel_endpoint(chip)

    def _mark_disconnected(self, why: str = "") -> None:
        k = self._klipper_defaults()
        k["message"] = why
        self._klipper = k
        self._chip_error = ""

    async def refresh(self) -> None:
        """Poll Klipper now; never raises."""
        try:
            await self._poll_once()
        except (KlippyError, OSError, asyncio.TimeoutError) as e:
            self._mark_disconnected(str(e))
            if self._ctrl is not None:
                await self._ctrl.close()
                self._ctrl = None
        self._polled = True

    async def _poll_loop(self) -> None:
        while True:
            try:
                with contextlib.suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(self._wake.wait(), 1.0)
                self._wake.clear()
                now = time.monotonic()
                if self._subs:
                    self._last_client = now
                watching = (now - self._last_client < 30.0 or self._want
                            or self._moving)
                if not watching:
                    # Nobody is looking: leave Klipper completely alone.
                    if self._ctrl is not None:
                        await self._ctrl.close()
                        self._ctrl = None
                        self._mark_disconnected()
                    self._polled = False
                    continue
                await self.refresh()
                await self._watchdogs(now)
                self.publish_state()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("error in poll loop")

    async def _watchdogs(self, now: float) -> None:
        if not self._want:
            return
        cfg = self.cfg
        k = self._klipper
        if k["connected"] and k["print_state"] in ("printing", "paused"):
            await self.session_stop("A print is running, so tuning was stopped")
        elif now - self._last_client > cfg.client_timeout:
            await self.session_stop("Stopped: no screen or browser connected")
        elif now - self._last_activity > cfg.idle_timeout:
            await self.session_stop("Stopped after %d minutes without a pluck"
                                    % round(cfg.idle_timeout / 60.0))
        elif now - self._session_started > cfg.max_duration:
            await self.session_stop("Stopped: maximum session length reached")

    def _require_idle_printer(self, check_busy: bool = True) -> None:
        k = self._klipper
        if not k["connected"]:
            raise TunerError("Klipper is not reachable (%s)"
                             % (k["message"] or self.cfg.socket))
        if k["state"] != "ready":
            raise TunerError("Klipper is not ready: %s"
                             % (k["message"] or k["state"]))
        if k["print_state"] in ("printing", "paused"):
            raise TunerError("A print is in progress")
        if check_busy and k["busy"]:
            raise TunerError("The printer is busy; wait for it to finish")

    # ------------------------------------------------------------------
    # tuning session
    # ------------------------------------------------------------------
    @property
    def session_active(self) -> bool:
        return self._want

    def _set_session(self, state: str, reason: Optional[str] = None,
                     error: Optional[str] = None) -> None:
        changed = self._session["state"] != state
        self._session["state"] = state
        if reason is not None:
            changed = changed or self._session["reason"] != reason
            self._session["reason"] = reason
        if error is not None:
            changed = changed or self._session["error"] != error
            self._session["error"] = error
        if changed:
            self.publish_state()

    async def session_start(self) -> None:
        self.touch()
        if self._want:
            return
        await self.refresh()
        self._require_idle_printer(check_busy=False)
        if self._accel is None:
            raise TunerError(self._chip_error or "No accelerometer found")
        self._want = True
        self._paused = False
        now = time.monotonic()
        self._session_started = self._last_activity = now
        self._stats = {"batches": 0, "samples": 0, "errors": 0, "overflows": 0}
        self._set_session("starting", reason="", error="")
        self._session_task = asyncio.ensure_future(self._session_main())

    async def session_stop(self, reason: str = "") -> None:
        task, self._session_task = self._session_task, None
        self._want = False
        if task is not None and task is not asyncio.current_task():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        self._frame = None
        self._capture = None
        self._set_session("idle", reason=reason)

    def recalibrate(self) -> None:
        if not self._want:
            raise TunerError("Start a tuning session first")
        self.detector.recalibrate()
        self._last_activity = time.monotonic()

    async def _session_main(self) -> None:
        failing_since: Optional[float] = None
        error = ""
        reason = ""
        try:
            while self._want:
                try:
                    await self._stream_once()
                    reason = ""
                except KlippyDisconnected as e:
                    reason = str(e)
                except KlippyError as e:
                    reason = str(e)
                    await self.refresh()
                    if self._klipper["state"] == "ready":
                        # Klipper is fine but refuses the accelerometer:
                        # retrying would only repeat the same error.
                        error = reason
                        break
                except asyncio.TimeoutError:
                    reason = "The accelerometer stopped sending data"
                if not self._want:
                    break
                now = time.monotonic()
                if self._stream_ok or failing_since is None:
                    # It was working until now: (re)start the give-up timer.
                    failing_since = now
                    self._stream_ok = False
                if now - failing_since > self.cfg.reconnect_timeout:
                    error = "Gave up waiting for Klipper: %s" % reason
                    break
                log.info("accelerometer stream interrupted: %s", reason)
                self._frame = None
                self._set_session("reconnecting", reason=reason)
                await asyncio.sleep(2.0)
        finally:
            if self._session_task is asyncio.current_task():
                self._session_task = None
                self._want = False
                self._frame = None
                self._capture = None
                self._set_session("idle", reason="" if error else reason,
                                  error=error)

    async def _stream_once(self) -> None:
        if self._accel is None:
            await self.refresh()
            if self._accel is None:
                raise KlippyDisconnected(self._chip_error or "Klipper is not ready")
        endpoint, sensor = self._accel
        conn = KlippyConnection(self.cfg.socket, version=__version__)
        queue: asyncio.Queue = asyncio.Queue()
        conn.on(STREAM_KEY, queue.put_nowait)
        conn.on_close = lambda: queue.put_nowait(None)
        try:
            info = await conn.connect()
            if info.get("state") != "ready":
                raise KlippyDisconnected("Klipper is %s" % info.get("state"))
            await conn.request(endpoint, {
                "sensor": sensor,
                "response_template": {"key": STREAM_KEY}}, 10.0)
            log.info("accelerometer stream started (%s, sensor %s)",
                     endpoint, sensor)
            self.detector.reset()
            self._paused = False
            self._set_session("calibrating", reason="")
            while self._want:
                params = await asyncio.wait_for(queue.get(), 3.0)
                if params is None:
                    raise KlippyDisconnected("Klipper closed the connection")
                while queue.qsize() > 30:       # hopelessly behind: skip
                    params = queue.get_nowait()
                    if params is None:
                        raise KlippyDisconnected("Klipper closed the connection")
                self._on_batch(params)
                self._stream_ok = True
        finally:
            # Closing the socket is what stops the accelerometer in Klipper.
            await conn.close()
            log.info("accelerometer stream closed")

    def _on_batch(self, params: dict) -> None:
        data = params.get("data")
        if not data:
            return
        arr = np.asarray(data, dtype=float)
        if arr.ndim != 2 or arr.shape[1] < 4:
            return
        st = self._stats
        st["batches"] += 1
        st["samples"] += arr.shape[0]
        st["errors"] = int(params.get("errors") or 0)
        st["overflows"] = int(params.get("overflows") or 0)
        if self._capture is not None:
            self._capture_batch(arr)
        now = time.monotonic()
        k = self._klipper
        if self._moving or now < self._resume_at or (k["connected"] and k["busy"]):
            # The printer is moving, on our request or someone else's (a jog,
            # a resonance test): readings would be meaningless, so stand by.
            if not self._paused:
                self._paused = True
                self._frame = {"seq": 0, "state": "paused"}
                self._publish("frame", self._frame)
                self._set_session("paused")
            return
        if self._paused:
            self._paused = False
            self.detector.reset()
        analyses = self.detector.feed(arr[:, 0], arr[:, 1:4])
        state = "listening" if self.detector.calibrated else "calibrating"
        if analyses:
            latest = analyses[-1]
            self._frame = self._make_frame(latest, state)
            # Remember the spectrum at the strongest moment of the pluck in
            # progress, so it can stay on screen once the belt is quiet.
            prov, sp = latest.provisional, self._frame.get("spectrum")
            if prov is not None and latest.valid and sp:
                c = self._held_cand
                if (c is None or c["id"] != prov.id
                        or latest.peak_db > c["peak_db"]):
                    self._held_cand = {"id": prov.id, "peak_db": latest.peak_db,
                                       "f0": sp["f0"], "df": sp["df"],
                                       "db": sp["db"]}
        for a in analyses:
            if a.pluck is not None:
                self._on_pluck(a.pluck)
            self._note_outside(a)
        if analyses:
            self._publish("frame", self._frame)
        self._set_session(state)

    def _note_outside(self, a: Analysis) -> None:
        """Remember a pluck-like sound whose strongest peak lies outside the
        search range, so the screens can say why nothing was counted."""
        if a.valid or a.provisional is not None:
            if self._outside is not None:
                self._outside = None
                self.publish_state()
            return
        if a.state == "calibrating" or not a.onset or not a.peaks:
            return
        if a.top_concentration < self.detector.cfg.min_concentration:
            return                    # broadband: a knock, not a pluck
        freq = a.peaks[0][0]
        lo, hi = self.band()
        if lo <= freq <= hi:
            return
        fresh = self._outside is None
        self._outside = {"freq": round(freq, 1), "band": [lo, hi],
                         "until": time.monotonic() + 8.0}
        if fresh:
            self.publish_state()

    def measurement(self, pluck: Pluck) -> dict:
        target = self.active_target()
        dev = pluck.freq - target
        m = pluck.to_dict()
        m.update({"belt": self._selected, "target": round(target, 2),
                  "dev": round(dev, 2), "status": self.status_of(dev),
                  "stage": self._stage, "time": int(time.time()),
                  "tension_n": round(self.tension(self._selected, pluck.freq), 2)})
        return m

    def _make_frame(self, a: Analysis, state: str) -> dict:
        frame: Dict[str, Any] = {
            "seq": a.seq, "state": state,
            "calib": round(self.detector.calib_progress, 2),
            "fs": round(a.fs, 1), "level_db": round(a.level_db, 1),
            "analysis": a.to_dict(), "provisional": None}
        prov = a.provisional
        if prov is not None:
            frame["provisional"] = self.measurement(prov)
        if self.detector.spectrum is not None:
            freqs, power = self.detector.spectrum
            frame["spectrum"] = display_spectrum(
                freqs, power, self.detector.noise,
                self.cfg.spectrum_lo, self.cfg.spectrum_hi)
        return frame

    def _on_pluck(self, pluck: Pluck) -> None:
        m = self.measurement(pluck)
        self._last = m
        c, self._held_cand = self._held_cand, None
        self._held = None
        if c is not None and c["id"] == pluck.id:
            self._held = {"id": pluck.id, "freq": m["freq"], "f0": c["f0"],
                          "df": c["df"], "db": c["db"]}
        self._plucks[self._selected].append(m)
        self._log.append(m)
        self._last_activity = time.monotonic()
        log.info("pluck %s: %.2f Hz (%+.2f, concentration %.0f%%)",
                 m["belt"], m["freq"], m["dev"], 100 * m["concentration"])
        if self.cfg.console_output:
            self._spawn(self._respond(m))
        self.publish_state()

    async def _respond(self, m: dict) -> None:
        text = "Belt tuner: %s %.1f Hz (%+.1f Hz, %s)" % (
            self.cfg.belt_label(m["belt"]), m["freq"], m["dev"],
            {"ok": "on target", "low": "low", "high": "high"}[m["status"]])
        with contextlib.suppress(KlippyError, OSError, asyncio.TimeoutError):
            if self._ctrl is not None and self._ctrl.connected:
                await self._ctrl.request(
                    "gcode/script", {"script": 'RESPOND MSG="%s"' % text}, 5.0)

    # ------------------------------------------------------------------
    # raw captures (for diagnostics and for improving the detector)
    # ------------------------------------------------------------------
    def _capture_dir(self) -> str:
        return os.path.join(self.cfg.data_dir, "captures")

    def start_capture(self, seconds: float = 10.0) -> None:
        if not self._want or self._session["state"] not in ("calibrating",
                                                            "listening"):
            raise TunerError("Start a tuning session first")
        if self._capture is not None:
            raise TunerError("A capture is already running")
        seconds = min(max(float(seconds), 1.0), 120.0)
        self._capture = {"seconds": seconds, "chunks": [], "t0": None,
                         "belt": self._selected}
        self.publish_state()

    def _capture_batch(self, arr: np.ndarray) -> None:
        cap = self._capture
        if cap["t0"] is None:
            cap["t0"] = float(arr[0, 0])
        cap["chunks"].append(arr[:, :4].copy())
        if float(arr[-1, 0]) - cap["t0"] < cap["seconds"]:
            return
        self._capture = None
        data = np.concatenate(cap["chunks"])
        name = "capture-%s-%s.npz" % (time.strftime("%Y%m%d-%H%M%S"), cap["belt"])
        meta = {"version": __version__, "belt": cap["belt"],
                "mode": self._mode, "band": self.band(),
                "target": self.active_target(), "chip": self._chip,
                "detector": dataclasses.asdict(self.detector.cfg)}
        try:
            os.makedirs(self._capture_dir(), exist_ok=True)
            np.savez_compressed(os.path.join(self._capture_dir(), name),
                                t=data[:, 0], xyz=data[:, 1:4],
                                meta=json.dumps(meta))
            log.info("saved raw capture %s (%d samples)", name, data.shape[0])
            self._prune_captures()
        except OSError as e:
            log.error("cannot save capture: %s", e)
        self.publish_state()

    def _prune_captures(self) -> None:
        """Keep the newest KEEP_CAPTURES recordings so the card cannot fill
        up.  Only files this tool named itself are ever removed."""
        names = sorted(n for n in os.listdir(self._capture_dir())
                       if re.fullmatch(r"capture-[\w-]+\.npz", n))
        for name in names[:-KEEP_CAPTURES]:
            with contextlib.suppress(OSError):
                os.unlink(os.path.join(self._capture_dir(), name))
                log.info("removed old raw capture %s", name)

    def captures(self) -> List[dict]:
        out = []
        with contextlib.suppress(OSError):
            for name in sorted(os.listdir(self._capture_dir()), reverse=True):
                if name.endswith(".npz"):
                    path = os.path.join(self._capture_dir(), name)
                    out.append({"name": name, "size": os.path.getsize(path)})
        return out[:50]

    def capture_path(self, name: str) -> Optional[str]:
        if not re.fullmatch(r"capture-[\w-]+\.npz", name or ""):
            return None
        path = os.path.join(self._capture_dir(), name)
        return path if os.path.isfile(path) else None

    # ------------------------------------------------------------------
    # printer actions (always on explicit request)
    # ------------------------------------------------------------------
    def _park_script(self, kind: Kind) -> str:
        cfg = self.cfg
        if cfg.park_gcode:
            return cfg.park_gcode
        pid = kind.id if self.park(kind.id) else (
            "ab" if kind.id == "custom" else kind.id)
        pos = self.park(pid)
        if pos is None:
            raise TunerError("No parking position is saved for %s yet"
                             % kind.label)
        k = self._klipper
        homed = set(k["homed_axes"])
        need = {"x", "y"} | ({"z"} if pos.get("z") is not None else set())
        if not need <= homed:
            raise TunerError("Home the printer before parking")
        self._check_limits(pos["x"], pos["y"], pos.get("z"))
        lines = ["SAVE_GCODE_STATE NAME=_BELT_TUNER", "G90"]
        lines += self._z_prepare(pos.get("z"))
        lines.append("G0 X%.3f Y%.3f F%d" % (pos["x"], pos["y"],
                                              round(cfg.travel_speed * 60)))
        lines += ["M400", "RESTORE_GCODE_STATE NAME=_BELT_TUNER"]
        return "\n".join(lines)

    def _z_prepare(self, z: Optional[float]) -> List[str]:
        cfg = self.cfg
        k = self._klipper
        feed = round(cfg.z_speed * 60)
        if z is not None:
            return ["G0 Z%.3f F%d" % (z, feed)]
        if (cfg.min_travel_z > 0 and "z" in k["homed_axes"]
                and k["position"][2] < cfg.min_travel_z):
            top = k["axis_max"][2] if k["axis_max"] else cfg.min_travel_z
            return ["G0 Z%.3f F%d" % (min(cfg.min_travel_z, top), feed)]
        return []

    def _settle_script(self, kind: Kind) -> str:
        cfg = self.cfg
        k = self._klipper
        homed = set(k["homed_axes"])
        if not k["axis_min"] or not k["axis_max"]:
            raise TunerError("The printer's axis limits are not known yet")
        lines = ["SAVE_GCODE_STATE NAME=_BELT_TUNER", "G90"]
        if kind.id == "z":
            if "z" not in homed:
                raise TunerError("Home the printer before moving")
            pos = self.park("z")
            zc = pos["z"] if pos and pos.get("z") is not None else k["position"][2]
            d = cfg.settle_z_distance
            lo, hi = k["axis_min"][2], k["axis_max"][2]
            other = zc - d if zc - d >= max(lo, cfg.min_travel_z) else zc + d
            if not lo <= other <= hi:
                raise TunerError("Not enough Z travel for the settling move")
            feed = round(cfg.z_speed * 60)
            for _ in range(max(1, cfg.settle_passes)):
                lines.append("G0 Z%.3f F%d" % (other, feed))
                lines.append("G0 Z%.3f F%d" % (zc, feed))
        else:
            if not {"x", "y"} <= homed:
                raise TunerError("Home the printer before moving")
            m = cfg.settle_margin
            x0, x1 = k["axis_min"][0] + m, k["axis_max"][0] - m
            y0, y1 = k["axis_min"][1] + m, k["axis_max"][1] - m
            if x1 - x0 < 20 or y1 - y0 < 20:
                raise TunerError("settle_margin leaves no room to move")
            lines += self._z_prepare(None)
            feed = round(cfg.settle_speed * 60)
            # Both diagonals: on CoreXY each one runs a single motor/belt.
            path = [(x0, y0), (x1, y1), (x0, y1), (x1, y0), (x0, y0)]
            for _ in range(max(1, cfg.settle_passes)):
                for x, y in path:
                    lines.append("G0 X%.3f Y%.3f F%d" % (x, y, feed))
        lines += ["M400", "RESTORE_GCODE_STATE NAME=_BELT_TUNER"]
        return "\n".join(lines)

    def _script_for(self, step: str, kind: Kind) -> str:
        if step == "homing":
            return self.cfg.home_gcode
        if step == "motors_off":
            return self.cfg.motors_off_gcode
        if step == "parking":
            return self._park_script(kind)
        if step == "settling":
            return self._settle_script(kind)
        raise TunerError("Unknown step '%s'" % step)

    async def request_action(self, name: str, confirm: bool = False,
                             motors_off: Optional[bool] = None) -> List[str]:
        """Start a printer action; returns the steps it will run."""
        self.touch()
        if name not in ACTIONS:
            raise TunerError("Unknown action '%s'" % name)
        if not self.cfg.allow_motion:
            raise TunerError("Printer control from the tuner is disabled "
                             "(allow_motion in belt_tuner.conf)")
        if not confirm:
            raise TunerError("This moves the printer and must be confirmed")
        if self._action_task is not None and not self._action_task.done():
            raise TunerError("Another printer action is still running")
        await self.refresh()
        self._require_idle_printer()
        kind = self.cfg.kind_of(self._selected)
        homed = set(self._klipper["homed_axes"])
        if name == "home":
            steps = ["homing"]
        elif name == "motors_off":
            steps = ["motors_off"]
        elif name == "park":
            steps = ["parking"]
            self._park_script(kind)             # fail early if not possible
        elif name == "settle":
            steps = ["settling"]
            self._settle_script(kind)
        else:
            if not self.cfg.park_gcode and self.park(self._park_kind()) is None:
                raise TunerError("No parking position is saved for %s yet"
                                 % kind.label)
            steps = [] if {"x", "y", "z"} <= homed else ["homing"]
            if self.cfg.settle_passes > 0:
                steps.append("settling")
            steps.append("parking")
            if kind.motors_off if motors_off is None else motors_off:
                steps.append("motors_off")
        self._moving = True
        self._action = {"name": name, "step": steps[0], "steps": steps,
                        "error": None, "last": None, "finished": None}
        self._action_task = asyncio.ensure_future(
            self._run_action(name, steps, kind))
        self.publish_state()
        return steps

    async def _run_action(self, name: str, steps: List[str], kind: Kind) -> None:
        error = None
        moved = False
        try:
            for step in steps:
                self._action["step"] = step
                self.publish_state()
                await self._poll_once()
                self._require_idle_printer(check_busy=False)
                script = self._script_for(step, kind)
                log.info("printer action %s/%s", name, step)
                moved = moved or step != "motors_off"
                await self._ctrl.request("gcode/script", {"script": script},
                                         self.cfg.gcode_timeout)
        except asyncio.CancelledError:
            error = "cancelled"
            raise
        except (TunerError, KlippyError, OSError) as e:
            error = str(e)
            log.warning("printer action %s failed: %s", name, error)
        finally:
            self._moving = False
            # Let the frame stop ringing before listening again.
            self._resume_at = time.monotonic() + 0.7
            if moved:
                for q in self._plucks.values():
                    q.clear()
                self._last = None
            self._last_activity = time.monotonic()
            self._action = {"name": None, "step": None, "error": error,
                            "last": name, "finished": int(time.time())}
            await self.refresh()
            self.publish_state(force=True)

    # ------------------------------------------------------------------
    # state for clients
    # ------------------------------------------------------------------
    def state(self) -> dict:
        cfg = self.cfg
        belts = []
        groups: Dict[str, List[dict]] = {}
        for kind in cfg.kinds.values():
            for belt, label in kind.belts:
                saved = self._belt_store(belt).get("saved")
                plucks = list(self._plucks[belt])
                freqs = [p["freq"] for p in plucks]
                target = self.belt_target(belt)
                entry = {
                    "id": belt, "label": label, "kind": kind.id,
                    "target": _round(target), "base_target": _round(
                        self.belt_base_target(belt)),
                    "span": self.belt_span(belt),
                    "custom": bool(self._belt_store(belt).get("target")
                                   or self._belt_store(belt).get("span")),
                    "stages": [_round(t) for t in self.stage_targets(belt)],
                    "plucks": [{"freq": p["freq"], "dev": p["dev"],
                                "status": p["status"], "quality": p["quality"],
                                "time": p["time"]} for p in plucks],
                    "median": _round(float(np.median(freqs))) if freqs else None,
                    "saved": None,
                }
                if saved:
                    f = float(saved["freq"])
                    entry["saved"] = dict(saved, **{
                        "dev": _round(f - target),
                        "status": self.status_of(f - target),
                        "tension_n": _round(self.tension(belt, f)),
                        "rel_tension": _round(100.0 * (f / target) ** 2, 1)})
                    groups.setdefault(kind.id, []).append(entry["saved"])
                belts.append(entry)
        # Within a group, compare each saved belt with the group's mean.
        for saved_list in groups.values():
            if len(saved_list) < 2:
                continue
            # By estimated tension, so belts measured on spans of different
            # length still compare fairly.
            mean = sum(s["tension_n"] for s in saved_list) / len(saved_list)
            for s in saved_list:
                s["vs_group"] = _round(100.0 * (s["tension_n"] / mean - 1.0), 1)
        kind = cfg.kind_of(self._selected)
        now = time.monotonic()
        session = dict(self._session)
        session["active"] = self._want
        cap = self._capture
        return {
            "version": __version__,
            "klipper": dict(
                self._klipper, chip=self._chip, chip_error=self._chip_error,
                # Before the first look at Klipper nothing is known yet.
                state=self._klipper["state"] if self._polled else "connecting"),
            "outside": ({"freq": self._outside["freq"],
                         "band": self._outside["band"]}
                        if self._outside
                        and time.monotonic() < self._outside["until"]
                        and self._want else None),
            "held": self._held if (self._held and self._last
                                   and self._held["id"] == self._last["id"])
            else None,
            "session": session,
            "action": dict(self._action),
            "selected": self._selected,
            "mode": self._mode,
            "stage": self._clamp_stage(self._stage),
            "band": list(self.band()),
            "mode_bands": {m: list(self.band(mode=m)) for m in MODES},
            "target": _round(self.active_target()),
            "tolerance": cfg.tolerance,
            "gauge_span": cfg.gauge_span,
            "last": self._last,
            "belts": belts,
            "kinds": {k.id: {
                "label": k.label, "motors_off": k.motors_off,
                "belts": [b for b, _ in k.belts],
                "modes": {m: list(self.band(k.belts[0][0], m)) for m in MODES},
                "park": self.park(k.id)} for k in cfg.kinds.values()},
            "park_kind": self._park_kind(),
            "allow_motion": cfg.allow_motion,
            "settle_passes": cfg.settle_passes,
            "capture": None if cap is None else {"seconds": cap["seconds"]},
            "clients": len(self._subs),
        }

    def frame(self) -> Optional[dict]:
        return self._frame

    def diagnostics(self) -> dict:
        det = self.detector
        defaults = dataclasses.asdict(self.cfg.detector)
        current = dataclasses.asdict(det.cfg)
        return {
            "detector": {k: current[k] for k in DETECTOR_FIELDS},
            "defaults": {k: defaults[k] for k in DETECTOR_FIELDS},
            "overrides": dict(self.store.section("detector")),
            "band": [det.cfg.band_lo, det.cfg.band_hi],
            "windows": [a.to_dict() for a in det.history],
            "plucks": list(self._log)[-30:],
            "stats": dict(self._stats, gaps=det.gaps,
                          recalibrations=det.recalibrations,
                          fs=round(det.fs, 1)),
            "chips": self._chips,
            "captures": self.captures(),
        }
