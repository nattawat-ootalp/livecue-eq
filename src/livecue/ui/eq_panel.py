"""Right-hand EQ panel for LiveCue EQ.

This is the large (~75 % width) control surface that sits to the right of the
cue list.  Top to bottom it shows:

* a :class:`SpectrumGraph` (the big live visual, with the blue EQ overlay),
* a two-tab editor -- a 31-band graphic *Room EQ* and an 8-band parametric
  *Track EQ*,
* a shared bottom bar with the spectrum-source toggle (pre/post Room EQ), the
  momentary A/B raw-audio bypass buttons and the master Room-EQ on/off switch.

The widget is intentionally *dumb about persistence*: it owns no preset data and
no engine handles.  It exposes plain Qt signals that the main window wires to
the audio engine and the session model, and a small set of ``set_*`` methods the
main window calls to push state back down.  Every programmatic update blocks
signals so pushing state never bounces back out as a spurious change.

The spectrum widget is a project dependency (``livecue.ui.spectrum``).  When
that module is unavailable a small, fully functional fallback defined at the
bottom of this file is used instead, so the panel renders and computes its
overlay on its own.
"""

from __future__ import annotations

import numpy as np
from PySide6.QtCore import QEvent, QPointF, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFrame,
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from livecue.audio import dsp
from livecue.ui import theme

try:  # The spectrum widget is normally provided by the project.
    from livecue.ui.spectrum import SpectrumGraph, spectrum_fft
except Exception:  # pragma: no cover - fallback when the module is absent.
    SpectrumGraph, spectrum_fft = None, None  # defined for real at end of file.


# Log-spaced grid used for the EQ overlay curve (20 Hz .. 20 kHz).
_GRID = np.logspace(np.log10(20.0), np.log10(20000.0), 256)

# Integer <-> dB scaling for the gain sliders (0.1 dB steps).
_ROOM_INT = 10          # -120 .. 120  == -12.0 .. 12.0 dB
_TRACK_INT = 10         # -180 .. 180  == -18.0 .. 18.0 dB


def _fmt_hz(freq: float) -> str:
    """Exact frequency for tooltips, e.g. ``31.5`` or ``1000``."""
    return f"{float(freq):g}"


def _fmt_hz_short(freq: float) -> str:
    """Compact axis label, e.g. ``63`` or ``16k``."""
    f = float(freq)
    if f >= 1000:
        v = f / 1000.0
        return f"{v:.0f}k" if v == int(v) else f"{v:.1f}k"
    return f"{f:.0f}" if f == int(f) else f"{f:.1f}"


class _RoomSlider(QSlider):
    """Vertical slider that resets to 0 on double-click."""

    doubleClicked = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(Qt.Vertical, parent)

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802 (Qt override)
        self.doubleClicked.emit()
        super().mouseDoubleClickEvent(event)


class _FreqSpin(QDoubleSpinBox):
    """Frequency spin box whose arrows/wheel step *multiplicatively*.

    Each step is a semitone (``2 ** (1/12)``) so the control has an even,
    logarithmic feel across the full 20 Hz .. 20 kHz range.
    """

    def stepBy(self, steps: int) -> None:  # noqa: N802 (Qt override)
        self.setValue(self.value() * (2.0 ** (steps / 12.0)))


class _TrackColumn:
    """Lightweight holder for the widgets of a single Track-EQ band."""

    __slots__ = ("container", "type", "gain", "freq", "q", "enable")

    def __init__(self, container: QWidget, type_: QComboBox, gain: QSlider,
                 freq: _FreqSpin, q: QDoubleSpinBox, enable: QCheckBox) -> None:
        self.container = container
        self.type = type_
        self.gain = gain
        self.freq = freq
        self.q = q
        self.enable = enable


class EqPanel(QWidget):
    """Spectrum + Room/Track EQ editor with a shared bottom control bar."""

    # -- Signals (exact names/shapes the main window connects to) ----------- #
    roomGainsChanged = Signal(list)         # 31 floats, live while dragging
    roomEnabledChanged = Signal(bool)
    trackBandsChanged = Signal(list)        # 8 band dicts, live
    spectrumSourceChanged = Signal(str)     # "pre" | "post"
    slotBypassChanged = Signal(str, bool)   # ("A"|"B", is_pressed)
    presetApplied = Signal(str)             # preset name applied to track
    presetSaveRequested = Signal(str, list)  # (name, current 8 bands)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("Panel")

        # Guards emissions while state is pushed in programmatically.
        self._suppress = True
        self._rehearse = True

        # Working state mirrored by the controls.
        self._room_gains: list[float] = [0.0] * dsp.ROOM_EQ_BANDS
        self._bands: list[dict] = dsp.default_track_bands()
        self._track_file: str | None = None
        self._preset: str | None = None

        # Interaction tracking for is_user_interacting().
        self._active_sliders: set = set()
        self._focused: set = set()

        self._room_sliders: list[_RoomSlider] = []
        self._track_cols: list[_TrackColumn] = []

        self._graph = SpectrumGraph()
        self._graph.setSizePolicy(QSizePolicy.Policy.Expanding,
                                  QSizePolicy.Policy.Expanding)
        self._graph.setMinimumHeight(150)
        self.graph = self._graph  # public alias for the host, if useful.

        self._tabs = QTabWidget()
        self._tabs.addTab(self._build_room_tab(), "Room EQ · Graphic 31")
        self._tabs.addTab(self._build_track_tab(), "Track EQ · 8")
        self._tabs.currentChanged.connect(lambda _idx: self._update_curve())

        root = QVBoxLayout(self)
        root.setContentsMargins(8, 8, 8, 8)
        root.setSpacing(8)
        root.addWidget(self._graph, 4)
        root.addWidget(self._tabs, 6)
        root.addWidget(self._build_bottom_bar(), 0)

        self._suppress = False
        self._update_curve()

    # =================================================================== #
    # Construction helpers                                                #
    # =================================================================== #
    def _build_room_tab(self) -> QWidget:
        """Build the 31 vertical graphic-EQ sliders with sparse labels."""
        page = QWidget()
        page.setObjectName("Card")
        self._room_page = page

        strip = QWidget()
        row = QHBoxLayout(strip)
        row.setContentsMargins(6, 8, 6, 6)
        row.setSpacing(2)

        for i, freq in enumerate(dsp.ROOM_EQ_FREQS):
            col = QWidget()
            col.setFixedWidth(27)
            cbox = QVBoxLayout(col)
            cbox.setContentsMargins(0, 0, 0, 0)
            cbox.setSpacing(3)

            slider = _RoomSlider()
            slider.setRange(-12 * _ROOM_INT, 12 * _ROOM_INT)
            slider.setValue(0)
            slider.setSizePolicy(QSizePolicy.Policy.Fixed,
                                 QSizePolicy.Policy.Expanding)
            slider.setMinimumHeight(120)
            slider.setToolTip(self._room_tooltip(i))
            slider.valueChanged.connect(
                lambda v, idx=i: self._on_room_slider(idx, v))
            slider.doubleClicked.connect(
                lambda idx=i: self._reset_room_slider(idx))

            label = QLabel(_fmt_hz_short(freq)
                           if freq in dsp.ROOM_EQ_LABEL_FREQS else "")
            label.setProperty("muted", True)
            label.setAlignment(Qt.AlignHCenter | Qt.AlignTop)
            label.setFixedHeight(16)

            cbox.addWidget(slider, 1, Qt.AlignHCenter)
            cbox.addWidget(label, 0)
            row.addWidget(col)
            self._room_sliders.append(slider)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(strip)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)

        lay = QVBoxLayout(page)
        lay.setContentsMargins(2, 2, 2, 2)
        lay.addWidget(scroll)

        # Dim + disable the whole page in show mode.
        self._room_dim = QGraphicsOpacityEffect(page)
        self._room_dim.setOpacity(1.0)
        page.setGraphicsEffect(self._room_dim)
        return page

    def _build_track_tab(self) -> QWidget:
        """Build the 8 parametric-band columns plus the preset row."""
        page = QWidget()
        page.setObjectName("Card")

        self._track_header = QLabel("")
        self._track_header.setProperty("muted", True)

        bands_widget = QWidget()
        self._track_bands_widget = bands_widget
        bands_row = QHBoxLayout(bands_widget)
        bands_row.setContentsMargins(6, 4, 6, 4)
        bands_row.setSpacing(4)
        for i in range(dsp.TRACK_EQ_BANDS):
            col = self._build_track_column(i)
            bands_row.addWidget(col.container)
            self._track_cols.append(col)
        bands_row.addStretch(1)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(bands_widget)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)

        # Preset row.
        preset_row = QHBoxLayout()
        preset_row.setContentsMargins(6, 0, 6, 4)
        preset_row.setSpacing(6)
        preset_row.addWidget(QLabel("Preset"))
        self._preset_combo = QComboBox()
        self._preset_combo.setMinimumWidth(160)
        self._preset_combo.activated.connect(self._on_preset_activated)
        preset_row.addWidget(self._preset_combo)
        self._save_btn = QPushButton("บันทึกเป็นพรีเซ็ต")  # save as preset
        self._save_btn.clicked.connect(self._on_save_preset)
        preset_row.addWidget(self._save_btn)
        preset_row.addStretch(1)
        self._pin_btn = QPushButton("\U0001f4cc")  # pin
        self._pin_btn.setCheckable(True)
        self._pin_btn.setToolTip("Pin: keep this track shown; do not "
                                 "auto-switch to a newly playing file")
        preset_row.addWidget(self._pin_btn)

        lay = QVBoxLayout(page)
        lay.setContentsMargins(2, 4, 2, 2)
        lay.setSpacing(4)
        lay.addWidget(self._track_header)
        lay.addWidget(scroll, 1)
        lay.addLayout(preset_row)
        return page

    def _build_track_column(self, index: int) -> _TrackColumn:
        """Build one parametric band column (type/gain/freq/Q/enable)."""
        container = QWidget()
        container.setFixedWidth(112)
        box = QVBoxLayout(container)
        box.setContentsMargins(2, 2, 2, 2)
        box.setSpacing(4)

        num = QLabel(str(index + 1))
        num.setProperty("muted", True)
        num.setAlignment(Qt.AlignHCenter)

        type_box = QComboBox()
        type_box.addItems(list(dsp.TRACK_EQ_TYPES))
        type_box.currentIndexChanged.connect(self._on_track_changed)
        type_box.installEventFilter(self)

        gain = QSlider(Qt.Vertical)
        gain.setRange(-18 * _TRACK_INT, 18 * _TRACK_INT)
        gain.setValue(0)
        gain.setFixedHeight(120)
        gain.setSizePolicy(QSizePolicy.Policy.Preferred,
                           QSizePolicy.Policy.Fixed)
        gain.valueChanged.connect(self._on_track_changed)
        gain.sliderPressed.connect(lambda s=gain: self._active_sliders.add(s))
        gain.sliderReleased.connect(
            lambda s=gain: self._active_sliders.discard(s))

        freq = _FreqSpin()
        freq.setDecimals(0)
        freq.setRange(dsp.TRACK_EQ_FREQ_MIN, dsp.TRACK_EQ_FREQ_MAX)
        freq.setSuffix(" Hz")
        freq.setValue(1000)
        freq.valueChanged.connect(self._on_track_changed)
        freq.installEventFilter(self)

        q = QDoubleSpinBox()
        q.setDecimals(3)
        q.setRange(dsp.TRACK_EQ_Q_MIN, dsp.TRACK_EQ_Q_MAX)
        q.setSingleStep(0.1)
        q.setValue(1.0)
        q.setToolTip("Q (bandwidth)")
        q.valueChanged.connect(self._on_track_changed)
        q.installEventFilter(self)

        enable = QCheckBox("on")
        enable.setChecked(True)
        enable.toggled.connect(self._on_track_changed)

        box.addWidget(num, 0)
        box.addWidget(type_box, 0)
        box.addWidget(gain, 1, Qt.AlignHCenter)
        box.addWidget(QLabel("f"), 0)
        box.addWidget(freq, 0)
        box.addWidget(QLabel("Q"), 0)
        box.addWidget(q, 0)
        box.addWidget(enable, 0)

        return _TrackColumn(container, type_box, gain, freq, q, enable)

    def _build_bottom_bar(self) -> QWidget:
        """Build the shared bottom control row."""
        bar = QFrame()
        bar.setObjectName("Card")
        lay = QHBoxLayout(bar)
        lay.setContentsMargins(10, 6, 10, 6)
        lay.setSpacing(8)

        lay.addWidget(QLabel("Spectrum:"))
        self._pre_btn = QPushButton("Pre")
        self._post_btn = QPushButton("Post Room EQ")
        for btn in (self._pre_btn, self._post_btn):
            btn.setCheckable(True)
        self._source_group = QButtonGroup(self)
        self._source_group.setExclusive(True)
        self._source_group.addButton(self._pre_btn)
        self._source_group.addButton(self._post_btn)
        self._post_btn.setChecked(True)  # engine default is "post"
        self._pre_btn.toggled.connect(self._on_source_toggled)
        lay.addWidget(self._pre_btn)
        lay.addWidget(self._post_btn)

        lay.addSpacing(12)
        self._bypass_a = QPushButton("Bypass A")
        self._bypass_b = QPushButton("Bypass B")
        for slot, btn in (("A", self._bypass_a), ("B", self._bypass_b)):
            btn.setToolTip(f"Hold to hear raw audio (slot {slot})")
            btn.pressed.connect(
                lambda s=slot: self.slotBypassChanged.emit(s, True))
            btn.released.connect(
                lambda s=slot: self.slotBypassChanged.emit(s, False))
            lay.addWidget(btn)

        lay.addStretch(1)
        self._room_enabled_cb = QCheckBox("Room EQ")
        self._room_enabled_cb.setChecked(True)
        self._room_enabled_cb.toggled.connect(self._on_room_enabled)
        lay.addWidget(self._room_enabled_cb)
        return bar

    # =================================================================== #
    # Control-change handlers                                             #
    # =================================================================== #
    def _room_tooltip(self, index: int) -> str:
        return (f"{_fmt_hz(dsp.ROOM_EQ_FREQS[index])} Hz\n"
                f"{self._room_gains[index]:+.1f} dB")

    def _on_room_slider(self, index: int, value: int) -> None:
        gain = value / _ROOM_INT
        self._room_gains[index] = gain
        self._room_sliders[index].setToolTip(self._room_tooltip(index))
        if not self._suppress:
            self.roomGainsChanged.emit(list(self._room_gains))
            if self.current_tab() == "room":
                self._update_curve()

    def _reset_room_slider(self, index: int) -> None:
        self._room_sliders[index].setValue(0)  # triggers _on_room_slider

    def _on_room_enabled(self, checked: bool) -> None:
        if not self._suppress:
            self.roomEnabledChanged.emit(bool(checked))

    def _on_track_changed(self, *args) -> None:
        self._bands = self._read_bands()
        if not self._suppress:
            self.trackBandsChanged.emit([dict(b) for b in self._bands])
            if self.current_tab() == "track":
                self._update_curve()

    def _read_bands(self) -> list[dict]:
        bands: list[dict] = []
        for col in self._track_cols:
            bands.append({
                "type": col.type.currentText(),
                "freq": float(col.freq.value()),
                "gain": col.gain.value() / _TRACK_INT,
                "q": float(col.q.value()),
                "enabled": bool(col.enable.isChecked()),
            })
        return bands

    def _on_source_toggled(self, _checked: bool) -> None:
        source = "pre" if self._pre_btn.isChecked() else "post"
        self._graph.clear_peak_hold()
        if not self._suppress:
            self.spectrumSourceChanged.emit(source)

    def _on_preset_activated(self, _index: int) -> None:
        name = self._preset_combo.currentText()
        if not name:
            return
        self._preset = name
        # The panel owns no preset band data; the host applies the bands to the
        # controls (via set_track_file) in response to presetApplied.
        self.presetApplied.emit(name)

    def _on_save_preset(self) -> None:
        name, ok = QInputDialog.getText(self, "Save preset", "Preset name:")
        name = name.strip() if ok else ""
        if name:
            self.presetSaveRequested.emit(name, [dict(b) for b in self._bands])

    def _update_curve(self) -> None:
        """Recompute and push the blue EQ overlay for the active tab."""
        if self.current_tab() == "room":
            sos = dsp.build_room_sos(self._room_gains)
        else:
            sos = dsp.build_track_sos(self._bands)
        curve = dsp.eq_response_db(sos, _GRID)
        self._graph.set_eq_curve(_GRID, curve)

    # =================================================================== #
    # Public API (called by the main window)                              #
    # =================================================================== #
    def set_room(self, gains: list, enabled: bool) -> None:
        """Set the 31 sliders + the on/off checkbox without emitting."""
        self._suppress = True
        try:
            for i, slider in enumerate(self._room_sliders):
                g = float(gains[i]) if i < len(gains) else 0.0
                slider.blockSignals(True)
                slider.setValue(int(round(g * _ROOM_INT)))
                slider.blockSignals(False)
                self._room_gains[i] = slider.value() / _ROOM_INT
                slider.setToolTip(self._room_tooltip(i))
            self._room_enabled_cb.blockSignals(True)
            self._room_enabled_cb.setChecked(bool(enabled))
            self._room_enabled_cb.blockSignals(False)
        finally:
            self._suppress = False
        if self.current_tab() == "room":
            self._update_curve()

    def set_track_file(self, filename: str | None, display: str,
                       bands: list, preset: str | None) -> None:
        """Load the Track tab controls from ``bands`` without emitting."""
        self._track_file = filename
        self._suppress = True
        try:
            self._track_header.setText(display or "")
            self._apply_bands_to_controls(bands)
            self._preset = preset
            if preset is not None:
                idx = self._preset_combo.findText(preset)
                if idx >= 0:
                    self._preset_combo.blockSignals(True)
                    self._preset_combo.setCurrentIndex(idx)
                    self._preset_combo.blockSignals(False)
            self._set_track_controls_enabled(filename is not None)
        finally:
            self._suppress = False
        if self.current_tab() == "track":
            self._update_curve()

    def _apply_bands_to_controls(self, bands: list) -> None:
        """Push a working band list onto the 8 columns (signals blocked)."""
        working = [dict(b) for b in bands]
        for col, band in zip(self._track_cols, working):
            for widget in (col.type, col.gain, col.freq, col.q, col.enable):
                widget.blockSignals(True)
            ti = col.type.findText(str(band.get("type", "peak")))
            col.type.setCurrentIndex(ti if ti >= 0 else 0)
            col.gain.setValue(int(round(float(band.get("gain", 0.0))
                                        * _TRACK_INT)))
            col.freq.setValue(float(band.get("freq", 1000.0)))
            col.q.setValue(float(band.get("q", 1.0)))
            col.enable.setChecked(bool(band.get("enabled", True)))
            for widget in (col.type, col.gain, col.freq, col.q, col.enable):
                widget.blockSignals(False)
        self._bands = self._read_bands()

    def _set_track_controls_enabled(self, enabled: bool) -> None:
        # Pin stays live always; it governs auto-switching, not the track.
        self._track_bands_widget.setEnabled(enabled)
        self._preset_combo.setEnabled(enabled)
        self._save_btn.setEnabled(enabled)

    def set_presets(self, names: list) -> None:
        """Populate the preset combo, preserving the current selection."""
        self._preset_combo.blockSignals(True)
        keep = self._preset if self._preset is not None \
            else self._preset_combo.currentText()
        self._preset_combo.clear()
        self._preset_combo.addItems([str(n) for n in names])
        if keep:
            idx = self._preset_combo.findText(keep)
            if idx >= 0:
                self._preset_combo.setCurrentIndex(idx)
        self._preset_combo.blockSignals(False)

    def set_mode(self, rehearse: bool) -> None:
        """Show mode disables/dims the Room tab; Track stays editable."""
        self._rehearse = bool(rehearse)
        self._room_page.setEnabled(rehearse)
        self._room_dim.setOpacity(1.0 if rehearse else 0.4)

    def update_spectrum(self, samples) -> None:
        """Compute the FFT of ``samples`` and push it to the graph (~30 fps)."""
        if samples is None:
            return
        freqs, mag_db = spectrum_fft(samples)
        self._graph.set_spectrum(freqs, mag_db)

    def is_user_interacting(self) -> bool:
        """True while a Track control is actively being dragged/focused."""
        return bool(self._active_sliders or self._focused)

    def is_pinned(self) -> bool:
        """True when the panel should not auto-switch to a new file."""
        return self._pin_btn.isChecked()

    def current_tab(self) -> str:
        """Return ``"room"`` or ``"track"`` for the visible tab."""
        return "room" if self._tabs.currentIndex() == 0 else "track"

    # =================================================================== #
    # Qt event handling                                                   #
    # =================================================================== #
    def eventFilter(self, obj, event) -> bool:  # noqa: N802 (Qt override)
        et = event.type()
        if et == QEvent.Type.FocusIn:
            self._focused.add(obj)
        elif et == QEvent.Type.FocusOut:
            self._focused.discard(obj)
        return super().eventFilter(obj, event)


# ======================================================================= #
# Fallback spectrum widget                                                #
# ----------------------------------------------------------------------- #
# Used only when livecue.ui.spectrum is unavailable.  It provides the same
# public surface (set_spectrum/set_eq_curve/clear_peak_hold + spectrum_fft)
# so EqPanel is self-sufficient for rendering and overlay computation.
# ======================================================================= #
if SpectrumGraph is None or spectrum_fft is None:

    def spectrum_fft(samples, fs: int = 48000, fft_size: int = 2048):
        """Hann-windowed dBFS magnitude spectrum of ``samples``."""
        x = np.asarray(samples, dtype=np.float64).ravel()
        if x.size == 0:
            x = np.zeros(fft_size, dtype=np.float64)
        elif x.size >= fft_size:
            x = x[-fft_size:]
        else:
            x = np.pad(x, (fft_size - x.size, 0))
        win = np.hanning(fft_size)
        spec = np.fft.rfft(x * win)
        norm = 2.0 / max(float(win.sum()), 1e-12)
        mag_db = 20.0 * np.log10(np.abs(spec) * norm + 1e-12)
        freqs = np.fft.rfftfreq(fft_size, 1.0 / fs)
        return freqs, mag_db

    class SpectrumGraph(QWidget):
        """Minimal live spectrum + EQ-overlay painter (fallback)."""

        _F_MIN, _F_MAX = 20.0, 20000.0
        _DB_TOP, _DB_BOT = 6.0, -90.0        # spectrum dB window
        _EQ_RANGE = 18.0                     # +/- dB for the overlay curve

        def __init__(self, parent: QWidget | None = None) -> None:
            super().__init__(parent)
            self.setMinimumHeight(160)
            self.setSizePolicy(QSizePolicy.Policy.Expanding,
                               QSizePolicy.Policy.Expanding)
            self._sf = None
            self._sm = None
            self._cf = None
            self._cg = None

        def set_spectrum(self, freqs, mag_db) -> None:
            self._sf = np.asarray(freqs, dtype=np.float64)
            self._sm = np.asarray(mag_db, dtype=np.float64)
            self.update()

        def set_eq_curve(self, freqs, gains_db) -> None:
            self._cf = np.asarray(freqs, dtype=np.float64)
            self._cg = np.asarray(gains_db, dtype=np.float64)
            self.update()

        def clear_peak_hold(self) -> None:
            self.update()

        def _x(self, freq: np.ndarray, w: int) -> np.ndarray:
            lo, hi = np.log10(self._F_MIN), np.log10(self._F_MAX)
            f = np.clip(freq, self._F_MIN, self._F_MAX)
            return (np.log10(f) - lo) / (hi - lo) * w

        def paintEvent(self, event) -> None:  # noqa: N802 (Qt override)
            w, h = self.width(), self.height()
            p = QPainter(self)
            p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            p.fillRect(self.rect(), QColor(theme.PANEL_BG))
            p.setPen(QPen(QColor(theme.BORDER), 1))
            p.drawRect(0, 0, w - 1, h - 1)

            mid = h / 2.0
            p.drawLine(0, int(mid), w, int(mid))

            if self._sf is not None and self._sm is not None and self._sf.size:
                xs = self._x(self._sf, w)
                span = self._DB_TOP - self._DB_BOT
                ys = (self._DB_TOP - np.clip(self._sm, self._DB_BOT,
                                             self._DB_TOP)) / span * h
                col = QColor(theme.SPECTRUM)
                col.setAlphaF(theme.SPECTRUM_ALPHA)
                p.setPen(QPen(col, 1))
                poly = QPolygonF([QPointF(float(x), float(y))
                                  for x, y in zip(xs, ys)])
                p.drawPolyline(poly)

            if self._cf is not None and self._cg is not None and self._cf.size:
                xs = self._x(self._cf, w)
                ys = mid - np.clip(self._cg, -self._EQ_RANGE, self._EQ_RANGE) \
                    / self._EQ_RANGE * (mid * 0.8)
                p.setPen(QPen(QColor(theme.ACCENT), 2))
                poly = QPolygonF([QPointF(float(x), float(y))
                                  for x, y in zip(xs, ys)])
                p.drawPolyline(poly)
            p.end()
