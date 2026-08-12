"""Real-time spectrum + peak-hold + EQ-curve rendering widget.

:class:`SpectrumGraph` is a *pure renderer*: it owns no timer and pulls no
audio.  The application feeds it fresh data through :meth:`SpectrumGraph.set_spectrum`
and :meth:`SpectrumGraph.set_eq_curve`, and an external ~30 fps timer is what
paces those calls.  Each call stores the latest data, advances the peak-hold
ballistics and schedules a repaint.

The graph superimposes three layers over one shared log-frequency X axis, drawn
back-to-front:

1. spectrum bars      - green, 40 % opacity, linear dBFS level axis;
2. peak-hold line     - dashed amber, same level axis, with 1.5 s hold + fall;
3. EQ response curve   - solid blue, drawn last, on a *separate* gain axis so a
   +/-24 dB EQ curve overlays the -60..+12 dBFS level spectrum sensibly.

The module also exposes :func:`spectrum_fft`, a small Hann-windowed magnitude
analyser used by the caller to turn audio blocks into the ``(freqs, mag_db)``
pair this widget consumes.
"""

from __future__ import annotations

import math
import time

import numpy as np
from PySide6.QtCore import QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import QSizePolicy, QWidget

from livecue.ui import theme

# --------------------------------------------------------------------------- #
# Axis / display constants                                                     #
# --------------------------------------------------------------------------- #
FREQ_MIN = 20.0                 # left edge of the log-frequency X axis (Hz)
FREQ_MAX = 20_000.0             # right edge (Hz)

LEVEL_MIN_DB = -60.0            # spectrum/peak Y axis bottom (dBFS)
LEVEL_MAX_DB = 12.0            # spectrum/peak Y axis top (dBFS)

# EQ curve uses its own gain axis: 0 dB parked at 55 % of the height (from the
# top) with +/-EQ_RANGE_DB spanning the full plot height (so +24 dB lands near
# the top, -24 dB near the bottom).
EQ_ZERO_FRAC = 0.55
EQ_RANGE_DB = 24.0

# Peak-hold ballistics.
PEAK_HOLD_S = 1.5              # dwell before a held peak starts to decay
PEAK_FALL_DB_PER_S = 12.0     # decay rate once the hold expires

DISPLAY_PPO = 6                # display points per octave (~1/6-octave bars)

# Grid verticals / labels (Hz).  >=1 kHz is rendered as "1k", "2k", ...
GRID_FREQS = (63, 125, 250, 500, 1000, 2000, 4000, 8000, 16000)


# --------------------------------------------------------------------------- #
# Module-level analyser (shared by callers)                                    #
# --------------------------------------------------------------------------- #
def spectrum_fft(samples, fs: int = 48_000, fft_size: int = 2048):
    """Return ``(freqs, mag_db)``: a Hann-windowed magnitude spectrum in dBFS.

    ``samples`` (mono float) is zero-padded or truncated to ``fft_size``, Hann
    windowed and transformed with a real FFT.  The magnitude is normalised by
    the window's coherent gain (``2 / sum(window)``) so a full-scale sine reads
    ~0 dBFS, then converted to dB and clipped to a floor of about -120 dB.  The
    DC bin is skipped.  Both returned values are :class:`numpy.ndarray`.
    """
    samples = np.asarray(samples, dtype=np.float64).ravel()
    n = samples.shape[0]

    # Zero-pad or truncate to exactly fft_size.
    if n == fft_size:
        frame = samples
    elif n > fft_size:
        frame = samples[:fft_size]
    else:
        frame = np.zeros(fft_size, dtype=np.float64)
        frame[:n] = samples

    window = np.hanning(fft_size)
    coherent_gain = window.sum()
    if coherent_gain <= 0.0:            # degenerate fft_size guard
        coherent_gain = 1.0

    spectrum = np.fft.rfft(frame * window)
    freqs = np.fft.rfftfreq(fft_size, d=1.0 / fs)

    mag = np.abs(spectrum) * (2.0 / coherent_gain)
    # Floor the linear magnitude at -120 dB before the log to avoid log(0).
    mag_db = 20.0 * np.log10(np.maximum(mag, 1e-6))

    # Skip the DC bin.
    return freqs[1:], mag_db[1:]


# --------------------------------------------------------------------------- #
# Widget                                                                       #
# --------------------------------------------------------------------------- #
class SpectrumGraph(QWidget):
    """Overlaid spectrum / peak-hold / EQ-curve graph (external timer drives it).

    Public API used by the rest of the app:

    * :meth:`set_spectrum` - push the latest magnitude spectrum (updates bars
      and advances the peak-hold state).
    * :meth:`set_eq_curve` - push the EQ response polyline to overlay.
    * :meth:`clear_peak_hold` - reset the held peaks.

    Everything is a repaint of stored state; the widget never allocates audio
    buffers or spins its own timer.
    """

    # Inner padding: a little breathing room, plus room under the plot for the
    # frequency labels.
    _MARGIN_L = 8
    _MARGIN_R = 8
    _MARGIN_T = 8
    _MARGIN_B = 20

    _BAR_GAP = 1.0                 # px shaved off each bar so bars don't touch

    _LOG_F_LO = math.log10(FREQ_MIN)
    _LOG_F_HI = math.log10(FREQ_MAX)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        # We paint every pixel of our rect, so Qt need not pre-clear it.
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, True)

        # Fixed log-spaced display points (~1/6 octave) computed once.
        n_oct = math.log2(FREQ_MAX / FREQ_MIN)
        n_pts = int(round(n_oct * DISPLAY_PPO)) + 1
        self._disp_freqs = np.geomspace(FREQ_MIN, FREQ_MAX, n_pts)

        n = self._disp_freqs.size
        # Current (non-held) magnitude resampled onto the display points.
        self._disp_mag: np.ndarray | None = None
        # Peak-hold state, one entry per display point.
        self._peak_vals = np.full(n, LEVEL_MIN_DB, dtype=np.float64)
        self._peak_timer = np.zeros(n, dtype=np.float64)   # hold seconds left
        self._last_time: float | None = None

        # EQ response polyline (raw freqs/gains; mapped at paint time).
        self._eq_freqs: np.ndarray | None = None
        self._eq_gains: np.ndarray | None = None

    # ------------------------------------------------------------------ #
    # Public API                                                         #
    # ------------------------------------------------------------------ #
    def set_spectrum(self, freqs: np.ndarray, mag_db: np.ndarray) -> None:
        """Store the latest spectrum, advance peak-hold, and request a repaint.

        ``freqs`` must be ascending (as produced by :func:`spectrum_fft`).  The
        spectrum is resampled onto the fixed 1/6-octave display points used for
        both the bars and the peak-hold line.
        """
        if freqs is None or mag_db is None:
            return
        freqs = np.asarray(freqs, dtype=np.float64)
        mag_db = np.asarray(mag_db, dtype=np.float64)
        if freqs.size == 0 or mag_db.size == 0:
            return

        # np.interp clamps to the end values outside [freqs[0], freqs[-1]],
        # which is exactly what we want for the sub-bin low end.
        disp = np.interp(self._disp_freqs, freqs, mag_db)
        self._disp_mag = disp
        self._advance_peak_hold(disp)
        self.update()

    def set_eq_curve(self, freqs: np.ndarray, gains_db: np.ndarray) -> None:
        """Store the EQ response polyline to overlay and request a repaint."""
        if freqs is None or gains_db is None:
            self._eq_freqs = None
            self._eq_gains = None
        else:
            f = np.asarray(freqs, dtype=np.float64)
            g = np.asarray(gains_db, dtype=np.float64)
            if f.size == 0 or g.size == 0:
                self._eq_freqs = None
                self._eq_gains = None
            else:
                self._eq_freqs = f
                self._eq_gains = g
        self.update()

    def clear_peak_hold(self) -> None:
        """Reset the peak-hold state back to the display floor."""
        self._peak_vals[:] = LEVEL_MIN_DB
        self._peak_timer[:] = 0.0
        self._last_time = None
        self.update()

    def minimumSizeHint(self) -> QSize:  # noqa: N802 (Qt override)
        return QSize(480, 260)

    def sizeHint(self) -> QSize:  # noqa: N802 (Qt override)
        return QSize(640, 300)

    # ------------------------------------------------------------------ #
    # Peak-hold ballistics                                               #
    # ------------------------------------------------------------------ #
    def _advance_peak_hold(self, disp: np.ndarray) -> None:
        """Update held peaks: jump up instantly, hold 1.5 s, then fall 12 dB/s.

        Time is advanced from ``time.monotonic()`` deltas between calls.
        """
        now = time.monotonic()
        if self._last_time is None:
            dt = 0.0
        else:
            dt = now - self._last_time
        self._last_time = now
        # Clamp against clock jumps / long stalls so a hitch can't teleport the
        # decay across the whole graph.
        if dt < 0.0:
            dt = 0.0
        elif dt > 0.5:
            dt = 0.5

        held = self._peak_vals
        timer = self._peak_timer

        rising = disp >= held
        held[rising] = disp[rising]
        timer[rising] = PEAK_HOLD_S

        if dt > 0.0:
            falling = ~rising
            # Only the slice of dt *after* the hold timer expires causes a fall.
            fall_time = dt - timer                 # <0 (clipped) while holding
            np.clip(fall_time, 0.0, None, out=fall_time)
            timer[falling] = np.maximum(0.0, timer[falling] - dt)
            held[falling] -= PEAK_FALL_DB_PER_S * fall_time[falling]
            np.maximum(held, LEVEL_MIN_DB, out=held)

    # ------------------------------------------------------------------ #
    # Coordinate mapping                                                 #
    # ------------------------------------------------------------------ #
    def _plot_rect(self) -> QRectF:
        """The inner drawing rect (frame + label margins removed)."""
        r = self.rect()
        return QRectF(
            r.left() + self._MARGIN_L,
            r.top() + self._MARGIN_T,
            max(1.0, r.width() - self._MARGIN_L - self._MARGIN_R),
            max(1.0, r.height() - self._MARGIN_T - self._MARGIN_B),
        )

    def _x_for_freq(self, freq):
        """Map frequency (Hz; scalar or array) to an X pixel (log axis)."""
        plot = self._plot_rect()
        t = (np.log10(freq) - self._LOG_F_LO) / (self._LOG_F_HI - self._LOG_F_LO)
        return plot.left() + t * plot.width()

    def _y_for_level(self, db):
        """Map a level (dBFS; scalar or array) to a Y pixel (linear -60..+12)."""
        plot = self._plot_rect()
        t = (db - LEVEL_MIN_DB) / (LEVEL_MAX_DB - LEVEL_MIN_DB)
        return plot.bottom() - t * plot.height()

    def _y_for_gain(self, gain_db):
        """Map an EQ gain (dB; scalar or array) to a Y pixel (0 dB at 55 %)."""
        plot = self._plot_rect()
        h = plot.height()
        px_per_db = h / (2.0 * EQ_RANGE_DB)
        return plot.top() + EQ_ZERO_FRAC * h - np.asarray(gain_db, dtype=np.float64) * px_per_db

    # ------------------------------------------------------------------ #
    # Painting                                                           #
    # ------------------------------------------------------------------ #
    def paintEvent(self, event) -> None:  # noqa: N802 (Qt override)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)

        rect = QRectF(self.rect())
        plot = self._plot_rect()

        # Recessed analyser "screen": dark glass with a rounded engraved frame.
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(theme.SCREEN_BG))
        painter.drawRoundedRect(rect.adjusted(0.5, 0.5, -0.5, -0.5), 8.0, 8.0)
        frame = rect.adjusted(0.5, 0.5, -0.5, -0.5)
        painter.setPen(QPen(QColor(theme.BORDER), 1.0))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(frame, 8.0, 8.0)

        self._draw_grid(painter, plot)

        # Data layers are clipped to the plot rect so log-spaced bars centred on
        # the extreme points can't spill past the frame.
        painter.save()
        painter.setClipRect(plot)
        if self._disp_mag is not None:
            self._draw_bars(painter, plot)
            self._draw_peak_hold(painter, plot)
        self._draw_eq_curve(painter, plot)
        painter.restore()

        painter.end()

    def _draw_grid(self, painter: QPainter, plot: QRectF) -> None:
        """Faint vertical grid + frequency labels + the EQ 0 dB reference line."""
        grid_pen = QPen(_with_alpha(theme.TEXT_MUTED, 60), 1.0)
        painter.setBrush(Qt.BrushStyle.NoBrush)

        # Vertical frequency grid lines.
        painter.setPen(grid_pen)
        top, bottom = plot.top(), plot.bottom()
        for f in GRID_FREQS:
            x = float(self._x_for_freq(float(f)))
            painter.drawLine(QPointF(x, top), QPointF(x, bottom))

        # Horizontal EQ 0 dB reference line.
        y0 = float(self._y_for_gain(0.0))
        painter.setPen(QPen(_with_alpha(theme.TEXT_MUTED, 80), 1.0))
        painter.drawLine(QPointF(plot.left(), y0), QPointF(plot.right(), y0))

        # Frequency labels below the plot.
        font = painter.font()
        font.setPixelSize(theme.FS_SECONDARY)
        painter.setFont(font)
        painter.setPen(QPen(QColor(theme.TEXT_MUTED)))
        label_top = plot.bottom() + 2.0
        label_h = self._MARGIN_B - 2.0
        for f in GRID_FREQS:
            x = float(self._x_for_freq(float(f)))
            box = QRectF(x - 24.0, label_top, 48.0, label_h)
            painter.drawText(
                box,
                int(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop),
                _fmt_freq(f),
            )

    def _draw_bars(self, painter: QPainter, plot: QRectF) -> None:
        """Green spectrum bars from the -60 dB baseline up to each level."""
        xs = np.asarray(self._x_for_freq(self._disp_freqs), dtype=np.float64)
        mags = np.clip(self._disp_mag, LEVEL_MIN_DB, LEVEL_MAX_DB)
        tops = np.asarray(self._y_for_level(mags), dtype=np.float64)
        baseline = float(self._y_for_level(LEVEL_MIN_DB))

        n = xs.size
        if n >= 2:
            widths = np.empty(n, dtype=np.float64)
            widths[:-1] = np.diff(xs)
            widths[-1] = widths[-2]
        else:
            widths = np.full(n, 6.0, dtype=np.float64)

        bar_color = _with_alpha(theme.SPECTRUM, int(round(theme.SPECTRUM_ALPHA * 255)))
        painter.setPen(Qt.PenStyle.NoPen)
        for i in range(n):
            w = widths[i] - self._BAR_GAP
            if w < 1.0:
                w = 1.0
            height = baseline - tops[i]
            if height <= 0.0:
                continue
            painter.fillRect(QRectF(xs[i] - w / 2.0, tops[i], w, height), bar_color)

    def _draw_peak_hold(self, painter: QPainter, plot: QRectF) -> None:
        """Thin dashed amber line connecting the held peak values."""
        n = self._disp_freqs.size
        if n < 2:
            return
        xs = np.asarray(self._x_for_freq(self._disp_freqs), dtype=np.float64)
        peaks = np.clip(self._peak_vals, LEVEL_MIN_DB, LEVEL_MAX_DB)
        ys = np.asarray(self._y_for_level(peaks), dtype=np.float64)

        pen = QPen(QColor(theme.PEAK_HOLD), 1.0)
        pen.setStyle(Qt.PenStyle.DashLine)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPolyline(_polyline(xs, ys))

    def _draw_eq_curve(self, painter: QPainter, plot: QRectF) -> None:
        """Solid 2px blue EQ response polyline on the +/-24 dB gain axis."""
        if self._eq_freqs is None or self._eq_gains is None:
            return
        f = self._eq_freqs
        g = self._eq_gains
        n = min(f.size, g.size)
        if n < 2:
            return
        xs = np.asarray(self._x_for_freq(f[:n]), dtype=np.float64)
        ys = np.asarray(self._y_for_gain(g[:n]), dtype=np.float64)

        pen = QPen(QColor(theme.ACCENT), 2.0)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPolyline(_polyline(xs, ys))


# --------------------------------------------------------------------------- #
# Small drawing helpers                                                        #
# --------------------------------------------------------------------------- #
def _with_alpha(hex_color: str, alpha: int) -> QColor:
    """Return ``hex_color`` as a :class:`QColor` with the given 0-255 alpha."""
    c = QColor(hex_color)
    c.setAlpha(int(alpha))
    return c


def _polyline(xs: np.ndarray, ys: np.ndarray) -> QPolygonF:
    """Build a :class:`QPolygonF` from parallel X/Y pixel arrays."""
    return QPolygonF([QPointF(float(x), float(y)) for x, y in zip(xs, ys)])


def _fmt_freq(f: float) -> str:
    """Format a grid frequency: 63/125/... and 1k/2k/... at and above 1 kHz."""
    if f >= 1000:
        khz = f / 1000.0
        return f"{int(khz)}k" if khz == int(khz) else f"{khz:g}k"
    return f"{int(f)}"
