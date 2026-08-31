"""Visual theme — modern skeuomorphism, white / soft-UI.

A light "soft-UI" faceplate: near-white panels floating on a soft grey base,
with gentle top-white → light-grey gradients, white bevel highlights and rounded
corners for a tactile, moulded look.  Controls read as physical objects — white
fader caps in light grooves, glossy raised buttons, an illuminated green GO, and
segmented LED meters — while staying bright and high-contrast so everything is
legible in a lit room.

Every colour/const name used elsewhere in the UI is preserved; only the values
change, plus the skeuomorphic helpers ``SCREEN_BG``, ``MONO_FAMILY``,
``metal()`` and ``inset()``.
"""

from __future__ import annotations

# --------------------------------------------------------------------------- #
# Palette — light soft-UI                                                      #
# --------------------------------------------------------------------------- #
WINDOW_BG = "#E5E9EF"        # soft grey base the panels float on
PANEL_BG = "#F7F9FC"         # near-white faceplate (QSS gradients add the mould)
BORDER = "#D3DAE3"           # soft edge
BEVEL_HI = "#FFFFFF"         # white top-bevel highlight
TEXT = "#222834"             # dark slate silkscreen text
TEXT_MUTED = "#79828F"       # cool grey secondary text
ACCENT = "#2F6FEA"           # modern blue — EQ curve / active values
SPECTRUM = "#18B587"         # analyser trace (green)
SPECTRUM_ALPHA = 0.42
PEAK_HOLD = "#E08A1E"        # amber peak-hold line
GO_GREEN = "#22B268"         # illuminated GO button
STOP_RED = "#E5484D"         # STOP button
WARNING = "#E08A1E"          # amber warning

# Recessed analyser "screen" — a soft light inset, not black, to stay bright.
SCREEN_BG = "#EEF2F8"

# The second screen is the one surface in the app that is *not* part of the light
# faceplate: the audience sees it, so it is pure black behind the picture and
# carries no chrome of any kind.
DISPLAY_BG = "#000000"

# Countdown card — recolours whole; white normal, backlit amber/red.
COUNTDOWN_NORMAL_BG = "#FBFCFE"
COUNTDOWN_NORMAL_FG = "#222834"
COUNTDOWN_WARN_BG = "#E08A1E"       # <= 10 s
COUNTDOWN_WARN_FG = "#FFFFFF"
COUNTDOWN_CRIT_BG = "#E5484D"       # <= 5 s
COUNTDOWN_CRIT_FG = "#FFFFFF"

# Selection / hover / standby.
SELECT_BG = "#E5EDFC"        # light blue tint
HOVER_BG = "#EDF1F7"
STANDBY_BORDER = "#22B268"

# Meter LED segment colours.
METER_GREEN = "#2BC46E"
METER_AMBER = "#EAB43C"
METER_RED = "#E5484D"
METER_OFF = "#CDD4DE"        # unlit LED (light grey)
METER_SLOT = "#DCE1E9"       # recessed meter backing

# --------------------------------------------------------------------------- #
# Typography                                                                   #
# --------------------------------------------------------------------------- #
FONT_FAMILY = '"Segoe UI", "Leelawadee UI", "Noto Sans Thai", sans-serif'
MONO_FAMILY = '"Consolas", "Cascadia Mono", "Segoe UI", monospace'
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


def metal(c_top: str = "#FFFFFF", c_mid: str = "#F1F4F9",
          c_bot: str = "#E6EBF2") -> str:
    """A soft top-lit gradient for raised faceplate surfaces."""
    return (f"qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 {c_top}, "
            f"stop:0.5 {c_mid}, stop:1 {c_bot})")


def inset(c_top: str = "#E7ECF3", c_bot: str = "#FAFBFD") -> str:
    """A recessed (darker-at-top) gradient for slots / inputs / screens."""
    return f"qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 {c_top}, stop:1 {c_bot})"


def qss() -> str:
    """Return the global modern-skeuomorphic stylesheet."""
    return f"""
    * {{
        font-family: {FONT_FAMILY};
        font-size: {FS_NORMAL}px;
        font-weight: {W_REGULAR};
        color: {TEXT};
    }}
    QWidget {{ background: {WINDOW_BG}; }}
    QMainWindow, QDialog {{ background: {WINDOW_BG}; }}

    /* The second screen: black, and nothing but the picture. */
    QWidget#DisplayWindow, QWidget#DisplaySurface {{ background: {DISPLAY_BG}; }}

    /* Faceplate panels / cards — moulded near-white with a white top bevel. */
    QFrame#Panel, QFrame#Card {{
        background: {metal()};
        border: 1px solid {BORDER};
        border-top-color: {BEVEL_HI};
        border-radius: 12px;
    }}

    QLabel {{ background: transparent; }}
    QLabel[muted="true"] {{ color: {TEXT_MUTED}; font-size: {FS_SECONDARY}px; }}
    QLabel[heading="true"] {{ font-size: {FS_QUEUE}px; font-weight: {W_MEDIUM};
                              color: {TEXT}; }}

    /* Header rail. */
    QFrame#Header {{
        background: {metal("#FFFFFF", "#F0F3F8", "#E7ECF3")};
        border: 1px solid {BORDER};
        border-top-color: {BEVEL_HI};
        border-radius: 12px;
    }}

    /* Raised soft push-buttons. */
    QPushButton {{
        background: {metal("#FFFFFF", "#F2F5F9", "#E7ECF2")};
        border: 1px solid {BORDER};
        border-top-color: {BEVEL_HI};
        border-radius: 9px;
        padding: 7px 13px;
        font-weight: {W_MEDIUM};
        color: {TEXT};
    }}
    QPushButton:hover {{ background: {metal("#FFFFFF", "#F6F8FB", "#ECF0F5")}; }}
    QPushButton:pressed {{
        background: {inset("#DEE4EC", "#EDF1F6")};
        border-top-color: {BORDER};
        padding-top: 8px; padding-bottom: 6px;
    }}
    QPushButton:checked {{
        background: {inset("#DCE7FB", "#EAF1FD")};
        border: 1px solid {ACCENT};
        color: {ACCENT};
    }}
    QPushButton:disabled {{ color: {TEXT_MUTED};
                            background: {metal("#F4F6F9", "#EFF2F6", "#E9ECF1")}; }}

    /* GO — illuminated green. */
    QPushButton#GoButton {{
        background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
                    stop:0 #4BD592, stop:0.5 #22B268, stop:1 #17914F);
        border: 1px solid #128A4A;
        border-top-color: #86E9B5;
        border-radius: 14px;
        color: #FFFFFF;
        font-size: {FS_GO}px;
        font-weight: 600;
    }}
    QPushButton#GoButton:hover {{
        background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
                    stop:0 #55DD9B, stop:0.5 #28BD70, stop:1 #199C56);
    }}
    QPushButton#GoButton:pressed {{
        background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
                    stop:0 #17914F, stop:1 #22B268);
        border-top-color: #128A4A;
    }}
    QPushButton#GoButton:disabled {{
        background: {metal("#EAF3EE", "#E3EEE7", "#DAE7DF")};
        color: #A6B4AB; border-top-color: {BEVEL_HI};
    }}

    /* STOP — pale until pressed, then illuminated red. */
    QPushButton#StopButton {{
        background: {metal("#FFFFFF", "#F6EEEE", "#F0E4E4")};
        color: #D0342C;
        border: 1px solid #E4CBC9;
        border-top-color: {BEVEL_HI};
        border-radius: 14px;
        font-weight: 600;
    }}
    QPushButton#StopButton:hover {{
        background: {metal("#FFFFFF", "#F8E9E9", "#F2DEDE")};
    }}
    QPushButton#StopButton:pressed {{
        background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
                    stop:0 #E5484D, stop:1 #C0201A);
        color: #FFFFFF; border-top-color: #C0201A;
    }}

    /* Recessed inputs. */
    QComboBox, QLineEdit, QSpinBox, QDoubleSpinBox {{
        background: {inset()};
        border: 1px solid {BORDER};
        border-radius: 8px;
        padding: 5px 9px;
        color: {TEXT};
        selection-background-color: {ACCENT};
        selection-color: #FFFFFF;
    }}
    QComboBox:focus, QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus {{
        border: 1px solid {ACCENT};
    }}
    QComboBox::drop-down {{ border: none; width: 18px; }}
    QComboBox::down-arrow {{ width: 0; height: 0; border-left: 4px solid transparent;
        border-right: 4px solid transparent; border-top: 5px solid {TEXT_MUTED};
        margin-right: 6px; }}
    QComboBox QAbstractItemView {{
        background: #FFFFFF;
        border: 1px solid {BORDER};
        selection-background-color: {SELECT_BG};
        selection-color: {TEXT};
        outline: none;
    }}
    QAbstractSpinBox::up-button, QAbstractSpinBox::down-button {{
        width: 14px; background: {metal()}; border-left: 1px solid {BORDER}; }}

    QCheckBox {{ spacing: 7px; color: {TEXT}; }}
    QCheckBox::indicator {{ width: 16px; height: 16px; border-radius: 5px;
        border: 1px solid {BORDER}; background: {inset("#E7ECF3", "#FFFFFF")}; }}
    QCheckBox::indicator:checked {{
        background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
                    stop:0 #4BD592, stop:1 #17914F);
        border: 1px solid #128A4A; }}

    /* Faders — white caps in light recessed slots. */
    QSlider::groove:vertical {{
        width: 6px;
        background: {inset("#C9D0DA", "#DBE0E8")};
        border: 1px solid #C4CBD6;
        border-radius: 3px;
    }}
    QSlider::handle:vertical {{
        height: 26px; margin: 0 -13px; border-radius: 5px;
        border: 1px solid #C4CBD6;
        background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
                    stop:0 #FFFFFF, stop:0.48 #EEF1F6, stop:0.5 #DCE1E9,
                    stop:0.52 #EEF1F6, stop:1 #DBE0E8);
    }}
    QSlider::handle:vertical:hover {{
        background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
                    stop:0 #FFFFFF, stop:0.48 #F4F6FA, stop:0.5 #E3E8EF,
                    stop:0.52 #F4F6FA, stop:1 #E2E7EE);
    }}
    QSlider::groove:horizontal {{
        height: 6px; background: {inset("#C9D0DA", "#DBE0E8")};
        border: 1px solid #C4CBD6; border-radius: 3px;
    }}
    QSlider::handle:horizontal {{
        width: 26px; margin: -13px 0; border-radius: 5px;
        border: 1px solid #C4CBD6;
        background: qlineargradient(x1:0, y1:0, x2:1, y2:0,
                    stop:0 #FFFFFF, stop:0.48 #EEF1F6, stop:0.5 #DCE1E9,
                    stop:0.52 #EEF1F6, stop:1 #DBE0E8);
    }}

    /* Scrollbars. */
    QScrollArea {{ border: none; background: transparent; }}
    QScrollBar:vertical {{ background: {inset("#E7ECF3", "#F2F4F8")}; width: 12px;
        margin: 0; border-radius: 6px; }}
    QScrollBar::handle:vertical {{ background: {metal("#FFFFFF", "#E9EDF3", "#DCE1E9")};
        border: 1px solid {BORDER}; border-radius: 5px; min-height: 26px; }}
    QScrollBar::handle:vertical:hover {{ background: {metal("#FFFFFF", "#EEF1F6", "#E2E7EE")}; }}
    QScrollBar::add-line, QScrollBar::sub-line {{ height: 0; }}
    QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}

    /* Tabs. */
    QTabBar::tab {{
        background: transparent; color: {TEXT_MUTED};
        padding: 8px 16px; border-bottom: 2px solid transparent;
        font-weight: {W_MEDIUM};
    }}
    QTabBar::tab:selected {{ color: {ACCENT}; border-bottom: 2px solid {ACCENT}; }}
    QTabBar::tab:hover {{ color: {TEXT}; }}
    QTabWidget::pane {{ border: none; }}

    QToolTip {{
        background: {TEXT}; color: #FFFFFF;
        border: none; padding: 4px 6px;
    }}
    """
