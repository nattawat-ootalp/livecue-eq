"""Digital signal processing core for LiveCue EQ.

Everything here is real-time-safe once constructed: no disk I/O, no blocking
locks, and coefficient changes are handed over through an atomic reference swap
that :class:`EQBank` picks up and *crossfades* into on the next block so that
dragging a slider never produces zipper noise.

Design references:
    * Biquad coefficients follow the RBJ Audio EQ Cookbook.
    * Stateful cascaded filtering uses :func:`scipy.signal.sosfilt` with the
      ``zi`` delay state carried across blocks.
"""

from __future__ import annotations

import numpy as np
from scipy import signal

# --------------------------------------------------------------------------- #
# Audio constants (shared across the audio subsystem)                          #
# --------------------------------------------------------------------------- #
SAMPLE_RATE = 48_000          # every file is resampled to this
CHANNELS = 2                  # mono is duplicated, >2 is truncated to first two
BLOCK_SIZE = 1024             # 21.3 ms at 48 kHz — larger buffer avoids the
                              # under-runs (clicks/hiss) that a 512-frame,
                              # low-latency Python callback is prone to
DTYPE = "float32"             # output sample format

# Identity biquad section (unity pass-through) in SOS form.
_IDENTITY = np.array([1.0, 0.0, 0.0, 1.0, 0.0, 0.0], dtype=np.float64)


# --------------------------------------------------------------------------- #
# Biquad design — RBJ Audio EQ Cookbook                                        #
# --------------------------------------------------------------------------- #
def design_biquad(kind: str, fs: float, f0: float, gain_db: float = 0.0,
                  q: float = 1.0) -> np.ndarray:
    """Return a single second-order section ``[b0,b1,b2,a0,a1,a2]`` (a0=1).

    ``kind`` is one of ``peak``, ``lowshelf``, ``highshelf``, ``hpf``, ``lpf``,
    ``notch``.  Unknown kinds yield an identity (pass-through) section.
    """
    A = 10 ** (gain_db / 40.0)
    w0 = 2 * np.pi * min(f0, fs * 0.45) / fs
    cw, sw = np.cos(w0), np.sin(w0)
    al = sw / (2 * q)

    if kind == "peak":
        b = [1 + al * A, -2 * cw, 1 - al * A]
        a = [1 + al / A, -2 * cw, 1 - al / A]
    elif kind == "lowshelf":
        t = 2 * np.sqrt(A) * al
        b = [A * ((A + 1) - (A - 1) * cw + t),
             2 * A * ((A - 1) - (A + 1) * cw),
             A * ((A + 1) - (A - 1) * cw - t)]
        a = [(A + 1) + (A - 1) * cw + t,
             -2 * ((A - 1) + (A + 1) * cw),
             (A + 1) + (A - 1) * cw - t]
    elif kind == "highshelf":
        t = 2 * np.sqrt(A) * al
        b = [A * ((A + 1) + (A - 1) * cw + t),
             -2 * A * ((A - 1) + (A + 1) * cw),
             A * ((A + 1) + (A - 1) * cw - t)]
        a = [(A + 1) - (A - 1) * cw + t,
             2 * ((A - 1) - (A + 1) * cw),
             (A + 1) - (A - 1) * cw - t]
    elif kind == "hpf":
        b = [(1 + cw) / 2, -(1 + cw), (1 + cw) / 2]
        a = [1 + al, -2 * cw, 1 - al]
    elif kind == "lpf":
        b = [(1 - cw) / 2, (1 - cw), (1 - cw) / 2]
        a = [1 + al, -2 * cw, 1 - al]
    elif kind == "notch":
        b = [1, -2 * cw, 1]
        a = [1 + al, -2 * cw, 1 - al]
    else:
        b, a = [1, 0, 0], [1, 0, 0]

    b = np.array(b, dtype=np.float64) / a[0]
    a = np.array(a, dtype=np.float64) / a[0]
    return np.concatenate([b, a])


# --------------------------------------------------------------------------- #
# Band layouts                                                                 #
# --------------------------------------------------------------------------- #
# Room EQ: 31-band graphic equaliser on ISO 1/3-octave centre frequencies.
ROOM_EQ_FREQS = (
    20, 25, 31.5, 40, 50, 63, 80, 100, 125, 160, 200, 250, 315, 400, 500, 630,
    800, 1000, 1250, 1600, 2000, 2500, 3150, 4000, 5000, 6300, 8000, 10000,
    12500, 16000, 20000,
)
ROOM_EQ_Q = 4.318          # constant-Q for 1/3-octave bands
ROOM_EQ_GAIN_MIN = -12.0
ROOM_EQ_GAIN_MAX = 12.0
ROOM_EQ_BANDS = len(ROOM_EQ_FREQS)          # 31

# Frequency labels that are always drawn on the Room EQ (others on hover).
ROOM_EQ_LABEL_FREQS = (63, 125, 250, 500, 1000, 2000, 4000, 8000, 16000)

# Track EQ: 8-band parametric.  Every band can switch type and be bypassed.
TRACK_EQ_BANDS = 8
TRACK_EQ_TYPES = ("peak", "lowshelf", "highshelf", "hpf", "lpf", "notch")
TRACK_EQ_FREQ_MIN = 20.0
TRACK_EQ_FREQ_MAX = 20_000.0
TRACK_EQ_GAIN_MIN = -18.0
TRACK_EQ_GAIN_MAX = 18.0
TRACK_EQ_Q_MIN = 0.3
TRACK_EQ_Q_MAX = 12.0


def default_track_bands() -> list[dict]:
    """Return the factory-default 8-band parametric layout (fresh dicts)."""
    return [
        {"type": "hpf",       "freq": 30,    "gain": 0.0, "q": 0.707, "enabled": True},
        {"type": "lowshelf",  "freq": 120,   "gain": 0.0, "q": 0.707, "enabled": True},
        {"type": "peak",      "freq": 250,   "gain": 0.0, "q": 1.0,   "enabled": True},
        {"type": "peak",      "freq": 800,   "gain": 0.0, "q": 1.0,   "enabled": True},
        {"type": "peak",      "freq": 2500,  "gain": 0.0, "q": 1.0,   "enabled": True},
        {"type": "peak",      "freq": 6000,  "gain": 0.0, "q": 1.0,   "enabled": True},
        {"type": "peak",      "freq": 10000, "gain": 0.0, "q": 1.0,   "enabled": True},
        {"type": "highshelf", "freq": 12000, "gain": 0.0, "q": 0.707, "enabled": True},
    ]


def build_room_sos(gains_db, fs: float = SAMPLE_RATE) -> np.ndarray:
    """Build the ``(31, 6)`` SOS matrix for the Room EQ from 31 band gains."""
    sos = np.empty((ROOM_EQ_BANDS, 6), dtype=np.float64)
    for i, f0 in enumerate(ROOM_EQ_FREQS):
        g = float(gains_db[i]) if i < len(gains_db) else 0.0
        sos[i] = design_biquad("peak", fs, f0, g, ROOM_EQ_Q)
    return sos


def build_track_sos(bands, fs: float = SAMPLE_RATE) -> np.ndarray:
    """Build an ``(N, 6)`` SOS matrix for a parametric band list.

    Bands with ``enabled=False`` become identity sections so the cascade keeps a
    constant section count (and therefore a constant ``zi`` shape).
    """
    n = len(bands)
    sos = np.empty((n, 6), dtype=np.float64)
    for i, band in enumerate(bands):
        if band.get("enabled", True):
            sos[i] = design_biquad(
                band.get("type", "peak"), fs,
                float(band.get("freq", 1000.0)),
                float(band.get("gain", 0.0)),
                float(band.get("q", 1.0)),
            )
        else:
            sos[i] = _IDENTITY
    return sos


def identity_sos(n_sections: int) -> np.ndarray:
    """Return an ``(n_sections, 6)`` pass-through cascade."""
    sos = np.tile(_IDENTITY, (n_sections, 1))
    return sos


try:                                # scipy renamed sosfreqz -> freqz_sos
    _sosfreqz = signal.sosfreqz
except AttributeError:              # pragma: no cover - scipy-version dependent
    _sosfreqz = signal.freqz_sos


def eq_response_db(sos: np.ndarray, freqs, fs: float = SAMPLE_RATE) -> np.ndarray:
    """Magnitude response (dB) of an SOS cascade at the given frequencies.

    Used by the UI to draw the blue EQ curve over the live spectrum.
    """
    freqs = np.asarray(freqs, dtype=np.float64)
    _, h = _sosfreqz(np.atleast_2d(sos), worN=freqs, fs=fs)
    return 20.0 * np.log10(np.abs(h) + 1e-12)


# --------------------------------------------------------------------------- #
# Stateful cascaded filter with click-free coefficient handover                #
# --------------------------------------------------------------------------- #
class EQBank:
    """A cascade of biquads with persistent state and crossfaded updates.

    * :meth:`process` keeps ``zi`` across blocks so there is no per-block reset
      crackle.
    * :meth:`set_sos` is called from the control/GUI thread.  It only swaps a
      reference (atomic under the GIL); the audio thread picks the new
      coefficients up on the next block and crossfades the block that changes,
      eliminating zipper noise.
    """

    def __init__(self, n_sections: int, channels: int = CHANNELS,
                 block_size: int = BLOCK_SIZE):
        self._n = int(n_sections)
        self._channels = int(channels)
        self._sos = identity_sos(self._n)
        self._zi = np.zeros((self._n, 2, self._channels), dtype=np.float64)
        self._pending = None  # latest coefficients awaiting handover
        # Pre-computed linear crossfade ramp for the common block size.
        self._ramp = np.linspace(0.0, 1.0, block_size, dtype=np.float64)

    @property
    def n_sections(self) -> int:
        return self._n

    def set_sos(self, sos: np.ndarray) -> None:
        """Hand new coefficients to the audio thread (atomic reference swap)."""
        sos = np.asarray(sos, dtype=np.float64)
        if sos.shape != (self._n, 6):
            raise ValueError(
                f"expected SOS shape {(self._n, 6)}, got {sos.shape}")
        self._pending = sos

    def reset(self) -> None:
        """Zero the delay state (used after a NaN/Inf recovery)."""
        self._zi[:] = 0.0
        self._pending = None

    def _ramp_for(self, n: int) -> np.ndarray:
        if n == self._ramp.shape[0]:
            return self._ramp
        return np.linspace(0.0, 1.0, n, dtype=np.float64)

    def process(self, block: np.ndarray) -> np.ndarray:
        """Filter one ``(n_samples, channels)`` block, returning float64 output."""
        pending = self._pending  # single atomic read
        if pending is None:
            out, self._zi = signal.sosfilt(self._sos, block, axis=0, zi=self._zi)
            return out

        # A coefficient change is pending: run the block through the old and new
        # cascades (new one starting from the old delay state so it is
        # continuous) and linearly crossfade the two outputs across the block.
        self._pending = None
        old_sos, old_zi = self._sos, self._zi
        new_sos = pending
        new_zi = old_zi.copy()
        y_old, _ = signal.sosfilt(old_sos, block, axis=0, zi=old_zi)
        y_new, zf_new = signal.sosfilt(new_sos, block, axis=0, zi=new_zi)

        ramp = self._ramp_for(block.shape[0])[:, None]
        out = y_old * (1.0 - ramp) + y_new * ramp

        # New coefficients become authoritative from the next block on.
        self._sos = new_sos
        self._zi = zf_new
        return out


# --------------------------------------------------------------------------- #
# Master brick-wall limiter                                                    #
# --------------------------------------------------------------------------- #
class Limiter:
    """Feed-forward peak limiter: instant attack, one-pole release.

    Stereo-linked (both channels share one gain envelope so the image is
    preserved).  Cannot be disabled — it is the last guard before the DAC.
    """

    def __init__(self, threshold_db: float = -1.0, release_ms: float = 100.0,
                 fs: int = SAMPLE_RATE, channels: int = CHANNELS,
                 block_size: int = BLOCK_SIZE):
        self.threshold_db = float(threshold_db)
        self._thr = 10 ** (threshold_db / 20.0)          # linear threshold
        self._rel = float(np.exp(-1.0 / (release_ms * 1e-3 * fs)))
        self._gain = 1.0                                  # current gain state
        self._gr = np.ones(block_size, dtype=np.float64)  # per-sample gain scratch
        self.last_reduction_db = 0.0                      # for the GR indicator

    def reset(self) -> None:
        self._gain = 1.0
        self.last_reduction_db = 0.0

    def process(self, block: np.ndarray) -> np.ndarray:
        """Limit a ``(n_samples, channels)`` block in place and return it."""
        n = block.shape[0]
        thr = self._thr
        rel = self._rel

        # Cheap block-peak check (no abs allocation).  When nothing in the block
        # exceeds the threshold — the overwhelming majority of blocks — we skip
        # the per-sample attack loop entirely, keeping the audio callback light
        # (a heavy callback is what starves the buffer and produces clicks).
        block_peak = max(float(block.max()), float(-block.min()))
        if block_peak <= thr:
            if self._gain >= 1.0 - 1e-12:
                self._gain = 1.0
                self.last_reduction_db = 0.0
                return block
            # Pure exponential release toward unity (vectorised, no loop).
            idx = np.arange(1, n + 1)
            gr = 1.0 - (1.0 - self._gain) * (rel ** idx)
            np.clip(gr, 0.0, 1.0, out=gr)
            self._gain = float(gr[-1])
            block *= gr[:, None]
            self.last_reduction_db = (-20.0 * np.log10(gr[0])
                                      if gr[0] < 1.0 else 0.0)
            return block

        # Attack region: sample-accurate instant-attack / exponential-release.
        gr = self._gr if n == self._gr.shape[0] else np.empty(n, dtype=np.float64)
        peak = np.abs(block).max(axis=1)
        g = self._gain
        min_g = 1.0
        for i in range(n):
            # Release: gain relaxes back toward unity one sample at a time.
            released = 1.0 - (1.0 - g) * rel
            if released > 1.0:
                released = 1.0
            p = peak[i]
            desired = thr / p if p > thr else 1.0
            # Instant attack: snap down immediately when more reduction is needed.
            g = desired if desired < released else released
            gr[i] = g
            if g < min_g:
                min_g = g
        self._gain = g

        block *= gr[:n, None]
        self.last_reduction_db = -20.0 * np.log10(min_g) if min_g < 1.0 else 0.0
        return block


# --------------------------------------------------------------------------- #
# Final safety net                                                             #
# --------------------------------------------------------------------------- #
def is_finite_block(block: np.ndarray) -> bool:
    """True if every sample is finite (no NaN/Inf)."""
    return bool(np.isfinite(block).all())


def sanitize(block: np.ndarray) -> np.ndarray:
    """Return ``block`` unchanged if finite, otherwise a zeroed copy.

    Used as the last guard in the audio callback: a NaN/Inf must become silence,
    never a full-scale blast out of the speakers.
    """
    if is_finite_block(block):
        return block
    return np.zeros_like(block)
