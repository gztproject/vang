# SPDX-License-Identifier: GPL-3.0-or-later
"""Configuration file handling (``belt_tuner.conf``).

The file is optional: every option has a default.  It is only ever read by
the service; values changed from the user interface are kept separately in
``state.json`` (see ``store.py``) so this file stays hand-editable.
"""
from __future__ import annotations

import configparser
import dataclasses
import os
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from .dsp import DetectorConfig

MODES = ("coarse", "medium", "fine")


class ConfigError(Exception):
    pass


@dataclass
class Kind:
    """A family of belts that share targets and search bands."""

    id: str
    label: str
    belts: List[Tuple[str, str]]              # (id, label)
    target: float                             # Hz at ``span`` mm
    span: float = 150.0                       # mm, pulley centre to centre
    belt_mass: float = 8.4                    # g/m
    modes: Dict[str, Tuple[float, float]] = field(default_factory=dict)
    motors_off: bool = True                   # default for the park cycle


def default_kinds() -> Dict[str, Kind]:
    return {
        "ab": Kind("ab", "A/B belts", [("a", "A"), ("b", "B")], target=110.0,
                   belt_mass=8.4, motors_off=True,
                   modes={"coarse": (60.0, 220.0), "medium": (80.0, 150.0),
                          "fine": (90.0, 130.0)}),
        "z": Kind("z", "Z belts",
                  [("z0", "Z0"), ("z1", "Z1"), ("z2", "Z2"), ("z3", "Z3")],
                  target=140.0, belt_mass=12.6, motors_off=False,
                  modes={"coarse": (80.0, 250.0), "medium": (105.0, 185.0),
                         "fine": (120.0, 160.0)}),
        "custom": Kind("custom", "Custom belt", [("custom", "Custom")],
                       target=110.0, belt_mass=8.4, motors_off=False,
                       modes={"coarse": (60.0, 220.0), "medium": (80.0, 150.0),
                              "fine": (90.0, 130.0)}),
    }


@dataclass
class Config:
    # [server]
    host: str = "0.0.0.0"
    port: int = 7136
    # [klipper]
    socket: str = "~/printer_data/comms/klippy.sock"
    accel_chip: str = "auto"
    endpoint: str = ""                 # advanced: override the dump endpoint
    sensor: str = ""                   # advanced: override the sensor name
    # [session]
    client_timeout: float = 20.0       # stop when no client has been seen
    idle_timeout: float = 600.0        # stop this long after the last pluck
    max_duration: float = 1800.0
    reconnect_timeout: float = 120.0
    console_output: bool = False       # echo results with RESPOND
    # [tuning]
    tolerance: float = 1.0             # Hz either side of the target
    stages: Tuple[float, ...] = (-10.0, -5.0, 0.0)   # offsets from the target
    gauge_span: float = 15.0           # Hz shown either side of the target
    spectrum_lo: float = 20.0
    spectrum_hi: float = 300.0
    # [motion]
    allow_motion: bool = True
    home_gcode: str = "G28"
    motors_off_gcode: str = "M84"
    park_gcode: str = ""               # optional macro instead of a plain move
    travel_speed: float = 100.0        # mm/s
    z_speed: float = 10.0
    min_travel_z: float = 10.0         # raise to this before XY moves (0 = no)
    settle_passes: int = 2
    settle_margin: float = 30.0        # mm kept clear of the axis limits
    settle_speed: float = 150.0
    settle_z_distance: float = 30.0
    gcode_timeout: float = 300.0
    # paths (derived from --data-path unless overridden)
    data_dir: str = "~/printer_data/belt_tuner"
    log_file: str = ""
    # sub-objects
    detector: DetectorConfig = field(default_factory=DetectorConfig)
    kinds: Dict[str, Kind] = field(default_factory=default_kinds)

    def belt_ids(self) -> List[str]:
        return [b for k in self.kinds.values() for b, _ in k.belts]

    def kind_of(self, belt: str) -> Kind:
        for k in self.kinds.values():
            if any(b == belt for b, _ in k.belts):
                return k
        raise KeyError(belt)

    def belt_label(self, belt: str) -> str:
        for k in self.kinds.values():
            for b, label in k.belts:
                if b == belt:
                    return label
        raise KeyError(belt)


# Detector options that may be set in [detector] (and changed at run time).
DETECTOR_FIELDS = {f.name: f.type for f in dataclasses.fields(DetectorConfig)
                   if f.name not in ("band_lo", "band_hi", "history")}


def _parse_band(text: str, where: str) -> Tuple[float, float]:
    parts = text.replace(",", "-").replace(" ", "").split("-")
    try:
        lo, hi = float(parts[0]), float(parts[1])
    except (ValueError, IndexError):
        raise ConfigError("%s: expected 'low-high' in Hz, got '%s'" % (where, text))
    if not 0 < lo < hi:
        raise ConfigError("%s: need 0 < low < high" % where)
    return lo, hi


def coerce_detector_value(name: str, value):
    """Convert a user-supplied value to the detector field's type."""
    if name not in DETECTOR_FIELDS:
        raise ConfigError("unknown detector option '%s'" % name)
    default = getattr(DetectorConfig(), name)
    try:
        if isinstance(default, bool):
            if isinstance(value, str):
                low = value.strip().lower()
                if low in ("1", "true", "yes", "on"):
                    return True
                if low in ("0", "false", "no", "off"):
                    return False
                raise ValueError(value)
            return bool(value)
        if isinstance(default, int):
            return int(value)
        if isinstance(default, float):
            return float(value)
        return str(value).strip().lower()
    except (TypeError, ValueError):
        raise ConfigError("detector option '%s': bad value '%s'" % (name, value))


def load_config(path: Optional[str] = None, data_path: Optional[str] = None
                ) -> Config:
    """Read the configuration; a missing file simply yields the defaults."""
    cfg = Config()
    if data_path:
        base = os.path.expanduser(data_path)
        cfg.socket = os.path.join(base, "comms", "klippy.sock")
        cfg.data_dir = os.path.join(base, "belt_tuner")
        cfg.log_file = os.path.join(base, "logs", "belt-tuner.log")
        if path is None:
            path = os.path.join(base, "config", "belt_tuner.conf")
    parser = configparser.ConfigParser(delimiters=(":", "="),
                                       inline_comment_prefixes=("#", ";"),
                                       interpolation=None)
    if path and os.path.exists(os.path.expanduser(path)):
        try:
            parser.read(os.path.expanduser(path))
        except configparser.Error as e:
            raise ConfigError("cannot parse %s: %s" % (path, e))

    def section(name: str, known: Dict[str, str]) -> Dict[str, str]:
        if not parser.has_section(name):
            return {}
        items = dict(parser.items(name))
        unknown = set(items) - set(known)
        if unknown:
            raise ConfigError("[%s]: unknown option(s): %s"
                              % (name, ", ".join(sorted(unknown))))
        return items

    def apply(name: str, mapping: Dict[str, str]) -> None:
        """mapping: option name in the file -> attribute on Config."""
        for opt, raw in section(name, mapping).items():
            attr = mapping[opt]
            cur = getattr(cfg, attr)
            try:
                if isinstance(cur, bool):
                    val = parser.getboolean(name, opt)
                elif isinstance(cur, int):
                    val = int(raw)
                elif isinstance(cur, float):
                    val = float(raw)
                elif isinstance(cur, tuple):
                    val = tuple(float(v) for v in raw.replace(",", " ").split())
                else:
                    val = raw.strip()
            except ValueError:
                raise ConfigError("[%s] %s: bad value '%s'" % (name, opt, raw))
            setattr(cfg, attr, val)

    apply("server", {"host": "host", "port": "port"})
    apply("klipper", {"socket": "socket", "accel_chip": "accel_chip",
                      "endpoint": "endpoint", "sensor": "sensor"})
    apply("session", {"client_timeout": "client_timeout",
                      "idle_timeout": "idle_timeout",
                      "max_duration": "max_duration",
                      "reconnect_timeout": "reconnect_timeout",
                      "console_output": "console_output"})
    apply("tuning", {"tolerance": "tolerance", "stages": "stages",
                     "gauge_span": "gauge_span", "spectrum_lo": "spectrum_lo",
                     "spectrum_hi": "spectrum_hi"})
    apply("motion", {k: k for k in (
        "allow_motion", "home_gcode", "motors_off_gcode", "park_gcode",
        "travel_speed", "z_speed", "min_travel_z", "settle_passes",
        "settle_margin", "settle_speed", "settle_z_distance", "gcode_timeout")})
    apply("paths", {"data_dir": "data_dir", "log_file": "log_file"})

    for opt, raw in section("detector", {k: k for k in DETECTOR_FIELDS}).items():
        setattr(cfg.detector, opt, coerce_detector_value(opt, raw))

    kind_opts = {"label": "", "target": "", "span": "", "belt_mass": "",
                 "motors_off": "", "coarse": "", "medium": "", "fine": ""}
    for kid, kind in cfg.kinds.items():
        name = "belts %s" % kid
        given = section(name, kind_opts)
        default_target = kind.target
        for opt, raw in given.items():
            try:
                if opt == "label":
                    kind.label = raw.strip()
                elif opt == "motors_off":
                    kind.motors_off = parser.getboolean(name, opt)
                elif opt in MODES:
                    kind.modes[opt] = _parse_band(raw, "[%s] %s" % (name, opt))
                else:
                    setattr(kind, opt, float(raw))
            except ValueError:
                raise ConfigError("[%s] %s: bad value '%s'" % (name, opt, raw))
        if kind.target > 0 and kind.target != default_target:
            # A different target moves the search ranges with it, unless
            # the file sets them itself.
            factor = kind.target / default_target
            for mode in MODES:
                if mode not in given:
                    lo, hi = kind.modes[mode]
                    kind.modes[mode] = (round(lo * factor, 1),
                                        round(hi * factor, 1))
    known_sections = {"server", "klipper", "session", "tuning", "motion",
                      "paths", "detector"} | {"belts %s" % k for k in cfg.kinds}
    stray = [s for s in parser.sections() if s not in known_sections]
    if stray:
        raise ConfigError("unknown section(s): %s"
                          % ", ".join("[%s]" % s for s in stray))

    cfg.socket = os.path.expanduser(cfg.socket)
    cfg.data_dir = os.path.expanduser(cfg.data_dir)
    cfg.log_file = os.path.expanduser(cfg.log_file) if cfg.log_file else ""
    validate(cfg)
    return cfg


def validate(cfg: Config) -> None:
    if not 1 <= cfg.port <= 65535:
        raise ConfigError("[server] port must be between 1 and 65535")
    if cfg.tolerance <= 0:
        raise ConfigError("[tuning] tolerance must be positive")
    if not cfg.stages:
        raise ConfigError("[tuning] stages must list at least one offset")
    if cfg.gauge_span <= cfg.tolerance:
        raise ConfigError("[tuning] gauge_span must exceed tolerance")
    if not 0 < cfg.spectrum_lo < cfg.spectrum_hi:
        raise ConfigError("[tuning] need 0 < spectrum_lo < spectrum_hi")
    for name in ("travel_speed", "z_speed", "settle_speed", "gcode_timeout"):
        if getattr(cfg, name) <= 0:
            raise ConfigError("[motion] %s must be positive" % name)
    if cfg.settle_passes < 0 or cfg.settle_margin < 0:
        raise ConfigError("[motion] settle options must not be negative")
    for kind in cfg.kinds.values():
        if kind.target <= 0 or kind.span <= 0 or kind.belt_mass <= 0:
            raise ConfigError("[belts %s]: target, span and belt_mass must be "
                              "positive" % kind.id)
        for mode in MODES:
            if mode not in kind.modes:
                raise ConfigError("[belts %s]: missing %s band" % (kind.id, mode))
    try:
        cfg.detector.validate()
    except ValueError as e:
        raise ConfigError("[detector] %s" % e)
