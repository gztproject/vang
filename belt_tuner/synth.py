# SPDX-License-Identifier: GPL-3.0-or-later
"""Synthetic accelerometer signals.

Used by the unit tests and by the built-in Klipper simulator.  Nothing in
here has been fitted to a real recording: the noise model follows the ADXL345
datasheet (quantisation step and noise density at 3200 Hz) and the pluck model
is a plain damped sinusoid.  Results obtained with these signals are
*simulated* validation, not printer validation.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import List, Optional, Sequence, Tuple

import numpy as np

FREEFALL = 9806.65  # mm/s^2
# Klipper reports ADXL345 samples in mm/s^2 with these scale factors.
ADXL345_LSB_XY = 0.003774 * FREEFALL
ADXL345_LSB_Z = 0.003906 * FREEFALL
# Datasheet noise is ~0.75 LSB rms (X/Y) at 100 Hz output rate and scales with
# the square root of the bandwidth, i.e. about 4 LSB rms at 3200 Hz.
ADXL345_NOISE_RMS = 4.0 * ADXL345_LSB_XY


@dataclass
class Pluck:
    """A plucked belt span: a damped sinusoid with a short broadband attack."""

    t0: float
    freq: float
    amp: float = 600.0          # initial amplitude, mm/s^2
    tau: float = 0.15           # amplitude decay time constant, s
    gains: Tuple[float, float, float] = (0.6, 0.7, 0.4)
    harmonic: float = 0.15      # relative amplitude of the 2nd harmonic
    attack: float = 0.5         # relative amplitude of the attack burst

    def end(self) -> float:
        return self.t0 + 10.0 * self.tau


@dataclass
class Knock:
    """A broadband mechanical disturbance (bumping the frame or toolhead)."""

    t0: float
    amp: float = 3000.0
    tau: float = 0.03
    # A knock also rings a few heavily damped structural modes.
    modes: Tuple[Tuple[float, float, float], ...] = (
        (47.0, 0.25, 0.06), (163.0, 0.3, 0.04), (268.0, 0.3, 0.03),
        (431.0, 0.4, 0.03),
    )

    def end(self) -> float:
        return self.t0 + 0.8


@dataclass
class Tone:
    """A stationary narrowband source such as a fan."""

    freq: float
    amp: float = 120.0
    t_start: float = -math.inf
    t_end: float = math.inf
    gains: Tuple[float, float, float] = (0.5, 0.5, 0.7)


@dataclass
class Scene:
    """A collection of signal sources that can be rendered at any time."""

    noise_rms: float = ADXL345_NOISE_RMS
    gravity: Tuple[float, float, float] = (0.0, 0.0, FREEFALL)
    quantize: bool = True
    seed: int = 1
    plucks: List[Pluck] = field(default_factory=list)
    knocks: List[Knock] = field(default_factory=list)
    tones: List[Tone] = field(default_factory=list)

    def __post_init__(self) -> None:
        self._rng = np.random.default_rng(self.seed)

    # -- composition helpers -------------------------------------------
    def pluck(self, t0: float, freq: float, **kw) -> Pluck:
        p = Pluck(t0=t0, freq=freq, **kw)
        self.plucks.append(p)
        return p

    def knock(self, t0: float, **kw) -> Knock:
        k = Knock(t0=t0, **kw)
        self.knocks.append(k)
        return k

    def tone(self, freq: float, **kw) -> Tone:
        tn = Tone(freq=freq, **kw)
        self.tones.append(tn)
        return tn

    def prune(self, now: float) -> None:
        """Forget sources that can no longer contribute (for long runs)."""
        self.plucks = [p for p in self.plucks if p.end() > now]
        self.knocks = [k for k in self.knocks if k.end() > now]
        self.tones = [tn for tn in self.tones if tn.t_end > now]

    # -- rendering -----------------------------------------------------
    def render(self, t: np.ndarray) -> np.ndarray:
        """Return an (N, 3) array of accelerations in mm/s^2 for times t."""
        t = np.asarray(t, dtype=float)
        n = t.shape[0]
        out = np.zeros((n, 3))
        if n == 0:
            return out
        out += np.asarray(self.gravity)[None, :]
        if self.noise_rms > 0:
            out += self._rng.normal(0.0, self.noise_rms, size=(n, 3))
        t_lo, t_hi = float(t[0]), float(t[-1])
        for tn in self.tones:
            if tn.t_end < t_lo or tn.t_start > t_hi:
                continue
            m = (t >= tn.t_start) & (t <= tn.t_end)
            s = tn.amp * np.sin(2 * math.pi * tn.freq * t) * m
            out += s[:, None] * np.asarray(tn.gains)[None, :]
        for p in self.plucks:
            if p.end() < t_lo or p.t0 > t_hi:
                continue
            dt = t - p.t0
            m = dt >= 0
            d = np.where(m, dt, 0.0)
            s = p.amp * np.exp(-d / p.tau) * np.sin(2 * math.pi * p.freq * d)
            if p.harmonic:
                s += (p.amp * p.harmonic * np.exp(-d / (0.6 * p.tau))
                      * np.sin(2 * math.pi * 2 * p.freq * d))
            s *= m
            out += s[:, None] * np.asarray(p.gains)[None, :]
            if p.attack:
                burst = (p.amp * p.attack * np.exp(-d / 0.006)[:, None]
                         * self._rng.normal(0.0, 1.0, size=(n, 3)))
                out += burst * m[:, None]
        for k in self.knocks:
            if k.end() < t_lo or k.t0 > t_hi:
                continue
            dt = t - k.t0
            m = dt >= 0
            d = np.where(m, dt, 0.0)
            burst = (k.amp * np.exp(-d / k.tau)[:, None]
                     * self._rng.normal(0.0, 1.0, size=(n, 3)))
            out += burst * m[:, None]
            for freq, rel, tau in k.modes:
                s = (k.amp * rel * np.exp(-d / tau)
                     * np.sin(2 * math.pi * freq * d)) * m
                out += s[:, None] * np.array([0.7, 0.5, 0.5])[None, :]
        if self.quantize:
            lsb = np.array([ADXL345_LSB_XY, ADXL345_LSB_XY, ADXL345_LSB_Z])
            out = np.round(out / lsb[None, :]) * lsb[None, :]
        return out


def timebase(duration: float, fs: float = 3200.0, t0: float = 0.0) -> np.ndarray:
    """Sample times for a stream of the given duration and true sample rate."""
    n = int(round(duration * fs))
    return t0 + np.arange(n) / fs


def render_scene(scene: Scene, duration: float, fs: float = 3200.0,
                 t0: float = 0.0, chunk_s: float = 1.0
                 ) -> Tuple[np.ndarray, np.ndarray]:
    """Render a whole scene, chunked so memory use stays small."""
    t = timebase(duration, fs, t0)
    step = max(1, int(chunk_s * fs))
    parts = [scene.render(t[i:i + step]) for i in range(0, t.size, step)]
    xyz = np.concatenate(parts) if parts else np.zeros((0, 3))
    return t, xyz


def pluck_amp_for_concentration(target: float, tau: float = 0.15,
                                noise_rms: float = ADXL345_NOISE_RMS,
                                gains: Sequence[float] = (0.6, 0.7, 0.4),
                                band_hz: float = 280.0, fs: float = 3200.0,
                                window_s: float = 0.8) -> float:
    """Rough pluck amplitude that yields a given spectral concentration.

    Only used to place synthetic plucks in the same regime as the real ones
    (26-43 % on the test printer); the estimate ignores the attack burst and
    window alignment, so treat it as a starting point.
    """
    # Noise power inside the reference band, all three axes.
    noise_band = 3.0 * noise_rms ** 2 * band_hz / (fs / 2.0)
    # Hann-weighted mean power of a decaying sinusoid that starts a quarter
    # of the way into the window (close to the best-aligned window).
    n = int(window_s * fs)
    tt = np.arange(n) / fs
    w = np.hanning(n)
    start = 0.3 * window_s
    d = np.clip(tt - start, 0.0, None)
    env = np.where(tt >= start, np.exp(-d / tau), 0.0)
    unit = float(np.sum((w * env) ** 2) / np.sum(w ** 2)) * 0.5
    g2 = float(np.sum(np.square(gains)))
    want = target / (1.0 - target) * noise_band
    return math.sqrt(want / (unit * g2))
