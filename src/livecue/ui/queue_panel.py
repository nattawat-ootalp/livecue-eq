"""The cue list (left 25%).

Rows are painted by a :class:`QStyledItemDelegate` over a plain
``QListWidget`` — that keeps internal-move drag reordering rock-solid (no fragile
item-widget bookkeeping) while still giving rich, multi-line rows with a live
progress bar for the playing cue.

Row states are derived purely from ``(playing filename, standby index, order)``:

* **played**   — before the standby pointer and not playing: dimmed to ~50%.
* **playing**  — the sounding cue: taller card, progress bar, remaining time.
* **standby**  — the next cue to fire: dashed green border + "พร้อมยิง".
* **missing**  — in the order but gone from disk: greyed with a ⚠, never dropped.

Auto-scroll keeps the playing cue centred but *surrenders* the moment the
operator scrolls by hand, offering a floating "back to current" button; the next
GO always restores auto-scroll.
"""

from __future__ import annotations

from PySide6.QtCore import QRectF, QSize, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetrics,
    QLinearGradient,
    QPainter,
    QPen,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QStyle,
    QStyledItemDelegate,
    QVBoxLayout,
    QWidget,
)

from . import theme

ROLE_FILENAME = Qt.UserRole + 1
ROLE_STATE = Qt.UserRole + 2        # "normal" | "played" | "playing" | "standby"
ROLE_REMAINING = Qt.UserRole + 3
ROLE_DURATION = Qt.UserRole + 4
ROLE_PRESET = Qt.UserRole + 5
ROLE_MISSING = Qt.UserRole + 6
ROLE_IS_VIDEO = Qt.UserRole + 7

ROW_H = 56
ROW_H_PLAYING = 76

# Latin first, then a clean Thai UI face so tone marks / vowels render crisply.
_TEXT_FAMILIES = ["Segoe UI", "Leelawadee UI", "Noto Sans Thai"]


def _font(size: int, weight) -> QFont:
    f = QFont()
    f.setFamilies(_TEXT_FAMILIES)
    f.setPointSize(size)
    f.setWeight(weight)
    return f


def _fmt_time(seconds: float) -> str:
    seconds = max(0, int(round(seconds)))
    return f"{seconds // 60}:{seconds % 60:02d}"


class CueDelegate(QStyledItemDelegate):
    """Paints one cue row according to its state roles."""

    renamed = Signal(str, str)      # (filename, new display name)

    def sizeHint(self, option, index) -> QSize:
        h = ROW_H_PLAYING if index.data(ROLE_STATE) == "playing" else ROW_H
        return QSize(option.rect.width(), h)

    # -- rich painting ----------------------------------------------------- #
    def paint(self, painter: QPainter, option, index) -> None:
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing, True)

        state = index.data(ROLE_STATE) or "normal"
        missing = bool(index.data(ROLE_MISSING))
        selected = bool(option.state & QStyle.State_Selected)

        card = QRectF(option.rect).adjusted(6, 3, -6, -3)

        top, bot = "#FFFFFF", "#EDF1F6"          # moulded near-white card
        pen = QPen(QColor(theme.BORDER), 1)
        text_color = QColor(theme.TEXT)
        muted = QColor(theme.TEXT_MUTED)
        opacity = 1.0

        if missing:
            top, bot = "#F7EEEE", "#EFE2E2"
            text_color = muted
            pen = QPen(QColor("#E3CFCF"), 1)
        elif state == "playing":
            top, bot = "#EAF2FE", "#DBE8FC"
            pen = QPen(QColor(theme.ACCENT), 2)
        elif state == "standby":
            pen = QPen(QColor(theme.STANDBY_BORDER), 2, Qt.DashLine)
        elif state == "played":
            opacity = 0.5
        if selected and state not in ("playing", "standby"):
            pen = QPen(QColor(theme.ACCENT), 1)

        grad = QLinearGradient(card.topLeft(), card.bottomLeft())
        grad.setColorAt(0.0, QColor(top))
        grad.setColorAt(1.0, QColor(bot))

        painter.setOpacity(opacity)
        painter.setPen(pen)
        painter.setBrush(grad)
        painter.drawRoundedRect(card, 8, 8)

        inner = card.adjusted(12, 6, -12, -6)

        # Leading index number.
        painter.setFont(_font(theme.FS_SECONDARY, QFont.Normal))
        painter.setPen(muted)
        num_w = 24
        painter.drawText(QRectF(inner.left(), inner.top(), num_w, inner.height()),
                         Qt.AlignLeft | Qt.AlignVCenter, f"{index.row() + 1}")

        # Trailing column (remaining / length / badge).
        if state == "playing":
            trail_w = 52
        elif state == "standby":
            trail_w = 78
        else:
            trail_w = 46 if float(index.data(ROLE_DURATION) or 0.0) > 0 else 0
        text_left = inner.left() + num_w + 6
        text_w = inner.width() - num_w - 6 - (trail_w + 10 if trail_w else 0)

        # Reserve a strip at the bottom for the progress bar on the playing cue.
        content = inner.adjusted(0, 0, 0, -9) if state == "playing" else inner

        # A second line is drawn only when it adds information: a custom display
        # name (then show the real filename), a preset, or a missing warning —
        # so an unnamed file is not printed twice.
        display = str(index.data(Qt.DisplayRole) or "")
        filename = str(index.data(ROLE_FILENAME) or "")
        preset = index.data(ROLE_PRESET)
        parts = []
        if missing:
            parts.append("⚠ ไฟล์หาย")
        if display != filename:
            parts.append(filename)
        if preset:
            parts.append(str(preset))
        sub = "  ·  ".join(parts)

        # Mark the cues that will put something on the audience screen.
        if index.data(ROLE_IS_VIDEO):
            display = f"🎬 {display}"

        name_font = _font(theme.FS_QUEUE - 1, QFont.Medium)
        name_fm = QFontMetrics(name_font)
        sub_font = _font(theme.FS_SECONDARY, QFont.Normal)

        if sub:
            sub_fm = QFontMetrics(sub_font)
            y0 = content.top() + (content.height()
                                  - name_fm.height() - sub_fm.height()) / 2.0
            painter.setFont(name_font)
            painter.setPen(text_color)
            painter.drawText(
                QRectF(text_left, y0, text_w, name_fm.height()),
                Qt.AlignLeft | Qt.AlignVCenter,
                name_fm.elidedText(display, Qt.ElideMiddle, int(text_w)))
            painter.setFont(sub_font)
            painter.setPen(muted)
            painter.drawText(
                QRectF(text_left, y0 + name_fm.height(), text_w, sub_fm.height()),
                Qt.AlignLeft | Qt.AlignVCenter,
                sub_fm.elidedText(sub, Qt.ElideMiddle, int(text_w)))
        else:
            painter.setFont(name_font)
            painter.setPen(text_color)
            painter.drawText(
                QRectF(text_left, content.top(), text_w, content.height()),
                Qt.AlignLeft | Qt.AlignVCenter,
                name_fm.elidedText(display, Qt.ElideMiddle, int(text_w)))

        # Trailing: remaining / standby badge / length.
        painter.setFont(sub_font)
        trail = QRectF(inner.right() - trail_w, content.top(),
                       trail_w, content.height())
        if state == "playing":
            painter.setPen(QColor(theme.ACCENT))
            painter.drawText(trail, Qt.AlignRight | Qt.AlignVCenter,
                             _fmt_time(float(index.data(ROLE_REMAINING) or 0.0)))
        elif state == "standby":
            painter.setPen(QColor(theme.STANDBY_BORDER))
            painter.drawText(trail, Qt.AlignRight | Qt.AlignVCenter, "พร้อมยิง")
        elif trail_w:
            painter.setPen(muted)
            painter.drawText(trail, Qt.AlignRight | Qt.AlignVCenter,
                             _fmt_time(float(index.data(ROLE_DURATION) or 0.0)))

        # Progress bar for the playing cue.
        if state == "playing":
            dur = float(index.data(ROLE_DURATION) or 0.0)
            remaining = float(index.data(ROLE_REMAINING) or 0.0)
            frac = 0.0 if dur <= 0 else max(0.0, min(1.0, 1.0 - remaining / dur))
            bar = QRectF(inner.left(), card.bottom() - 11, inner.width(), 4)
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(theme.BORDER))
            painter.drawRoundedRect(bar, 2, 2)
            fill = QRectF(bar)
            fill.setWidth(bar.width() * frac)
            painter.setBrush(QColor(theme.ACCENT))
            painter.drawRoundedRect(fill, 2, 2)

        painter.restore()

    # -- inline rename ----------------------------------------------------- #
    def setModelData(self, editor, model, index) -> None:
        new_name = editor.text().strip()
        filename = index.data(ROLE_FILENAME)
        super().setModelData(editor, model, index)
        if filename:
            self.renamed.emit(str(filename), new_name)


class QueuePanel(QWidget):
    """Scrollable cue list with drag reordering and auto-scroll surrender."""

    orderChanged = Signal(list)         # new list of filenames (rehearse only)
    standbyRequested = Signal(str)      # filename clicked -> set as standby
    displayNameEdited = Signal(str, str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._session = None
        self._rehearse = True
        self._auto_scroll = True
        self._programmatic_scroll = False
        self._last_playing = None
        self._suppress_order = False

        outer = QVBoxLayout(self)
        outer.setContentsMargins(8, 8, 8, 8)
        outer.setSpacing(6)

        title = QLabel("คิวเล่น")
        title.setProperty("heading", True)
        outer.addWidget(title)

        self.list = QListWidget()
        self.list.setObjectName("Panel")
        self.list.setFrameShape(QListWidget.NoFrame)
        self.list.setSelectionMode(QAbstractItemView.SingleSelection)
        self.list.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.list.setUniformItemSizes(False)
        self.list.setSpacing(0)
        self._delegate = CueDelegate(self.list)
        self._delegate.renamed.connect(self.displayNameEdited)
        self.list.setItemDelegate(self._delegate)
        self.list.itemClicked.connect(self._on_item_clicked)
        self.list.itemDoubleClicked.connect(self._on_item_double_clicked)
        self.list.verticalScrollBar().valueChanged.connect(self._on_scrolled)
        self.list.model().rowsMoved.connect(self._on_rows_moved)
        outer.addWidget(self.list, 1)

        # Floating "back to current" button (shown after a manual scroll).
        self._back_btn = QPushButton("↩ กลับไปคิวปัจจุบัน", self)
        self._back_btn.setCursor(Qt.PointingHandCursor)
        self._back_btn.clicked.connect(self._resume_auto)
        self._back_btn.hide()

        self.set_mode(True)

    # ------------------------------------------------------------------ #
    # data                                                               #
    # ------------------------------------------------------------------ #
    def set_session(self, session) -> None:
        self._session = session
        self.rebuild()

    def rebuild(self) -> None:
        if self._session is None:
            return
        self._suppress_order = True
        self.list.clear()
        missing = set(self._session.missing_files())
        for name in self._session.order:
            item = QListWidgetItem(self._session.display_name(name))
            item.setData(ROLE_FILENAME, name)
            item.setData(ROLE_STATE, "normal")
            item.setData(ROLE_PRESET, self._session.track_preset_name(name))
            item.setData(ROLE_MISSING, name in missing)
            item.setData(ROLE_IS_VIDEO, self._session.is_video(name))
            item.setData(ROLE_DURATION, 0.0)
            flags = Qt.ItemIsEnabled | Qt.ItemIsSelectable
            if self._rehearse and name not in missing:
                flags |= Qt.ItemIsDragEnabled | Qt.ItemIsEditable
            item.setFlags(flags)
            self.list.addItem(item)
        self._suppress_order = False

    def set_mode(self, rehearse: bool) -> None:
        self._rehearse = bool(rehearse)
        self.list.setDragDropMode(
            QAbstractItemView.InternalMove if rehearse
            else QAbstractItemView.NoDragDrop)
        self.list.setDragEnabled(rehearse)
        self.rebuild()

    def set_durations(self, durations: dict) -> None:
        """Optionally fill in known durations (filename -> seconds)."""
        for i in range(self.list.count()):
            item = self.list.item(i)
            name = item.data(ROLE_FILENAME)
            if name in durations:
                item.setData(ROLE_DURATION, float(durations[name]))
        self.list.viewport().update()

    # ------------------------------------------------------------------ #
    # live playback state (called by the main window timer)               #
    # ------------------------------------------------------------------ #
    def update_playback(self, playing_filename, remaining, duration,
                        standby_filename) -> None:
        if playing_filename != self._last_playing and playing_filename is not None:
            self._resume_auto()                     # each new cue restores follow
        self._last_playing = playing_filename

        standby_row = -1
        for i in range(self.list.count()):
            if self.list.item(i).data(ROLE_FILENAME) == standby_filename:
                standby_row = i
                break

        playing_item = None
        for i in range(self.list.count()):
            item = self.list.item(i)
            name = item.data(ROLE_FILENAME)
            if name == playing_filename:
                state = "playing"
            elif name == standby_filename:
                state = "standby"
            elif item.data(ROLE_MISSING):
                state = "normal"
            elif standby_row >= 0 and i < standby_row:
                state = "played"
            else:
                state = "normal"
            item.setData(ROLE_STATE, state)
            if state == "playing":
                item.setData(ROLE_REMAINING, float(remaining))
                item.setData(ROLE_DURATION, float(duration))
                playing_item = item
        self.list.viewport().update()

        if self._auto_scroll and playing_item is not None:
            self._programmatic_scroll = True
            self.list.scrollToItem(
                playing_item, QAbstractItemView.PositionAtCenter)
            self._programmatic_scroll = False

    # ------------------------------------------------------------------ #
    # interactions                                                        #
    # ------------------------------------------------------------------ #
    def _on_item_clicked(self, item: QListWidgetItem) -> None:
        if not item.data(ROLE_MISSING):
            self.standbyRequested.emit(item.data(ROLE_FILENAME))

    def _on_item_double_clicked(self, item: QListWidgetItem) -> None:
        if self._rehearse and not item.data(ROLE_MISSING):
            self.list.editItem(item)

    def _on_scrolled(self, _value: int) -> None:
        if self._programmatic_scroll:
            return
        if self._auto_scroll:
            self._auto_scroll = False
            self._position_back_button()
            self._back_btn.show()
            self._back_btn.raise_()

    def _resume_auto(self) -> None:
        self._auto_scroll = True
        self._back_btn.hide()

    def _on_rows_moved(self, *args) -> None:
        if self._suppress_order or self._session is None:
            return
        order = [self.list.item(i).data(ROLE_FILENAME)
                 for i in range(self.list.count())]
        self.orderChanged.emit(order)

    # ------------------------------------------------------------------ #
    # floating button placement                                           #
    # ------------------------------------------------------------------ #
    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._position_back_button()

    def _position_back_button(self) -> None:
        self._back_btn.adjustSize()
        w = self._back_btn.width()
        h = self._back_btn.height()
        self._back_btn.move((self.width() - w) // 2, self.height() - h - 16)
