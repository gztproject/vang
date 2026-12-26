# SPDX-License-Identifier: GPL-3.0-or-later
"""Command line entry point: ``python -m belt_tuner <command>``."""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import dataclasses
import logging
import logging.handlers
import os
import signal
import sys
import tempfile

from . import __version__
from .config import ConfigError, coerce_detector_value, load_config


def _setup_logging(verbose: bool, log_file: str = "") -> None:
    level = logging.DEBUG if verbose else logging.INFO
    fmt = "%(asctime)s %(levelname)s %(name)s: %(message)s"
    handlers = [logging.StreamHandler()]
    if log_file:
        with contextlib.suppress(OSError):
            os.makedirs(os.path.dirname(log_file), exist_ok=True)
            handlers.append(logging.handlers.RotatingFileHandler(
                log_file, maxBytes=512 * 1024, backupCount=2))
    logging.basicConfig(level=level, format=fmt, handlers=handlers)


def _load(args):
    cfg = load_config(args.config, args.data_path)
    if getattr(args, "socket", None):
        cfg.socket = os.path.expanduser(args.socket)
    if getattr(args, "host", None):
        cfg.host = args.host
    if getattr(args, "port", None):
        cfg.port = args.port
    return cfg


async def _serve(cfg, simulator=None) -> None:
    from .httpd import HttpServer
    from .store import Store
    from .tuner import Tuner

    store = Store(os.path.join(cfg.data_dir, "state.json"))
    tuner = Tuner(cfg, store)
    server = HttpServer(tuner, cfg.host, cfg.port)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(sig, stop.set)
    await tuner.start()
    await server.start()
    logging.info("belt tuner %s ready (Klipper socket: %s)",
                 __version__, cfg.socket)
    try:
        await stop.wait()
    finally:
        logging.info("shutting down")
        await server.stop()
        await tuner.close()
        if simulator is not None:
            await simulator.stop()


def cmd_serve(args) -> int:
    cfg = _load(args)
    _setup_logging(args.verbose, cfg.log_file)
    asyncio.run(_serve(cfg))
    return 0


def cmd_demo(args) -> int:
    """Service plus simulated printer in one process; no hardware needed."""
    from .simulator import SimPrinter

    _setup_logging(args.verbose)
    tmp = tempfile.mkdtemp(prefix="belt-tuner-demo-")
    cfg = load_config(args.config, None)
    cfg.socket = os.path.join(tmp, "klippy.sock")
    cfg.data_dir = os.path.join(tmp, "data")
    cfg.host = args.host or "127.0.0.1"
    cfg.port = args.port or cfg.port

    async def main() -> None:
        sim = SimPrinter(cfg.socket, time_scale=4.0, fan_tone=args.fan_tone)
        await sim.start()
        logging.warning("DEMO MODE: the printer and all readings are simulated")
        task = None
        if args.auto_pluck > 0:
            async def plucker() -> None:
                import numpy as np
                rng = np.random.default_rng(0)
                freq = args.freq
                while True:
                    await asyncio.sleep(args.auto_pluck)
                    if sim.active_streams and not sim.busy:
                        sim.pluck(freq + float(rng.normal(0, 0.15)), amp=args.amp)
                        if (args.until - freq) * args.drift > 0:
                            freq += args.drift
            task = asyncio.ensure_future(plucker())
        try:
            await _serve(cfg, sim)
        finally:
            if task is not None:
                task.cancel()

    asyncio.run(main())
    return 0


def cmd_simulate(args) -> int:
    from .simulator import run_forever

    _setup_logging(args.verbose)
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(run_forever(os.path.expanduser(args.socket),
                                auto_pluck=args.auto_pluck, freq=args.freq,
                                drift=args.drift, until=args.until,
                                amp=args.amp,
                                fan_tone=args.fan_tone, homed=args.homed))
    return 0


def cmd_check(args) -> int:
    """Connect to Klipper and report what the tuner would use."""
    from .klippy import (KlippyConnection, KlippyError, accel_endpoint,
                         find_accel_chips, pick_accel_chip)

    cfg = _load(args)

    async def main() -> int:
        conn = KlippyConnection(cfg.socket, version=__version__)
        try:
            info = await conn.connect()
        except KlippyError as e:
            print("FAIL  %s" % e)
            return 1
        try:
            print("OK    connected to %s" % cfg.socket)
            print("      Klipper %s, state: %s" % (
                info.get("software_version", "?"), info.get("state")))
            if info.get("state") != "ready":
                print("FAIL  Klipper is not ready: %s"
                      % (info.get("state_message") or "").strip())
                return 1
            res = await conn.request(
                "objects/query", {"objects": {"configfile": ["settings"]}})
            settings = res["status"]["configfile"]["settings"]
            chips = find_accel_chips(settings)
            print("      accelerometers in config: %s" % (", ".join(chips) or "none"))
            chip = pick_accel_chip(settings, cfg.accel_chip)
            if chip is None:
                print("FAIL  no usable accelerometer (accel_chip: %s)"
                      % cfg.accel_chip)
                return 1
            endpoint, sensor = accel_endpoint(chip)
            print("OK    would use [%s] via %s (sensor=%s)"
                  % (chip, endpoint, sensor))
            if args.stream > 0:
                count = [0]

                def on_data(params: dict) -> None:
                    count[0] += len(params.get("data") or [])

                conn.on("check", on_data)
                await conn.request(endpoint, {
                    "sensor": sensor, "response_template": {"key": "check"}})
                await asyncio.sleep(args.stream)
                rate = count[0] / args.stream
                print("%s  received %d samples in %.1f s (%.0f Hz)" % (
                    "OK  " if count[0] else "FAIL", count[0], args.stream, rate))
                return 0 if count[0] else 1
            return 0
        except KlippyError as e:
            print("FAIL  %s" % e)
            return 1
        finally:
            await conn.close()

    return asyncio.run(main())


def cmd_record(args) -> int:
    """Record raw accelerometer data to a file for offline analysis."""
    import numpy as np

    from .capture import save_capture
    from .klippy import (KlippyConnection, KlippyError, accel_endpoint,
                         pick_accel_chip)

    cfg = _load(args)

    async def main() -> int:
        conn = KlippyConnection(cfg.socket, version=__version__)
        chunks = []
        try:
            await conn.connect()
            res = await conn.request(
                "objects/query", {"objects": {"configfile": ["settings"]}})
            chip = pick_accel_chip(res["status"]["configfile"]["settings"],
                                   cfg.accel_chip)
            if chip is None:
                print("no accelerometer found")
                return 1
            endpoint, sensor = accel_endpoint(chip)
            conn.on("rec", lambda p: chunks.append(p.get("data") or []))
            await conn.request(endpoint, {
                "sensor": sensor, "response_template": {"key": "rec"}})
            print("recording %.0f s from [%s] ..." % (args.seconds, chip))
            await asyncio.sleep(args.seconds)
        except KlippyError as e:
            print("FAIL  %s" % e)
            return 1
        finally:
            await conn.close()
        rows = [r for c in chunks for r in c]
        if not rows:
            print("no samples received")
            return 1
        arr = np.asarray(rows, dtype=float)
        save_capture(args.output, arr[:, 0], arr[:, 1:4],
                     {"version": __version__, "chip": chip})
        print("wrote %s (%d samples)" % (args.output, arr.shape[0]))
        return 0

    return asyncio.run(main())


def cmd_replay(args) -> int:
    """Run the detector over a recording and print what it would report."""
    from .capture import load_capture
    from .dsp import run_offline

    cfg = load_config(args.config, None).detector
    cfg = dataclasses.replace(cfg, history=100000)
    lo, hi = (float(v) for v in args.band.split("-"))
    cfg.band_lo, cfg.band_hi = lo, hi
    for item in args.set or []:
        name, _, value = item.partition("=")
        setattr(cfg, name, coerce_detector_value(name, value))
    cfg.validate()
    t, xyz, meta = load_capture(args.file)
    analyses, plucks = run_offline(t, xyz, cfg)
    span = float(t[-1] - t[0]) if t.size > 1 else 0.0
    print("%s: %d samples, %.1f s, %.1f Hz; band %.0f-%.0f Hz"
          % (args.file, t.size, span, (t.size - 1) / span if span else 0, lo, hi))
    if args.windows:
        print("%8s %-11s %8s %6s %6s %6s %5s  %s" % (
            "t", "state", "freq", "snr", "prom", "conc", "bw", "rejected for"))
        for a in analyses:
            if a.state in ("calibrating", "quiet") and not args.all:
                continue
            print("%8.2f %-11s %8s %6.1f %6.1f %5.0f%% %5.1f  %s" % (
                a.t - t[0], a.state,
                "-" if a.freq is None else "%.2f" % a.freq, a.snr_db,
                a.prominence_db, 100 * a.concentration, a.bandwidth_hz,
                ",".join(a.reasons)))
    print("%d pluck(s):" % len(plucks))
    for p in plucks:
        print("  t=%7.2f s  %7.2f Hz  concentration %3.0f%%  snr %4.1f dB  "
              "windows %d  onset %s" % (p.t - t[0], p.freq,
                                        100 * p.concentration, p.snr_db,
                                        p.windows, "yes" if p.onset else "no"))
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        prog="belt-tuner", description="Vang: live accelerometer belt tuner for Klipper")
    ap.add_argument("--version", action="version", version=__version__)
    sub = ap.add_subparsers(dest="command", required=True)

    def common(p, data=True):
        p.add_argument("-v", "--verbose", action="store_true")
        p.add_argument("-c", "--config", help="path to belt_tuner.conf")
        if data:
            p.add_argument("-d", "--data-path", default=None,
                           help="printer data folder, e.g. ~/printer_data")
            p.add_argument("--socket", help="Klipper API socket path")

    p = sub.add_parser("serve", help="run the tuner service")
    common(p)
    p.add_argument("--host")
    p.add_argument("--port", type=int)
    p.set_defaults(func=cmd_serve)

    def sim_opts(p):
        p.add_argument("--auto-pluck", type=float, default=0.0, metavar="SEC",
                       help="pluck automatically every SEC seconds")
        p.add_argument("--freq", type=float, default=104.0)
        p.add_argument("--drift", type=float, default=0.0,
                       help="Hz added to the frequency after each pluck")
        p.add_argument("--until", type=float, default=110.0, metavar="HZ",
                       help="frequency at which the drift stops")
        p.add_argument("--amp", type=float, default=600.0)
        p.add_argument("--fan-tone", type=float, default=0.0, metavar="HZ",
                       help="steady tone while the motors are on")

    p = sub.add_parser("demo", help="service + simulated printer (no hardware)")
    common(p, data=False)
    p.add_argument("--host")
    p.add_argument("--port", type=int)
    sim_opts(p)
    p.set_defaults(func=cmd_demo)

    p = sub.add_parser("simulate", help="simulated Klipper API socket only")
    p.add_argument("-v", "--verbose", action="store_true")
    p.add_argument("--socket", required=True)
    p.add_argument("--homed", action="store_true")
    sim_opts(p)
    p.set_defaults(func=cmd_simulate)

    p = sub.add_parser("check", help="test the connection to Klipper")
    common(p)
    p.add_argument("--stream", type=float, default=0.0, metavar="SEC",
                   help="also read the accelerometer for SEC seconds")
    p.set_defaults(func=cmd_check)

    p = sub.add_parser("record", help="record raw accelerometer data")
    common(p)
    p.add_argument("--seconds", type=float, default=15.0)
    p.add_argument("output", help="output file (.npz)")
    p.set_defaults(func=cmd_record)

    p = sub.add_parser("replay", help="run the detector over a recording")
    p.add_argument("-c", "--config", help="path to belt_tuner.conf")
    p.add_argument("--band", default="60-220", help="search band in Hz")
    p.add_argument("--set", action="append", metavar="OPTION=VALUE",
                   help="override a [detector] option (repeatable)")
    p.add_argument("--windows", action="store_true",
                   help="list analysis windows that saw something")
    p.add_argument("--all", action="store_true",
                   help="with --windows, list quiet windows too")
    p.add_argument("file", help=".npz capture or Klipper raw-data .csv")
    p.set_defaults(func=cmd_replay)

    args = ap.parse_args(argv)
    if getattr(args, "data_path", None) is None and args.command in (
            "serve", "check", "record"):
        args.data_path = "~/printer_data"
    try:
        return int(args.func(args) or 0)
    except ConfigError as e:
        print("Configuration error: %s" % e, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
