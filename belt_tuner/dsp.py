# SPDX-License-Identifier: GPL-3.0-or-later
"""Streaming pluck detector (pure NumPy, no I/O).

Pipeline, per analysis window (default 0.8 s, hopped every 0.2 s):

1. remove DC, apply a Hann window, zero-pad to ``nfft`` and FFT each axis;
2. sum the power of the three axes into one spectrum;
3. find the dominant peak inside the search band, measured as excess over a
   per-bin background spectrum learned from quiet windows;
4. gate the peak on signal-to-background ratio, prominence and *spectral
   concentration* (energy within +-5 Hz of the peak divided by the energy
   between 20 and 300 Hz);
5. group consecutive valid windows into one *pluck event*, so that the
   overlapping windows that all see the same pluck yield one measurement.

Steps 1-4 are the approach validated on a Voron 2.4 with an ADXL345.  The
per-bin background, the event grouping and the onset detector were added
afterwards and have only been exercised on synthetic data so far.
"""
from __future__ import annotations

import math
from collections import deque
from dataclasses import asdict, dataclass, field
from typing import Deque, List, Optional, Tuple

import numpy as np

TINY = 1e-12


def _db(x: float) -> float:
    return 10.0 * math.log10(max(float(x), TINY))


@dataclass
class DetectorConfig:
    # --- analysis window ---------------------------------------------
    window_s: float = 0.8
    hop_s: float = 0.2
    nfft: int = 8192
    axes: str = "xyz"                   # accelerometer axes to include
    # --- search band (set per belt / tuning mode) ----------------------
    band_lo: float = 60.0
    band_hi: float = 220.0
    # --- gates ---------------------------------------------------------
    conc_lo: float = 20.0
    conc_hi: float = 300.0
    conc_half_width: float = 5.0
    min_concentration: float = 0.25
    min_snr_db: float = 9.0
    min_prominence_db: float = 9.0
    max_bandwidth_hz: float = 0.0       # 0 disables the gate
    require_onset: bool = False
    # --- background noise ---------------------------------------------
    calib_windows: int = 8              # windows needed before listening
    noise_windows: int = 12             # windows in the rolling background
    noise_smooth_hz: float = 1.0        # +- max filter across frequency
    auto_recalibrate: bool = True
    # --- transient (onset) detector -----------------------------------
    onset_frame_s: float = 0.08
    onset_hop_s: float = 0.02
    onset_ratio_db: float = 4.0         # envelope above its quiet baseline
    onset_rise_db: float = 3.0          # envelope above ~0.1 s earlier
    onset_refractory_s: float = 0.25
    # --- pluck events --------------------------------------------------
    event_decline_db: float = 4.0       # peak drop that closes an event
    replk_rise_db: float = 2.5          # peak rise that starts a new one
    replk_freq_hz: float = 3.0          # or a peak this far from the last
    max_event_s: float = 2.5            # longer than this is not a pluck
    # --- housekeeping --------------------------------------------------
    buffer_s: float = 4.0
    history: int = 300                  # analysis windows kept for diagnostics

    def validate(self) -> None:
        if not 0.1 <= self.window_s <= 4.0:
            raise ValueError("window_s must be between 0.1 and 4 s")
        if not 0.02 <= self.hop_s <= self.window_s:
            raise ValueError("hop_s must be between 0.02 s and window_s")
        if self.nfft < 256 or self.nfft & (self.nfft - 1):
            raise ValueError("nfft must be a power of two >= 256")
        if not self.axes or set(self.axes) - set("xyz"):
            raise ValueError("axes must be a non-empty subset of 'xyz'")
        if not 0 < self.band_lo < self.band_hi:
            raise ValueError("search band must satisfy 0 < lo < hi")
        if not 0 < self.conc_lo < self.conc_hi:
            raise ValueError("concentration band must satisfy 0 < lo < hi")
        if not 0.0 < self.min_concentration < 1.0:
            raise ValueError("min_concentration must be between 0 and 1")
        if self.calib_windows < 2 or self.noise_windows < self.calib_windows:
            raise ValueError("need 2 <= calib_windows <= noise_windows")
        if self.buffer_s < self.window_s + 0.5:
            raise ValueError("buffer_s must exceed window_s by 0.5 s")


@dataclass
class Pluck:
    """One independent pluck (possibly still provisional)."""

    id: int
    t: float                 # stream time of the representative window
    freq: float
    concentration: float
    snr_db: float
    prominence_db: float
    peak_db: float
    bandwidth_hz: float
    windows: int             # valid analysis windows merged into this pluck
    spread_hz: float         # max - min frequency across those windows
    onset: bool              # a transient was seen at the start
    quality: float           # 0..1, for display only
    final: bool = False

    def to_dict(self) -> dict:
        d = asdict(self)
        for k in ("t", "freq", "snr_db", "prominence_db", "peak_db",
                  "bandwidth_hz", "spread_hz"):
            d[k] = round(d[k], 3)
        d["concentration"] = round(d["concentration"], 4)
        d["quality"] = round(d["quality"], 3)
        return d


@dataclass
class Analysis:
    """Result of one analysis window."""

    seq: int
    t: float                              # stream time at the window end
    fs: float
    state: str                            # calibrating|quiet|rejected|valid|
    #                                       trailing|sustained
    freq: Optional[float] = None
    peak_db: float = 0.0
    snr_db: float = 0.0
    prominence_db: float = 0.0
    concentration: float = 0.0
    bandwidth_hz: float = 0.0
    level_db: float = 0.0                 # envelope above quiet baseline
    onset: bool = False                   # transient inside this window
    valid: bool = False
    reasons: List[str] = field(default_factory=list)
    peaks: List[Tuple[float, float]] = field(default_factory=list)
    top_concentration: float = 0.0        # concentration around peaks[0]
    axis_share: Tuple[float, float, float] = (0.0, 0.0, 0.0)  # of peak power
    pluck: Optional[Pluck] = None         # pluck finalised by this window
    provisional: Optional[Pluck] = None   # pluck still being tracked

    def to_dict(self) -> dict:
        return {
            "seq": self.seq,
            "t": round(self.t, 3),
            "state": self.state,
            "freq": None if self.freq is None else round(self.freq, 2),
            "peak_db": round(self.peak_db, 1),
            "snr_db": round(self.snr_db, 1),
            "prominence_db": round(self.prominence_db, 1),
            "concentration": round(self.concentration, 3),
            "bandwidth_hz": round(self.bandwidth_hz, 2),
            "level_db": round(self.level_db, 1),
            "onset": self.onset,
            "valid": self.valid,
            "reasons": list(self.reasons),
            "peaks": [[round(f, 1), round(d, 1)] for f, d in self.peaks],
            "top_concentration": round(self.top_concentration, 3),
            "axis_share": [round(v, 2) for v in self.axis_share],
        }


def quality_score(concentration: float, snr_db: float,
                  cfg: DetectorConfig) -> float:
    """Map gate margins to a 0..1 display score (not used for gating)."""
    c0 = cfg.min_concentration
    c = (concentration - c0) / max(0.6 - c0, 1e-6)
    s = (snr_db - cfg.min_snr_db) / max(30.0 - cfg.min_snr_db, 1e-6)
    return float(min(1.0, max(0.0, 0.6 * min(max(c, 0.0), 1.0)
                              + 0.4 * min(max(s, 0.0), 1.0))))


class _Event:
    """Bookkeeping for the pluck currently being tracked."""

    __slots__ = ("id", "t0", "wins", "best", "onset")

    def __init__(self, ev_id: int, first: Analysis, onset: bool):
        self.id = ev_id
        self.t0 = first.t
        self.wins: List[Analysis] = [first]
        self.best = first
        self.onset = onset

    def add(self, a: Analysis) -> None:
        self.wins.append(a)
        if a.peak_db > self.best.peak_db:
            self.best = a


class Detector:
    """Feed accelerometer batches in, get analysis windows and plucks out."""

    def __init__(self, cfg: Optional[DetectorConfig] = None):
        self.cfg = cfg or DetectorConfig()
        self.cfg.validate()
        self.plucks: Deque[Pluck] = deque(maxlen=64)
        self.history: Deque[Analysis] = deque(maxlen=self.cfg.history)
        self._pluck_seq = 0
        self._seq = 0
        self.recalibrations = 0
        self.gaps = 0
        self.reset()

    # ------------------------------------------------------------------
    # public control
    # ------------------------------------------------------------------
    def reset(self) -> None:
        """Forget all samples, the background model and any open event."""
        self._t = np.empty(0)
        self._xyz = np.empty((0, 3))
        self._pend_t = np.empty(0)
        self._pend_xyz = np.empty((0, 3))
        self._last_t: Optional[float] = None
        self._n_total = 0
        self._fs_nom: Optional[float] = None
        self.fs = 0.0
        self._since = 0
        self._env: Deque[float] = deque(maxlen=160)
        self._env_next = 0
        self._onsets: Deque[float] = deque(maxlen=64)
        self._env_base = 0.0
        self.level_db = 0.0
        self.last: Optional[Analysis] = None
        self.spectrum: Optional[Tuple[np.ndarray, np.ndarray]] = None
        self._reset_noise()

    def recalibrate(self) -> None:
        """Relearn the background spectrum from scratch."""
        self._reset_noise()
        self.recalibrations += 1

    def set_band(self, lo: float, hi: float) -> None:
        if not 0 < lo < hi:
            raise ValueError("search band must satisfy 0 < lo < hi")
        self.cfg.band_lo, self.cfg.band_hi = float(lo), float(hi)
        self._abort_event()

    @property
    def calibrated(self) -> bool:
        return self._noise is not None

    @property
    def calib_progress(self) -> float:
        if self._noise is not None:
            return 1.0
        return min(1.0, len(self._noise_ring) / float(self.cfg.calib_windows))

    @property
    def noise(self) -> Optional[np.ndarray]:
        return self._noise

    # ------------------------------------------------------------------
    # feeding
    # ------------------------------------------------------------------
    def feed(self, t, xyz) -> List[Analysis]:
        """Append samples (times in seconds, accelerations in mm/s^2).

        Samples are processed in fixed internal blocks, so the result does
        not depend on how the caller happens to batch them.
        """
        t = np.asarray(t, dtype=float).reshape(-1)
        xyz = np.asarray(xyz, dtype=float).reshape(-1, 3)
        if t.size != xyz.shape[0]:
            raise ValueError("t and xyz must have the same length")
        out: List[Analysis] = []
        if t.size == 0:
            return out
        # Split the batch wherever samples are missing or time runs backwards.
        limit = max(5.0 / self._fs_nom, 0.005) if self._fs_nom else 0.02
        steps = np.diff(t, prepend=self._last_t if self._last_t is not None
                        else t[0])
        breaks = np.nonzero((steps > limit) | (steps < 0))[0].tolist()
        start = 0
        for brk in breaks + [t.size]:
            if brk > start:
                out.extend(self._feed_run(t[start:brk], xyz[start:brk]))
            if brk < t.size:
                self._on_gap()
            start = brk
        self._last_t = float(t[-1])
        return out

    def _feed_run(self, t: np.ndarray, xyz: np.ndarray) -> List[Analysis]:
        self._pend_t = np.concatenate((self._pend_t, t))
        self._pend_xyz = np.concatenate((self._pend_xyz, xyz))
        out: List[Analysis] = []
        if self._fs_nom is None:
            if self._pend_t.size < 64:
                return out
            self._setup_rates(self._pend_t[:64])
        n = self._chunk_n
        pos = 0
        while self._pend_t.size - pos >= n:
            out.extend(self._feed_chunk(self._pend_t[pos:pos + n],
                                        self._pend_xyz[pos:pos + n]))
            pos += n
        if pos:
            self._pend_t = self._pend_t[pos:]
            self._pend_xyz = self._pend_xyz[pos:]
        return out

    def _feed_chunk(self, t: np.ndarray, xyz: np.ndarray) -> List[Analysis]:
        self._t = np.concatenate((self._t, t))
        self._xyz = np.concatenate((self._xyz, xyz))
        self._n_total += t.size
        if self._t.size > self._buf_n:
            self._t = self._t[-self._buf_n:]
            self._xyz = self._xyz[-self._buf_n:]
        self._update_fs()
        self._process_envelope()
        self._since += t.size
        if self._since < self._hop_n or self._t.size < self._win_n:
            return []
        self._since = 0
        a = self._analyze()
        self._track(a)
        self.last = a
        self.history.append(a)
        return [a]

    # ------------------------------------------------------------------
    # internals: rates and buffers
    # ------------------------------------------------------------------
    def _setup_rates(self, t: np.ndarray) -> None:
        span = float(t[-1] - t[0])
        if span <= 0:
            raise ValueError("sample timestamps do not advance")
        fs = (t.size - 1) / span
        cfg = self.cfg
        self._fs_nom = self.fs = fs
        self._win_n = max(32, int(round(cfg.window_s * fs)))
        self._chunk_n = max(1, int(round(cfg.hop_s * fs / 2.0)))
        self._hop_n = 2 * self._chunk_n
        self._buf_n = int(round(cfg.buffer_s * fs))
        self._nfft = max(cfg.nfft, 1 << (self._win_n - 1).bit_length())
        self._win = np.hanning(self._win_n)
        self._win_pow = float(np.sum(self._win ** 2))
        f_top = max(cfg.conc_hi, cfg.band_hi) + 50.0
        self._kmax = min(self._nfft // 2,
                         int(math.ceil(f_top * self._nfft / fs)) + 1)
        # Envelope (short-time band energy) frames.
        self._frame_n = max(16, int(round(cfg.onset_frame_s * fs)))
        self._fhop_n = max(1, int(round(cfg.onset_hop_s * fs)))
        self._fwin = np.hanning(self._frame_n)
        k_lo = int(math.ceil(cfg.conc_lo * self._frame_n / fs))
        k_hi = int(math.floor(cfg.conc_hi * self._frame_n / fs))
        self._fk = (max(1, k_lo), max(max(1, k_lo) + 1, k_hi + 1))
        self._axes = sorted("xyz".index(c) for c in set(cfg.axes))

    def _update_fs(self) -> None:
        if self._t.size < max(64, int(0.5 * self._fs_nom)):
            return
        span = float(self._t[-1] - self._t[0])
        if span <= 0:
            return
        fs = (self._t.size - 1) / span
        if abs(fs - self._fs_nom) <= 0.1 * self._fs_nom:
            self.fs = fs

    def _on_gap(self) -> None:
        """Samples were lost: restart buffering but keep the noise model."""
        self.gaps += 1
        self._t = np.empty(0)
        self._xyz = np.empty((0, 3))
        self._pend_t = np.empty(0)
        self._pend_xyz = np.empty((0, 3))
        self._since = 0
        self._env.clear()
        self._env_next = self._n_total
        self._abort_event()

    # ------------------------------------------------------------------
    # internals: envelope / onset detection
    # ------------------------------------------------------------------
    def _process_envelope(self) -> None:
        cfg = self.cfg
        buf_start = self._n_total - self._t.size
        if self._env_next < buf_start:
            self._env_next = buf_start
        r_abs = 10.0 ** (cfg.onset_ratio_db / 10.0)
        r_rise = 10.0 ** (cfg.onset_rise_db / 10.0)
        k0, k1 = self._fk
        env = self._env
        # The quiet baseline moves slowly: once per batch is enough.
        base = (float(np.percentile(np.fromiter(env, float), 30))
                if len(env) >= 15 else 0.0)
        if base > 0:
            self._env_base = base
        while self._env_next + self._frame_n <= self._n_total:
            i = self._env_next - buf_start
            seg = self._xyz[i:i + self._frame_n, self._axes]
            seg = (seg - seg.mean(axis=0)) * self._fwin[:, None]
            spec = np.fft.rfft(seg, axis=0)[k0:k1]
            e = float(np.sum(spec.real ** 2 + spec.imag ** 2))
            if base > 0 and len(env) >= 15:
                tc = float(self._t[i + self._frame_n // 2])
                prev = sorted((env[-7], env[-6], env[-5], env[-4], env[-3]))[2]
                last_onset = self._onsets[-1] if self._onsets else -1e9
                if (e > base * r_abs and e > prev * r_rise
                        and tc - last_onset > cfg.onset_refractory_s):
                    self._onsets.append(tc)
                self.level_db = _db(e / base)
            env.append(e)
            self._env_next += self._fhop_n

    def _onset_between(self, t_lo: float, t_hi: float) -> bool:
        for t in reversed(self._onsets):
            if t < t_lo:
                break
            if t <= t_hi:
                return True
        return False

    # ------------------------------------------------------------------
    # internals: background noise
    # ------------------------------------------------------------------
    def _reset_noise(self) -> None:
        self._noise_ring: Deque[np.ndarray] = deque(maxlen=self.cfg.noise_windows)
        self._recent: Deque[np.ndarray] = deque(maxlen=self.cfg.noise_windows)
        self._noise: Optional[np.ndarray] = None
        self._calib_seen = 0
        self._abort_event()

    def _abort_event(self) -> None:
        self._event: Optional[_Event] = None
        self._tail: Optional[dict] = None
        self._suppress = False
        self.provisional: Optional[Pluck] = None

    def _rebuild_noise(self) -> None:
        stack = np.stack(list(self._noise_ring))
        med = np.median(stack, axis=0)
        df = self.fs / self._nfft
        h = int(round(self.cfg.noise_smooth_hz / df))
        if h > 0:
            pad = np.pad(med, h, mode="edge")
            win = np.lib.stride_tricks.sliding_window_view(pad, 2 * h + 1)
            med = win.max(axis=1)
        floor = max(float(np.median(med)) * 1e-3, TINY)
        self._noise = np.maximum(med, floor)

    # ------------------------------------------------------------------
    # internals: window analysis
    # ------------------------------------------------------------------
    def _analyze(self) -> Analysis:
        cfg = self.cfg
        fs = self.fs
        seg = self._xyz[-self._win_n:, self._axes]
        t_end = float(self._t[-1])
        x = (seg - seg.mean(axis=0)) * self._win[:, None]
        spec = np.fft.rfft(x, n=self._nfft, axis=0)[:self._kmax]
        # One-sided power spectral density per axis, then summed.
        pa = (spec.real ** 2 + spec.imag ** 2) * (2.0 / (fs * self._win_pow))
        p = pa.sum(axis=1)
        df = fs / self._nfft
        freqs = np.arange(self._kmax) * df
        self.spectrum = (freqs, p)
        self._seq += 1
        onset = self._onset_between(t_end - cfg.window_s, t_end)
        a = Analysis(seq=self._seq, t=t_end, fs=fs, state="quiet",
                     level_db=self.level_db, onset=onset)
        self._recent.append(p)

        if self._noise is None:
            a.state = "calibrating"
            self._calib_seen += 1
            # Something moved while learning the background: start over.
            # But not for ever: in a place that never goes quiet, settle
            # for what there is (the median copes with a few bad windows,
            # and the background keeps being relearned afterwards).
            if onset and self._calib_seen <= 5 * cfg.calib_windows:
                self._noise_ring.clear()
            else:
                self._noise_ring.append(p)
                if len(self._noise_ring) >= cfg.calib_windows:
                    self._rebuild_noise()
            return a

        noise = self._noise
        k_lo = max(1, int(math.ceil(cfg.band_lo / df)))
        k_hi = min(self._kmax - 2, int(math.floor(cfg.band_hi / df)))
        c_lo = max(1, int(math.ceil(cfg.conc_lo / df)))
        c_hi = min(self._kmax - 1, int(math.floor(cfg.conc_hi / df)))
        if k_hi <= k_lo or c_hi <= c_lo:
            a.reasons.append("band")
            return a
        excess = p[k_lo:k_hi + 1] - noise[k_lo:k_hi + 1]
        k = int(np.argmax(excess)) + k_lo
        pk = float(p[k])
        a.peak_db = _db(pk)
        a.snr_db = _db(pk / float(noise[k]))
        ref = p[c_lo:c_hi + 1]
        a.prominence_db = _db(pk / max(float(np.median(ref)), TINY))
        h = max(1, int(round(cfg.conc_half_width / df)))
        lo, hi = max(c_lo, k - h), min(c_hi, k + h)
        a.concentration = float(p[lo:hi + 1].sum() / max(float(ref.sum()), TINY))
        a.freq = self._interp_peak(p, k, df)
        a.bandwidth_hz = self._bandwidth(p, k, df)
        a.peaks = self._top_peaks(
            p, noise, c_lo, c_hi, df,
            min_ratio=max(4.0, 10.0 ** (cfg.min_snr_db / 10.0)))
        if a.peaks:
            # How tonal the strongest peak anywhere is: tells a pluck that
            # lies outside the search band from a broadband knock.
            kt = int(round(a.peaks[0][0] / df))
            a.top_concentration = float(
                p[max(c_lo, kt - h):min(c_hi, kt + h) + 1].sum()
                / max(float(ref.sum()), TINY))
        share = [0.0, 0.0, 0.0]
        for col, axis in enumerate(self._axes):
            share[axis] = float(pa[k, col]) / max(pk, TINY)
        a.axis_share = (share[0], share[1], share[2])

        reasons = a.reasons
        if (k == k_lo and p[k - 1] > pk) or (k == k_hi and p[k + 1] > pk):
            reasons.append("band_edge")
        if a.snr_db < cfg.min_snr_db:
            reasons.append("snr")
        if a.prominence_db < cfg.min_prominence_db:
            reasons.append("prominence")
        if a.concentration < cfg.min_concentration:
            reasons.append("concentration")
        if cfg.max_bandwidth_hz > 0 and a.bandwidth_hz > cfg.max_bandwidth_hz:
            reasons.append("bandwidth")
        if cfg.require_onset and not self._onset_between(
                t_end - cfg.window_s - 0.2, t_end):
            reasons.append("no_onset")
        a.valid = not reasons
        if a.valid:
            a.state = "valid"
        elif onset or a.snr_db >= cfg.min_snr_db - 3.0:
            a.state = "rejected"
        else:
            a.state = "quiet"
            a.reasons = []
        # Any window without a transient and without a valid peak is taken
        # as background, which is what makes stationary sources fade out.
        if cfg.auto_recalibrate and not a.valid and not onset:
            self._noise_ring.append(p)
            self._rebuild_noise()
        return a

    @staticmethod
    def _interp_peak(p: np.ndarray, k: int, df: float) -> float:
        if k <= 0 or k >= p.size - 1:
            return k * df
        y0, y1, y2 = (math.log(max(float(v), TINY)) for v in p[k - 1:k + 2])
        den = y0 - 2.0 * y1 + y2
        if den >= 0:
            return k * df
        delta = 0.5 * (y0 - y2) / den
        return (k + max(-0.5, min(0.5, delta))) * df

    @staticmethod
    def _bandwidth(p: np.ndarray, k: int, df: float) -> float:
        """Width of the peak 3 dB below its top, in Hz."""
        half = float(p[k]) * 0.5
        n = p.size

        def cross(step: int) -> float:
            i = k
            while 0 < i + step < n - 1 and p[i + step] > half:
                i += step
            j = i + step
            if not 0 <= j < n:
                return abs(i - k)
            hi_v, lo_v = float(p[i]), float(p[j])
            frac = (hi_v - half) / (hi_v - lo_v) if hi_v > lo_v else 0.0
            return abs(i - k) + min(1.0, max(0.0, frac))

        return (cross(-1) + cross(+1)) * df

    @staticmethod
    def _top_peaks(p: np.ndarray, noise: np.ndarray, c_lo: int, c_hi: int,
                   df: float, count: int = 3, sep_hz: float = 6.0,
                   min_ratio: float = 4.0) -> List[Tuple[float, float]]:
        """Strongest distinct peaks that stand ``min_ratio`` (in power) above
        the background, which keeps ordinary noise ripple out of the list."""
        seg = p[c_lo:c_hi + 1] - (min_ratio - 1.0) * noise[c_lo:c_hi + 1]
        seg = np.where(seg > 0, p[c_lo:c_hi + 1], 0.0)
        if seg.size < 3:
            return []
        is_max = np.zeros(seg.size, dtype=bool)
        is_max[1:-1] = (seg[1:-1] > seg[:-2]) & (seg[1:-1] >= seg[2:])
        idx = np.nonzero(is_max & (seg > 0))[0]
        order = idx[np.argsort(seg[idx])[::-1]]
        if order.size:
            # Ignore ripples on the skirt of the main peak.
            order = order[seg[order] >= 0.063 * seg[order[0]]]
        picked: List[int] = []
        sep = sep_hz / df
        for i in order:
            if all(abs(i - j) >= sep for j in picked):
                picked.append(int(i))
                if len(picked) >= count:
                    break
        return [((i + c_lo) * df, _db(float(p[i + c_lo]))) for i in picked]

    # ------------------------------------------------------------------
    # internals: pluck events
    # ------------------------------------------------------------------
    def _make_pluck(self, ev: _Event, final: bool) -> Pluck:
        b = ev.best
        freqs = [w.freq for w in ev.wins if w.freq is not None]
        return Pluck(
            id=ev.id, t=b.t, freq=float(b.freq), concentration=b.concentration,
            snr_db=b.snr_db, prominence_db=b.prominence_db, peak_db=b.peak_db,
            bandwidth_hz=b.bandwidth_hz, windows=len(ev.wins),
            spread_hz=(max(freqs) - min(freqs)) if freqs else 0.0,
            onset=ev.onset,
            quality=quality_score(b.concentration, b.snr_db, self.cfg),
            final=final)

    def _open_event(self, a: Analysis) -> None:
        self._pluck_seq += 1
        onset = self._onset_between(a.t - self.cfg.window_s - 0.2, a.t)
        self._event = _Event(self._pluck_seq, a, onset)
        self._tail = None
        self.provisional = self._make_pluck(self._event, final=False)
        a.provisional = self.provisional

    def _finalize(self, a: Analysis) -> None:
        ev = self._event
        if ev is None:
            return
        pluck = self._make_pluck(ev, final=True)
        self.plucks.append(pluck)
        self.provisional = None
        self._event = None
        a.pluck = pluck

    def _sustained(self, a: Analysis) -> None:
        """A tone that never decays is interference, not a pluck."""
        a.state = "sustained"
        a.valid = False
        a.reasons = ["sustained"]
        self._event = None
        self._tail = None
        self.provisional = None
        self._suppress = True
        if self.cfg.auto_recalibrate and len(self._recent) >= 2:
            self._noise_ring.clear()
            self._noise_ring.extend(self._recent)
            self._rebuild_noise()
            self.recalibrations += 1

    def _track(self, a: Analysis) -> None:
        cfg = self.cfg
        if a.state == "calibrating":
            return
        if not a.valid:
            if self._event is not None:
                self._finalize(a)
            self._tail = None
            self._suppress = False
            return
        if self._suppress:
            a.state = "sustained"
            a.valid = False
            a.reasons = ["sustained"]
            return
        if self._event is not None:
            ev = self._event
            if a.t - ev.t0 > cfg.max_event_s:
                self._sustained(a)
                return
            if a.peak_db <= ev.best.peak_db - cfg.event_decline_db:
                # Past the best-aligned window: report now, ignore the tail.
                self._finalize(a)
                a.state = "trailing"
                self._tail = {"min_db": a.peak_db, "freq": ev.best.freq,
                              "drop_t": a.t}
                return
            ev.add(a)
            self.provisional = self._make_pluck(ev, final=False)
            a.provisional = self.provisional
            return
        if self._tail is not None:
            tail = self._tail
            rose = a.peak_db >= tail["min_db"] + cfg.replk_rise_db
            moved = (a.freq is not None and tail["freq"] is not None
                     and abs(a.freq - tail["freq"]) > cfg.replk_freq_hz)
            if rose or moved:
                self._open_event(a)
                return
            a.state = "trailing"
            if a.peak_db < tail["min_db"] - 1.0:
                tail["min_db"] = a.peak_db
                tail["drop_t"] = a.t
            elif a.t - tail["drop_t"] > cfg.max_event_s:
                self._sustained(a)
            return
        self._open_event(a)


# ----------------------------------------------------------------------
# helpers for display and offline use
# ----------------------------------------------------------------------
def display_spectrum(freqs: np.ndarray, power: np.ndarray,
                     noise: Optional[np.ndarray], f_lo: float, f_hi: float,
                     step_hz: float = 1.0) -> dict:
    """Reduce a spectrum to ~1 Hz bins (max within each bin) in dB."""
    df = float(freqs[1] - freqs[0])
    per = max(1, int(round(step_hz / df)))
    i0 = max(0, int(round(f_lo / df)))
    i1 = min(power.size, int(round(f_hi / df)))
    n = (i1 - i0) // per
    if n <= 0:
        return {"f0": f_lo, "df": step_hz, "db": [], "noise_db": []}
    sl = slice(i0, i0 + n * per)

    def reduce(arr: np.ndarray) -> list:
        m = arr[sl].reshape(n, per).max(axis=1)
        return np.round(10.0 * np.log10(np.maximum(m, TINY)), 1).tolist()

    return {
        "f0": round(float(freqs[i0] + 0.5 * (per - 1) * df), 3),
        "df": round(per * df, 4),
        "db": reduce(power),
        "noise_db": reduce(noise) if noise is not None else [],
    }


def run_offline(t, xyz, cfg: Optional[DetectorConfig] = None,
                chunk_s: float = 0.1) -> Tuple[List[Analysis], List[Pluck]]:
    """Run the detector over a whole recording, as the live service would."""
    det = Detector(cfg)
    t = np.asarray(t, dtype=float)
    xyz = np.asarray(xyz, dtype=float)
    analyses: List[Analysis] = []
    if t.size < 2:
        return analyses, []
    fs = (t.size - 1) / float(t[-1] - t[0])
    step = max(1, int(chunk_s * fs))
    for i in range(0, t.size, step):
        analyses.extend(det.feed(t[i:i + step], xyz[i:i + step]))
    return analyses, list(det.plucks)


def median_freq(values: List[float]) -> Optional[float]:
    if not values:
        return None
    return float(np.median(np.asarray(values, dtype=float)))
