# SPDX-License-Identifier: GPL-3.0-or-later
"""Minimal asyncio client for Klipper's API server (the klippy.sock socket).

Protocol: JSON objects, each terminated by an ASCII 0x03 byte.  Requests carry
an ``id`` and get exactly one ``result`` or ``error`` reply.  Subscriptions
(for example the accelerometer dump) additionally push messages built from the
``response_template`` the client supplied, which is how they are routed here.

Klipper stops an accelerometer dump only when the subscribing connection is
closed, so the tuner keeps a dedicated connection per tuning session and
closes it to end the measurement.
"""
from __future__ import annotations

import asyncio
import json
import logging
from typing import Any, Callable, Dict, Optional

log = logging.getLogger(__name__)

# Accelerometer batches are ~15 kB; allow plenty of headroom.
_LIMIT = 8 * 1024 * 1024

# Config section prefix -> API endpoint that streams its samples.
ACCEL_ENDPOINTS = {
    "adxl345": "adxl345/dump_adxl345",
    "lis2dw": "lis2dw/dump_lis2dw",
    "lis3dh": "lis2dw/dump_lis2dw",
    "mpu9250": "mpu9250/dump_mpu9250",
    "icm20948": "icm20948/dump_icm20948",
    "bmi160": "bmi160/dump_bmi160",
}


class KlippyError(Exception):
    """Klipper answered a request with an error."""


class KlippyDisconnected(KlippyError):
    """The connection to Klipper is not (or no longer) available."""


class KlippyConnection:
    def __init__(self, path: str, client_name: str = "belt_tuner",
                 version: str = ""):
        self.path = path
        self.client_name = client_name
        self.version = version
        self._reader: Optional[asyncio.StreamReader] = None
        self._writer: Optional[asyncio.StreamWriter] = None
        self._task: Optional[asyncio.Task] = None
        self._pending: Dict[int, asyncio.Future] = {}
        self._handlers: Dict[str, Callable[[dict], None]] = {}
        self._next_id = 0
        self._closed = True
        self.on_close: Optional[Callable[[], None]] = None

    @property
    def connected(self) -> bool:
        return not self._closed

    async def connect(self, timeout: float = 3.0) -> dict:
        """Open the socket and identify ourselves; returns Klipper's info."""
        try:
            self._reader, self._writer = await asyncio.wait_for(
                asyncio.open_unix_connection(self.path, limit=_LIMIT), timeout)
        except (OSError, asyncio.TimeoutError) as e:
            raise KlippyDisconnected(
                "cannot connect to Klipper at %s: %s" % (self.path, e or "timeout"))
        self._closed = False
        self._task = asyncio.ensure_future(self._read_loop())
        return await self.request("info", {"client_info": {
            "program": self.client_name, "version": self.version}}, timeout)

    def on(self, key: str, handler: Callable[[dict], None]) -> None:
        """Route pushed messages whose template carries ``{"key": key}``."""
        self._handlers[key] = handler

    async def request(self, method: str, params: Optional[dict] = None,
                      timeout: float = 10.0) -> Any:
        if self._closed or self._writer is None:
            raise KlippyDisconnected("not connected to Klipper")
        self._next_id += 1
        rid = self._next_id
        fut = asyncio.get_running_loop().create_future()
        self._pending[rid] = fut
        payload = json.dumps({"id": rid, "method": method,
                              "params": params or {}}, separators=(",", ":"))
        try:
            self._writer.write(payload.encode() + b"\x03")
            await self._writer.drain()
            return await asyncio.wait_for(fut, timeout)
        except asyncio.TimeoutError:
            raise KlippyError("Klipper did not answer '%s' within %.0f s"
                              % (method, timeout))
        except (ConnectionError, OSError) as e:
            raise KlippyDisconnected("lost connection to Klipper: %s" % e)
        finally:
            self._pending.pop(rid, None)

    async def _read_loop(self) -> None:
        assert self._reader is not None
        try:
            while True:
                raw = await self._reader.readuntil(b"\x03")
                try:
                    msg = json.loads(raw[:-1])
                except ValueError:
                    log.warning("undecodable message from Klipper (%d bytes)",
                                len(raw))
                    continue
                self._dispatch(msg)
        except (asyncio.IncompleteReadError, asyncio.LimitOverrunError,
                ConnectionError, OSError):
            pass
        except asyncio.CancelledError:
            raise
        finally:
            self._mark_closed()

    def _dispatch(self, msg: dict) -> None:
        rid = msg.get("id")
        if rid is not None:
            fut = self._pending.get(rid)
            if fut is None or fut.done():
                return
            if "error" in msg:
                err = msg["error"]
                text = err.get("message") if isinstance(err, dict) else str(err)
                fut.set_exception(KlippyError(text or "unknown Klipper error"))
            else:
                fut.set_result(msg.get("result", {}))
            return
        handler = self._handlers.get(msg.get("key", ""))
        if handler is not None:
            try:
                handler(msg.get("params") or {})
            except Exception:  # a bad batch must not kill the reader
                log.exception("error in handler for '%s'", msg.get("key"))

    def _mark_closed(self) -> None:
        if self._closed:
            return
        self._closed = True
        for fut in self._pending.values():
            if not fut.done():
                fut.set_exception(KlippyDisconnected("Klipper closed the connection"))
        self._pending.clear()
        if self._writer is not None:
            try:
                self._writer.close()
            except Exception:
                pass
        if self.on_close is not None:
            try:
                self.on_close()
            except Exception:
                log.exception("error in on_close callback")

    async def close(self) -> None:
        """Close the socket.  This is what ends an accelerometer dump."""
        task, self._task = self._task, None
        writer = self._writer
        self._mark_closed()
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
        if writer is not None:
            try:
                await asyncio.wait_for(writer.wait_closed(), 1.0)
            except Exception:
                pass


def find_accel_chips(settings: dict) -> list:
    """List accelerometer config sections found in Klipper's settings."""
    chips = []
    for section in settings:
        prefix = section.split()[0].lower()
        if prefix in ACCEL_ENDPOINTS:
            chips.append(section)
    return sorted(chips)


def pick_accel_chip(settings: dict, wanted: str = "auto") -> Optional[str]:
    """Choose the accelerometer section to use.

    ``wanted`` is a config section name such as ``adxl345`` or
    ``adxl345 hotend``; ``auto`` prefers the chip input shaping is set up
    with (``[resonance_tester] accel_chip``), then the first one found.
    """
    chips = find_accel_chips(settings)
    by_lower = {c.lower(): c for c in chips}
    if wanted and wanted.lower() != "auto":
        return by_lower.get(wanted.strip().lower())
    rt = settings.get("resonance_tester") or {}
    for key in ("accel_chip", "accel_chip_x", "accel_chip_y"):
        val = str(rt.get(key) or "").strip().lower()
        if val in by_lower:
            return by_lower[val]
    return chips[0] if chips else None


def accel_endpoint(chip: str) -> tuple:
    """Return (endpoint, sensor name) for a config section name."""
    parts = chip.split()
    return ACCEL_ENDPOINTS[parts[0].lower()], parts[-1]
