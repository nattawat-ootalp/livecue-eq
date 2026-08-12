"""The bottom transport bar: now-playing countdown, standby, meters, GO/Stop.

The remaining-time card recolors its whole background (amber ≤10 s, red ≤5 s) —
under stage lighting a mere text-colour change is invisible.  Level meters are
two separate L/R rows so a dropped channel is obvious at a glance, and the GO and
Stop buttons are held far apart because one is pressed constantly and the other
ruins the show if hit by mistake.
"""

from __future__ import annotations

import time

from PySide6.QtCore import QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import (
    QFrame,
    QGraphicsDropShadowEffect,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from . import theme


def _fmt_len(seconds: float) -> str:
    seconds = max(0, int(round(seconds)))
    return f"{seconds // 60}:{seconds % 60:02d}"


def _fmt_remaining(seconds: float) -> str:
    if seconds <= 0:
        return "0:00"
    if seconds < 10:
        return f"{seconds:.1f}"
    return _fmt_len(seconds)


class _LevelMeters(QWidget):
    """Two stacked horizontal peak meters (L / R) plus a limiter light."""

    FLOOR_DB = -60.0

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumSize(200, 44)
        self._l = self.FLOOR_DB
        self._r = self.FLOOR_DB
        self._peak_l = self.FLOOR_DB
        self._peak_r = self.FLOOR_DB
        self._reduction = 0.0
        self._last = time.monotonic()

    @staticmethod
    def _to_db(level: float) -> float:
        import math
        return 20.0 * math.log10(max(level, 1e-6))

    def set_levels(self, level_l: float, level_r: float, reduction_db: float):
        now = time.monotonic()
        dt = max(0.0, min(0.2, now - self._last))
        self._last = now
        fall = 40.0 * dt          # dB/s peak fall
        self._l = self._to_db(level_l)
        self._r = self._to_db(level_r)
        self._peak_l = max(self._l, self._peak_l - fall)
        self._peak_r = max(self._r, self._peak_r - fall)
        self._reduction = reduction_db
        self.update()

    def _frac(self, db: float) -> float:
        return max(0.0, min(1.0, (db - self.FLOOR_DB) / (0.0 - self.FLOOR_DB)))

    @staticmethod
    def _dim(_color: QColor) -> QColor:
        return QColor(theme.METER_OFF)   # unlit LED — light grey

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        w = self.width()
        lim_w = 30
        x0 = 16
        bar_w = w - lim_w - 10 - x0
        row_h = 15
        gap = 7
        top = (self.height() - (row_h * 2 + gap)) / 2

        n_seg = 24
        seg_gap = 2.0
        seg_w = (bar_w - (n_seg - 1) * seg_gap) / n_seg
        rng = 0.0 - self.FLOOR_DB
        green = QColor(theme.METER_GREEN)
        amber = QColor(theme.METER_AMBER)
        red = QColor(theme.METER_RED)

        def seg_color(lo_db: float) -> QColor:
            if lo_db >= -3.0:
                return red
            if lo_db >= -9.0:
                return amber
            return green

        # Recessed backing slot for both rows.
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(theme.METER_SLOT))
        p.drawRoundedRect(QRectF(x0 - 3, top - 3,
                                 bar_w + 6, row_h * 2 + gap + 6), 4, 4)

        for row, (label, level, peak) in enumerate(
                (("L", self._l, self._peak_l), ("R", self._r, self._peak_r))):
            y = top + row * (row_h + gap)
            for i in range(n_seg):
                lo_db = self.FLOOR_DB + (i / n_seg) * rng
                seg_hi = lo_db + rng / n_seg
                x = x0 + i * (seg_w + seg_gap)
                base = seg_color(lo_db)
                lit = level >= lo_db
                is_peak = (peak >= lo_db and peak < seg_hi
                           and peak > self.FLOOR_DB + 0.5)
                col = base if (lit or is_peak) else self._dim(base)
                p.setBrush(col)
                p.drawRoundedRect(QRectF(x, y, seg_w, row_h), 1.5, 1.5)
            p.setPen(QColor(theme.TEXT_MUTED))
            p.drawText(0, int(y), 13, row_h, Qt.AlignVCenter | Qt.AlignLeft, label)

        # Limiter reduction LED.
        lit = self._reduction > 0.1
        cx = w - lim_w + 5
        cy = self.height() / 2 - 9
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(theme.STOP_RED) if lit else self._dim(QColor(theme.STOP_RED)))
        p.drawEllipse(int(cx), int(cy), 11, 11)
        p.setPen(QColor(theme.TEXT_MUTED))
        p.drawText(w - lim_w - 2, int(cy + 13), lim_w + 6, 12,
                   Qt.AlignHCenter | Qt.AlignTop, "LIM")


class TransportBar(QFrame):
    goPressed = Signal()
    stopPressed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("Panel")
        self.setFixedHeight(104)
        row = QHBoxLayout(self)
        row.setContentsMargins(12, 8, 12, 8)
        row.setSpacing(14)

        row.addWidget(self._build_now_playing(), 3)
        row.addWidget(self._build_standby(), 2)
        row.addWidget(self._build_meters(), 2)
        row.addStretch(1)
        row.addWidget(self._build_buttons())

        self._np_bg_cache = None

    # ------------------------------------------------------------------ #
    # construction                                                       #
    # ------------------------------------------------------------------ #
    def _build_now_playing(self) -> QWidget:
        card = QFrame()
        card.setObjectName("Card")
        self._np_card = card
        lay = QHBoxLayout(card)
        lay.setContentsMargins(14, 8, 14, 8)
        lay.setSpacing(14)

        left = QVBoxLayout()
        left.setSpacing(1)
        self._np_name = QLabel("—")
        self._np_name.setStyleSheet(
            f"font-size:{theme.FS_QUEUE}px; font-weight:{theme.W_MEDIUM};"
            " background:transparent;")
        self._np_sub = QLabel("")
        self._np_sub.setStyleSheet(
            f"font-size:{theme.FS_SECONDARY}px; color:{theme.TEXT_MUTED};"
            " background:transparent;")
        left.addWidget(QLabel("กำลังเล่น", styleSheet=(
            f"font-size:{theme.FS_SECONDARY}px; color:{theme.TEXT_MUTED};"
            " background:transparent;")))
        left.addWidget(self._np_name)
        left.addWidget(self._np_sub)
        lay.addLayout(left, 1)

        self._np_time = QLabel("—")
        self._np_time.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self._np_time.setStyleSheet(
            f"font-family:{theme.MONO_FAMILY}; font-size:{theme.FS_COUNTDOWN}px;"
            f" font-weight:{theme.W_MEDIUM}; background:transparent;"
            f" color:{theme.COUNTDOWN_NORMAL_FG};")
        lay.addWidget(self._np_time)
        return card

    def _build_standby(self) -> QWidget:
        card = QFrame()
        card.setObjectName("Card")
        lay = QVBoxLayout(card)
        lay.setContentsMargins(14, 8, 14, 8)
        lay.setSpacing(1)
        lay.addWidget(QLabel("สแตนด์บาย", styleSheet=(
            f"font-size:{theme.FS_SECONDARY}px; color:{theme.TEXT_MUTED};"
            " background:transparent;")))
        self._sb_name = QLabel("—")
        self._sb_name.setStyleSheet(
            f"font-size:{theme.FS_NORMAL}px; font-weight:{theme.W_MEDIUM};"
            " background:transparent;")
        lay.addWidget(self._sb_name)
        bottom = QHBoxLayout()
        self._sb_len = QLabel("")
        self._sb_len.setStyleSheet(
            f"font-size:{theme.FS_SECONDARY}px; color:{theme.TEXT_MUTED};"
            " background:transparent;")
        self._sb_ready = QLabel("")
        self._sb_ready.setStyleSheet(
            f"font-size:{theme.FS_SECONDARY}px; background:transparent;")
        bottom.addWidget(self._sb_len)
        bottom.addStretch(1)
        bottom.addWidget(self._sb_ready)
        lay.addLayout(bottom)
        return card

    def _build_meters(self) -> QWidget:
        self._meters = _LevelMeters()
        return self._meters

    def _build_buttons(self) -> QWidget:
        wrap = QWidget()
        lay = QHBoxLayout(wrap)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)

        self._go_btn = QPushButton("GO")
        self._go_btn.setObjectName("GoButton")
        self._go_btn.setMinimumSize(150, 62)
        self._go_btn.setFocusPolicy(Qt.NoFocus)
        self._go_btn.clicked.connect(self.goPressed)
        go_glow = QGraphicsDropShadowEffect(self._go_btn)
        go_glow.setColor(QColor(theme.GO_GREEN))
        go_glow.setBlurRadius(16)
        go_glow.setOffset(0, 0)
        self._go_btn.setGraphicsEffect(go_glow)
        lay.addWidget(self._go_btn)

        lay.addSpacing(30)     # keep Stop well away from GO (>= 26px)

        self._stop_btn = QPushButton("■")
        self._stop_btn.setObjectName("StopButton")
        self._stop_btn.setFixedSize(62, 62)
        self._stop_btn.setToolTip("หยุด (หรือกด Esc ค้าง 1 วินาที)")
        self._stop_btn.setFocusPolicy(Qt.NoFocus)
        self._stop_btn.clicked.connect(self.stopPressed)
        lay.addWidget(self._stop_btn)
        return wrap

    # ------------------------------------------------------------------ #
    # updates (called by the main window timer)                          #
    # ------------------------------------------------------------------ #
    def update_now_playing(self, display_name, filename, preset,
                           remaining, duration):
        if display_name is None:
            self._np_name.setText("—")
            self._np_sub.setText("")
            self._np_time.setText("—")
            self._apply_np_colors(theme.COUNTDOWN_NORMAL_BG,
                                  theme.COUNTDOWN_NORMAL_FG)
            return
        self._np_name.setText(display_name)
        sub = filename or ""
        if preset:
            sub += f"  ·  {preset}"
        self._np_sub.setText(sub)
        self._np_time.setText(_fmt_remaining(remaining))
        bg, fg = theme.countdown_colors(remaining)
        self._apply_np_colors(bg, fg)

    def _apply_np_colors(self, bg: str, fg: str):
        if self._np_bg_cache == (bg, fg):
            return
        self._np_bg_cache = (bg, fg)
        self._np_card.setStyleSheet(
            f"QFrame#Card {{ background:{bg}; border:1px solid {theme.BORDER};"
            " border-radius:8px; }}")
        muted = theme.TEXT_MUTED if bg == theme.COUNTDOWN_NORMAL_BG else fg
        self._np_name.setStyleSheet(
            f"font-size:{theme.FS_QUEUE}px; font-weight:{theme.W_MEDIUM};"
            f" color:{fg}; background:transparent;")
        self._np_time.setStyleSheet(
            f"font-family:{theme.MONO_FAMILY}; font-size:{theme.FS_COUNTDOWN}px;"
            f" font-weight:{theme.W_MEDIUM}; color:{fg}; background:transparent;")
        self._np_sub.setStyleSheet(
            f"font-size:{theme.FS_SECONDARY}px; color:{muted};"
            " background:transparent;")

    def update_standby(self, display_name, length, ready):
        if display_name is None:
            self._sb_name.setText("—")
            self._sb_len.setText("")
            self._sb_ready.setText("")
            return
        self._sb_name.setText(display_name)
        self._sb_len.setText(_fmt_len(length) if length else "")
        if ready:
            self._sb_ready.setText("● พร้อมยิง")
            self._sb_ready.setStyleSheet(
                f"font-size:{theme.FS_SECONDARY}px; color:{theme.GO_GREEN};"
                " background:transparent;")
        else:
            self._sb_ready.setText("กำลังโหลด…")
            self._sb_ready.setStyleSheet(
                f"font-size:{theme.FS_SECONDARY}px; color:{theme.TEXT_MUTED};"
                " background:transparent;")

    def update_meters(self, level_l, level_r, reduction_db):
        self._meters.set_levels(level_l, level_r, reduction_db)

    def flash_go(self):
        self._go_btn.setStyleSheet(
            "background:#3AA972; color:#FFFFFF; border:none;"
            f" border-radius:10px; font-size:{theme.FS_GO}px;"
            f" font-weight:{theme.W_MEDIUM};")
        QTimer.singleShot(140, lambda: self._go_btn.setStyleSheet(""))

    def set_go_enabled(self, enabled: bool):
        self._go_btn.setEnabled(bool(enabled))
