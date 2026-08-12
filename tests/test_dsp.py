"""Numeric verification of the DSP core.

These tests must all pass before anything is built — they pin the biquad
coefficients, the stateful block filtering, the click-free coefficient
crossfade, the limiter, and the NaN safety net.
"""

from __future__ import annotations

import numpy as np
import pytest
from scipy import signal

from livecue.audio import dsp
from livecue.audio.dsp import (
    BLOCK_SIZE,
    SAMPLE_RATE,
    EQBank,
    Limiter,
    build_track_sos,
    design_biquad,
    sanitize,
)

# scipy renamed sosfreqz -> freqz_sos at some point; support both.
try:
    _sosfreqz = signal.sosfreqz
except AttributeError:  # pragma: no cover - depends on scipy version
    _sosfreqz = signal.freqz_sos


def db_at(section_or_sos: np.ndarray, freq: float, fs: float = SAMPLE_RATE) -> float:
    """Return the magnitude response in dB at a single frequency."""
    sos = np.atleast_2d(section_or_sos)
    _, h = _sosfreqz(sos, worN=[freq], fs=fs)
    return float(20.0 * np.log10(np.abs(h[0])))


# --------------------------------------------------------------------------- #
# design_biquad                                                               #
# --------------------------------------------------------------------------- #
def test_design_shape_and_normalisation():
    s = design_biquad("peak", SAMPLE_RATE, 1000, 6.0, 1.0)
    assert s.shape == (6,)
    assert s[3] == pytest.approx(1.0)  # a0 normalised to 1


def test_unknown_kind_is_identity():
    s = design_biquad("nonsense", SAMPLE_RATE, 1000, 6.0, 1.0)
    np.testing.assert_allclose(s, [1, 0, 0, 1, 0, 0])


def test_peak_gain_exact():
    # +6 dB peak @ 1 kHz, Q=1 -> response at 1 kHz must be 6.00 dB.
    s = design_biquad("peak", SAMPLE_RATE, 1000, 6.0, 1.0)
    assert db_at(s, 1000) == pytest.approx(6.0, abs=0.01)


def test_hpf_minus3db_at_cutoff():
    # Butterworth HPF (Q=0.707) is -3 dB at its cutoff frequency.
    s = design_biquad("hpf", SAMPLE_RATE, 100, 0.0, 0.707)
    assert db_at(s, 100) == pytest.approx(-3.0, abs=0.1)


def test_cascade_reference_points():
    # The verification cascade from the spec.
    sos = np.vstack([
        design_biquad("hpf", SAMPLE_RATE, 80, 0.0, 0.707),
        design_biquad("peak", SAMPLE_RATE, 300, -8.0, 1.4),
        design_biquad("peak", SAMPLE_RATE, 3000, 4.0, 1.0),
        design_biquad("highshelf", SAMPLE_RATE, 8000, 3.0, 0.707),
    ])
    assert db_at(sos, 1000) == pytest.approx(0.0, abs=0.6)
    assert db_at(sos, 3000) == pytest.approx(4.0, abs=0.3)
    assert db_at(sos, 8000) == pytest.approx(2.0, abs=0.7)


# --------------------------------------------------------------------------- #
# Stateful block filtering                                                    #
# --------------------------------------------------------------------------- #
def test_blockwise_equals_single_shot():
    rng = np.random.default_rng(0)
    x = rng.standard_normal((BLOCK_SIZE * 20, 2)).astype(np.float64)
    sos = build_track_sos([
        {"type": "hpf", "freq": 80, "gain": 0, "q": 0.707, "enabled": True},
        {"type": "peak", "freq": 1000, "gain": 6, "q": 1.0, "enabled": True},
    ])
    y_single = signal.sosfilt(sos, x, axis=0)

    zi = np.zeros((sos.shape[0], 2, 2))
    chunks = []
    for i in range(0, x.shape[0], BLOCK_SIZE):
        blk = x[i:i + BLOCK_SIZE]
        y, zi = signal.sosfilt(sos, blk, axis=0, zi=zi)
        chunks.append(y)
    y_block = np.concatenate(chunks, axis=0)
    np.testing.assert_allclose(y_block, y_single, atol=1e-9)


def test_eqbank_steady_state_matches_sosfilt():
    # After the initial (crossfaded) block, EQBank must equal a plain carried
    # sosfilt of the target coefficients.
    rng = np.random.default_rng(1)
    x = rng.standard_normal((BLOCK_SIZE * 6, 2)).astype(np.float64)
    bands = [
        {"type": "lowshelf", "freq": 120, "gain": 3, "q": 0.707, "enabled": True},
        {"type": "peak", "freq": 2500, "gain": -4, "q": 2.0, "enabled": True},
    ]
    sos = build_track_sos(bands)

    bank = EQBank(n_sections=sos.shape[0])
    bank.set_sos(sos)
    ref = signal.sosfilt(sos, x, axis=0)  # from zero state

    out = []
    for i in range(0, x.shape[0], BLOCK_SIZE):
        out.append(bank.process(x[i:i + BLOCK_SIZE]))
    out = np.concatenate(out, axis=0)

    # Block 0 is crossfaded (identity -> target) so it is allowed to differ;
    # every block after it must match the reference exactly.
    np.testing.assert_allclose(out[BLOCK_SIZE:], ref[BLOCK_SIZE:], atol=1e-9)


def test_crossfade_has_no_zipper_noise():
    # Drag a peak boost from 0 to +12 dB in 0.5 dB steps, one step per block, on
    # a smooth low-frequency probe tone. With coefficient crossfading, the output
    # must stay continuous: no adjacent-sample jump larger than 0.05.
    f = 150.0
    amp = 0.2
    n_steps = 25
    t = np.arange(n_steps * BLOCK_SIZE) / SAMPLE_RATE
    sine = amp * np.sin(2 * np.pi * f * t)
    x = np.column_stack([sine, sine])

    bank = EQBank(n_sections=1)
    out = []
    for k in range(n_steps):
        gain = min(0.5 * k, 12.0)
        bank.set_sos(design_biquad("peak", SAMPLE_RATE, f, gain, 1.0).reshape(1, 6))
        blk = x[k * BLOCK_SIZE:(k + 1) * BLOCK_SIZE]
        out.append(bank.process(blk))
    out = np.concatenate(out, axis=0)[:, 0]

    # Skip the very first block (filter warm-up) then check continuity.
    diffs = np.abs(np.diff(out[BLOCK_SIZE:]))
    assert diffs.max() <= 0.05


# --------------------------------------------------------------------------- #
# Limiter                                                                     #
# --------------------------------------------------------------------------- #
def test_limiter_holds_below_threshold():
    thr = 10 ** (-1.0 / 20.0)  # -1 dBFS
    lim = Limiter()
    t = np.arange(BLOCK_SIZE * 8) / SAMPLE_RATE
    # +6 dBFS sine (amplitude ~1.995).
    sig = (10 ** (6.0 / 20.0)) * np.sin(2 * np.pi * 1000 * t)
    x = np.column_stack([sig, sig])

    peak_out = 0.0
    for i in range(0, x.shape[0], BLOCK_SIZE):
        y = lim.process(x[i:i + BLOCK_SIZE].copy())
        peak_out = max(peak_out, float(np.abs(y).max()))

    assert peak_out <= thr * 1.001
    assert lim.last_reduction_db > 0.1  # limiter actually engaged


# --------------------------------------------------------------------------- #
# NaN / Inf safety net                                                        #
# --------------------------------------------------------------------------- #
def test_sanitize_replaces_nonfinite_with_zero():
    blk = np.ones((BLOCK_SIZE, 2), dtype=np.float64)
    blk[10, 0] = np.nan
    blk[20, 1] = np.inf
    out = sanitize(blk)
    assert np.isfinite(out).all()
    assert not out.any()  # entire block zeroed


def test_sanitize_passes_finite_unchanged():
    blk = np.full((BLOCK_SIZE, 2), 0.3, dtype=np.float64)
    out = sanitize(blk)
    assert out is blk  # returned as-is, no copy


def test_build_track_sos_disabled_is_identity():
    sos = build_track_sos([
        {"type": "peak", "freq": 1000, "gain": 12, "q": 1, "enabled": False},
    ])
    np.testing.assert_allclose(sos[0], [1, 0, 0, 1, 0, 0])
    assert db_at(sos, 1000) == pytest.approx(0.0, abs=1e-9)
