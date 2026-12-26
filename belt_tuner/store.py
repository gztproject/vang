# SPDX-License-Identifier: GPL-3.0-or-later
"""Small JSON store for things the user changes from the interface.

Holds the calibrated parking positions, per-belt targets, spans and saved
measurements, the current selection and any detector overrides.  Written
atomically so a power cut cannot leave a half-written file behind.
"""
from __future__ import annotations

import json
import logging
import os
import tempfile
from typing import Any, Dict, Optional

log = logging.getLogger(__name__)

SCHEMA = 1


class Store:
    def __init__(self, path: Optional[str]):
        self.path = path
        self.data: Dict[str, Any] = {"schema": SCHEMA}
        self.load()

    def load(self) -> None:
        if not self.path or not os.path.exists(self.path):
            return
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, dict):
                raise ValueError("top level is not an object")
        except (OSError, ValueError) as e:
            # Keep the unreadable file for inspection and start clean.
            log.error("cannot read %s (%s); starting with defaults", self.path, e)
            try:
                os.replace(self.path, self.path + ".corrupt")
            except OSError:
                pass
            return
        self.data = data
        self.data.setdefault("schema", SCHEMA)

    def save(self) -> None:
        if not self.path:
            return
        directory = os.path.dirname(self.path) or "."
        try:
            os.makedirs(directory, exist_ok=True)
            fd, tmp = tempfile.mkstemp(prefix=".state-", dir=directory)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(self.data, f, indent=2, sort_keys=True)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self.path)
        except OSError as e:
            log.error("cannot write %s: %s", self.path, e)

    # convenience accessors ------------------------------------------------
    def get(self, key: str, default: Any = None) -> Any:
        return self.data.get(key, default)

    def set(self, key: str, value: Any) -> None:
        self.data[key] = value
        self.save()

    def section(self, key: str) -> Dict[str, Any]:
        sec = self.data.get(key)
        if not isinstance(sec, dict):
            sec = self.data[key] = {}
        return sec
