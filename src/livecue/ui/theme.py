"""Visual theme — a single high-contrast light palette.

Events happen in bright rooms where ambient light washes out the screen, so the
palette is deliberately punchy (warm off-white grounds, ~15:1 body-text
contrast) rather than soft.  There is one theme on purpose: no dark mode, no
glaring white pop-ups.  Everything else in the UI pulls its colours, fonts and
QSS from here so the look stays consistent.
"""

from __future__ import annotations

# --------------------------------------------------------------------------- #
# Palette                                                                      #
# --------------------------------------------------------------------------- #
WINDOW_BG = "#F4F2ED"        # window background (warm off-white)
PANEL_BG = "#FBFAF7"         # panels / cards
BORDER = "#DDD9D0"
TEXT = "#1F1E1B"             # primary text (~15:1 on PANEL_BG)
TEXT_MUTED = "#6B6862"       # secondary text
ACCENT = "#1B5FA8"           # EQ curve / active values (brand blue)
SPECTRUM = "#1D9E75"         # spectrum bars (drawn at 0.40 opacity)
SPECTRUM_ALPHA = 0.40
PEAK_HOLD = "#B06A00"        # peak-hold line (dashed)
GO_GREEN = "#1D7A4D"         # GO button (solid, white text)
STOP_RED = "#B3261E"         # stop button
WARNING = "#B06A00"

# Countdown card thresholds — the whole card changes fill (a text-colour change
# alone is invisible under stage lighting).
COUNTDOWN_NORMAL_BG = "#FBFAF7"
COUNTDOWN_NORMAL_FG = "#1F1E1B"
COUNTDOWN_WARN_BG = "#B06A00"       # <= 10 s (solid)
COUNTDOWN_WARN_FG = "#FFFFFF"
COUNTDOWN_CRIT_BG = "#B3261E"       # <= 5 s (solid)
COUNTDOWN_CRIT_FG = "#FFFFFF"

# Selection / subtle hover fills derived from the accent.
SELECT_BG = "#E7EEF6"
HOVER_BG = "#EFEDE7"
STANDBY_BORDER = "#1D7A4D"

# --------------------------------------------------------------------------- #
# Typography                                                                   #
# --------------------------------------------------------------------------- #
FONT_FAMILY = '"Segoe UI", "Noto Sans Thai", sans-serif'
FS_SECONDARY = 11
FS_NORMAL = 13
FS_QUEUE = 16
FS_GO = 24
FS_COUNTDOWN = 44
W_REGULAR = 400
W_MEDIUM = 500


def countdown_colors(remaining_s: float) -> tuple[str, str]:
    """Return ``(background, foreground)`` for the remaining-time card."""
    if remaining_s <= 5.0:
        return COUNTDOWN_CRIT_BG, COUNTDOWN_CRIT_FG
    if remaining_s <= 10.0:
        return COUNTDOWN_WARN_BG, COUNTDOWN_WARN_FG
    return COUNTDOWN_NORMAL_BG, COUNTDOWN_NORMAL_FG


def qss() -> str:
    """Return the global application stylesheet."""
    return f"""
    * {{
        font-family: {FONT_FAMILY};
        font-size: {FS_NORMAL}px;
        font-weight: {W_REGULAR};
        color: {TEXT};
    }}
    QWidget {{ background: {WINDOW_BG}; }}
    QMainWindow, QDialog {{ background: {WINDOW_BG}; }}

    QFrame#Panel, QFrame#Card {{
        background: {PANEL_BG};
        border: 1px solid {BORDER};
        border-radius: 8px;
    }}

    QLabel {{ background: transparent; }}
    QLabel[muted="true"] {{ color: {TEXT_MUTED}; font-size: {FS_SECONDARY}px; }}
    QLabel[heading="true"] {{ font-size: {FS_QUEUE}px; font-weight: {W_MEDIUM}; }}

    /* Header bar */
    QFrame#Header {{
        background: {PANEL_BG};
        border-bottom: 1px solid {BORDER};
    }}

    /* Buttons */
    QPushButton {{
        background: {PANEL_BG};
        border: 1px solid {BORDER};
        border-radius: 6px;
        padding: 6px 12px;
        font-weight: {W_MEDIUM};
    }}
    QPushButton:hover {{ background: {HOVER_BG}; }}
    QPushButton:pressed {{ background: {SELECT_BG}; }}
    QPushButton:checked {{
        background: {SELECT_BG};
        border: 1px solid {ACCENT};
        color: {ACCENT};
    }}
    QPushButton:disabled {{ color: {TEXT_MUTED}; background: {WINDOW_BG}; }}

    QPushButton#GoButton {{
        background: {GO_GREEN};
        color: #FFFFFF;
        border: none;
        border-radius: 10px;
        font-size: {FS_GO}px;
        font-weight: {W_MEDIUM};
    }}
    QPushButton#GoButton:hover {{ background: #218A57; }}
    QPushButton#GoButton:pressed {{ background: #17603C; }}
    QPushButton#GoButton:disabled {{ background: #A9B7AE; color: #EEF3EF; }}

    QPushButton#StopButton {{
        background: {PANEL_BG};
        color: {STOP_RED};
        border: 2px solid {STOP_RED};
        border-radius: 10px;
        font-weight: {W_MEDIUM};
    }}
    QPushButton#StopButton:pressed {{ background: {STOP_RED}; color: #FFFFFF; }}

    /* Inputs */
    QComboBox, QLineEdit, QSpinBox, QDoubleSpinBox {{
        background: {PANEL_BG};
        border: 1px solid {BORDER};
        border-radius: 6px;
        padding: 4px 8px;
        selection-background-color: {ACCENT};
        selection-color: #FFFFFF;
    }}
    QComboBox:focus, QLineEdit:focus {{ border: 1px solid {ACCENT}; }}
    QComboBox QAbstractItemView {{
        background: {PANEL_BG};
        border: 1px solid {BORDER};
        selection-background-color: {SELECT_BG};
        selection-color: {TEXT};
    }}

    QCheckBox {{ spacing: 6px; }}

    /* Sliders */
    QSlider::groove:vertical {{
        width: 4px; background: {BORDER}; border-radius: 2px;
    }}
    QSlider::handle:vertical {{
        height: 12px; margin: 0 -6px; border-radius: 6px;
        background: {ACCENT};
    }}
    QSlider::groove:horizontal {{
        height: 4px; background: {BORDER}; border-radius: 2px;
    }}
    QSlider::handle:horizontal {{
        width: 12px; margin: -6px 0; border-radius: 6px;
        background: {ACCENT};
    }}

    /* Scroll areas */
    QScrollArea {{ border: none; background: transparent; }}
    QScrollBar:vertical {{ background: transparent; width: 10px; margin: 0; }}
    QScrollBar::handle:vertical {{
        background: {BORDER}; border-radius: 5px; min-height: 24px;
    }}
    QScrollBar::handle:vertical:hover {{ background: {TEXT_MUTED}; }}
    QScrollBar::add-line, QScrollBar::sub-line {{ height: 0; }}

    /* Tabs */
    QTabBar::tab {{
        background: transparent; padding: 8px 16px;
        border-bottom: 2px solid transparent; font-weight: {W_MEDIUM};
    }}
    QTabBar::tab:selected {{ color: {ACCENT}; border-bottom: 2px solid {ACCENT}; }}
    QTabWidget::pane {{ border: none; }}

    QToolTip {{
        background: {TEXT}; color: {PANEL_BG};
        border: none; padding: 4px 6px;
    }}
    """
