# SPDX-License-Identifier: GPL-3.0-or-later
"""Reading and writing raw accelerometer recordings.

Two formats are understood:

* ``.npz`` files written by the tuner (arrays ``t`` and ``xyz`` plus a JSON
  ``meta`` string), and
* the CSV files Klipper itself writes for ``ACCELEROMETER_MEASURE`` and
  ``TEST_RESONANCES ... OUTPUT=raw_data`` (``#time,accel_x,accel_y,accel_z``).
"""
from __future__ import annotations

import json
from typing import Tuple

import numpy as np


def load_capture(path: str) -> Tuple[np.ndarray, np.ndarray, dict]:
    """Return (times, xyz, metadata) for a recording."""
    if path.lower().endswith(".npz"):
        with np.load(path, allow_pickle=False) as data:
            t = np.asarray(data["t"], dtype=float)
            xyz = np.asarray(data["xyz"], dtype=float)
            meta = {}
            if "meta" in data.files:
                try:
                    meta = json.loads(str(data["meta"]))
                except ValueError:
                    meta = {}
        return t, xyz, meta
    arr = np.loadtxt(path, delimiter=",", comments="#", ndmin=2)
    if arr.shape[1] < 4:
        raise ValueError("%s: expected columns time,x,y,z" % path)
    return arr[:, 0], arr[:, 1:4], {}


def save_capture(path: str, t: np.ndarray, xyz: np.ndarray, meta: dict) -> None:
    np.savez_compressed(path, t=np.asarray(t, dtype=float),
                        xyz=np.asarray(xyz, dtype=float),
                        meta=json.dumps(meta))
