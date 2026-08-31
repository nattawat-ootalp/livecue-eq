"""First-run folder picker for LiveCue EQ.

This is the landing screen shown before any audio folder is open.  It offers
three ways to choose a folder -- drag-and-drop, a file dialog, or a recent
folder -- and announces the choice through the
:data:`FolderPicker.folderSelected` signal.  The host window listens for that
signal and swaps in the main show UI.

The screen is intentionally sparse: a title, a large drop target, one primary
button and a short recents list, all held in a narrow, vertically-centred
column so it reads calmly on a big monitor.  Colours, fonts and most styling
come from :mod:`livecue.ui.theme` and the global stylesheet; only the
picker-specific pieces (dashed drop border, drag-over feedback, recent rows)
are styled locally here.
"""

from __future__ import annotations

import os

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import (
    QDragEnterEvent,
    QDragLeaveEvent,
    QDragMoveEvent,
    QDropEvent,
    QFontMetrics,
    QKeyEvent,
    QMouseEvent,
    QResizeEvent,
)
from PySide6.QtWidgets import (
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from livecue.model import appconfig
from livecue.model.session import MEDIA_EXTENSIONS
from livecue.ui import theme

__all__ = ["FolderPicker"]

# --------------------------------------------------------------------------- #
# Geometry / sizing                                                            #
# --------------------------------------------------------------------------- #
MAX_CONTENT_WIDTH = 560     # the centred column never grows wider than this
TITLE_SIZE = 40             # app-title point size (FS_COUNTDOWN-ish)
DROP_MIN_HEIGHT = 160       # dashed drop target minimum height

# --------------------------------------------------------------------------- #
# Thai UI strings (grouped so they are easy to review / translate)             #
# --------------------------------------------------------------------------- #
_SUBTITLE = "เปิดโฟลเดอร์เสียง/วิดีโอเพื่อเริ่มจัดคิว"
_DROP_HINT = "ลากโฟลเดอร์หรือไฟล์เสียง/วิดีโอมาวางที่นี่"
_CHOOSE = "เลือกโฟลเดอร์"
_RECENT = "ล่าสุด"
_DIALOG_TITLE = "เลือกโฟลเดอร์เสียง/วิดีโอ"


def _folder_from_urls(urls) -> str | None:
    """Resolve a dropped URL list to a single folder path, or ``None``.

    A dropped directory is used directly; otherwise the parent directory of the
    first recognised audio or video file is used.  Non-local URLs are ignored.
    """
    paths = [p for p in (u.toLocalFile() for u in urls) if p]
    for path in paths:
        if os.path.isdir(path):
            return path
    for path in paths:
        if path.lower().endswith(MEDIA_EXTENSIONS) and os.path.isfile(path):
            return os.path.dirname(path)
    return None


# --------------------------------------------------------------------------- #
# Drop target                                                                  #
# --------------------------------------------------------------------------- #
class _DropZone(QFrame):
    """Dashed drop target that resolves folder/audio drops to a folder path.

    Emits :data:`dropped` with the resolved directory.  While a valid drag
    hovers, a ``dragActive`` dynamic property is toggled so the stylesheet can
    highlight the border; the property is re-polished on every change.
    """

    dropped = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("DropZone")
        self.setAcceptDrops(True)
        self.setMinimumHeight(DROP_MIN_HEIGHT)
        self.setProperty("dragActive", False)

        hint = QLabel(_DROP_HINT, self)
        hint.setObjectName("DropHint")
        hint.setAlignment(Qt.AlignCenter)
        hint.setWordWrap(True)
        hint.setAttribute(Qt.WA_TransparentForMouseEvents, True)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.addStretch(1)
        layout.addWidget(hint)
        layout.addStretch(1)

    # -- drag & drop ------------------------------------------------------- #
    @staticmethod
    def _accepts(event) -> bool:
        """Return ``True`` if the drag carries a droppable folder/audio file."""
        data = event.mimeData()
        return data.hasUrls() and _folder_from_urls(data.urls()) is not None

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if self._accepts(event):
            event.acceptProposedAction()
            self._set_active(True)
        else:
            event.ignore()

    def dragMoveEvent(self, event: QDragMoveEvent) -> None:
        if self._accepts(event):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragLeaveEvent(self, event: QDragLeaveEvent) -> None:
        self._set_active(False)
        super().dragLeaveEvent(event)

    def dropEvent(self, event: QDropEvent) -> None:
        self._set_active(False)
        folder = None
        if event.mimeData().hasUrls():
            folder = _folder_from_urls(event.mimeData().urls())
        if folder:
            event.acceptProposedAction()
            self.dropped.emit(folder)
        else:
            event.ignore()

    def _set_active(self, active: bool) -> None:
        """Toggle the drag-over highlight via a dynamic property + re-polish."""
        if bool(self.property("dragActive")) == active:
            return
        self.setProperty("dragActive", active)
        self.style().unpolish(self)
        self.style().polish(self)


# --------------------------------------------------------------------------- #
# Recent-folder row                                                            #
# --------------------------------------------------------------------------- #
class _RecentRow(QFrame):
    """A clickable recent-folder row: folder name over a muted, elided path.

    The whole row is the hit target (mouse or keyboard) and emits
    :data:`clicked` with the folder path.  Both text lines are elided to the
    current row width so a long path never widens the layout.
    """

    clicked = Signal(str)

    def __init__(self, path: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._path = path
        norm = os.path.normpath(path)
        self._name = os.path.basename(norm) or norm

        self.setObjectName("RecentRow")
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setToolTip(path)

        self._name_label = self._make_label("RecentName", self._name)
        self._path_label = self._make_label("RecentPath", self._path)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 10, 16, 10)
        layout.setSpacing(1)
        layout.addWidget(self._name_label)
        layout.addWidget(self._path_label)

    def _make_label(self, object_name: str, text: str) -> QLabel:
        """Build a mouse-transparent label that fills (never widens) the row."""
        label = QLabel(text, self)
        label.setObjectName(object_name)
        label.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        return label

    # -- eliding ----------------------------------------------------------- #
    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._elide()

    def _elide(self) -> None:
        """Re-elide both lines (name right, path middle) to the row width."""
        name_fm = QFontMetrics(self._name_label.font())
        self._name_label.setText(
            name_fm.elidedText(self._name, Qt.ElideRight,
                               max(0, self._name_label.width())))
        path_fm = QFontMetrics(self._path_label.font())
        self._path_label.setText(
            path_fm.elidedText(self._path, Qt.ElideMiddle,
                               max(0, self._path_label.width())))

    # -- activation -------------------------------------------------------- #
    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.LeftButton:
            self.clicked.emit(self._path)
            event.accept()
            return
        super().mousePressEvent(event)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Space):
            self.clicked.emit(self._path)
            event.accept()
            return
        super().keyPressEvent(event)


# --------------------------------------------------------------------------- #
# Folder picker                                                                #
# --------------------------------------------------------------------------- #
class FolderPicker(QWidget):
    """Landing screen: choose an audio folder by drop, dialog, or recents.

    Emits :data:`folderSelected` with an absolute directory path once the user
    makes a valid choice.  Every valid pick is also recorded in the shared
    recent-folders list (:mod:`livecue.model.appconfig`), and the recents
    display is refreshed in place.
    """

    folderSelected = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("FolderPicker")
        self._apply_styles()
        self._build_ui()
        self._refresh_recent()

    # -- construction ------------------------------------------------------ #
    def _build_ui(self) -> None:
        """Assemble the centred, width-capped content column."""
        title = QLabel("LiveCue EQ")
        title.setObjectName("AppTitle")
        title.setAlignment(Qt.AlignCenter)

        subtitle = QLabel(_SUBTITLE)
        subtitle.setObjectName("Subtitle")
        subtitle.setAlignment(Qt.AlignCenter)
        subtitle.setWordWrap(True)

        self._drop_zone = _DropZone()
        self._drop_zone.dropped.connect(self._pick)

        choose = QPushButton(_CHOOSE)
        choose.setObjectName("PrimaryButton")
        choose.setCursor(Qt.PointingHandCursor)
        choose.setMinimumWidth(220)
        choose.clicked.connect(self._open_dialog)
        button_row = QHBoxLayout()
        button_row.setContentsMargins(0, 0, 0, 0)
        button_row.addStretch(1)
        button_row.addWidget(choose)
        button_row.addStretch(1)

        self._recent_section = self._build_recent_section()

        column = QVBoxLayout()
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(16)
        column.addWidget(title)
        column.addWidget(subtitle)
        column.addSpacing(8)
        column.addWidget(self._drop_zone)
        column.addLayout(button_row)
        column.addSpacing(8)
        column.addWidget(self._recent_section)

        column_host = QWidget()
        column_host.setObjectName("PickerColumn")
        column_host.setLayout(column)
        column_host.setMaximumWidth(MAX_CONTENT_WIDTH)

        # Centre horizontally: the column grows to fill (capped at
        # MAX_CONTENT_WIDTH); the two zero-stretch spacers absorb the overflow.
        center = QHBoxLayout()
        center.setContentsMargins(0, 0, 0, 0)
        center.addStretch()
        center.addWidget(column_host, 1)
        center.addStretch()

        root = QVBoxLayout(self)
        root.setContentsMargins(48, 48, 48, 48)
        root.setSpacing(0)
        root.addStretch(1)
        root.addLayout(center)
        root.addStretch(1)

    def _build_recent_section(self) -> QWidget:
        """Build the (initially empty) 'Recent' heading + rows container."""
        section = QWidget()
        section.setObjectName("RecentSection")
        layout = QVBoxLayout(section)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)

        heading = QLabel(_RECENT)
        heading.setObjectName("RecentHeading")

        self._rows_host = QWidget()
        self._rows_layout = QVBoxLayout(self._rows_host)
        self._rows_layout.setContentsMargins(0, 0, 0, 0)
        self._rows_layout.setSpacing(8)

        layout.addWidget(heading)
        layout.addWidget(self._rows_host)
        return section

    def _apply_styles(self) -> None:
        """Local stylesheet for the picker-only pieces (colours from theme)."""
        self.setStyleSheet(f"""
            QLabel#AppTitle {{
                font-size: {TITLE_SIZE}px;
                font-weight: {theme.W_MEDIUM};
                color: {theme.TEXT};
            }}
            QLabel#Subtitle {{
                font-size: {theme.FS_NORMAL}px;
                color: {theme.TEXT_MUTED};
            }}
            QLabel#RecentHeading {{
                font-size: {theme.FS_QUEUE}px;
                font-weight: {theme.W_MEDIUM};
            }}
            QFrame#DropZone {{
                border: 2px dashed {theme.BORDER};
                border-radius: 10px;
                background: {theme.PANEL_BG};
            }}
            QFrame#DropZone[dragActive="true"] {{
                border: 2px dashed {theme.ACCENT};
                background: {theme.SELECT_BG};
            }}
            QLabel#DropHint {{
                color: {theme.TEXT_MUTED};
                font-size: {theme.FS_NORMAL}px;
                background: transparent;
            }}
            QPushButton#PrimaryButton {{
                background: {theme.ACCENT};
                color: #FFFFFF;
                border: none;
                border-radius: 6px;
                padding: 10px 22px;
                font-weight: {theme.W_MEDIUM};
                font-size: {theme.FS_NORMAL}px;
            }}
            QPushButton#PrimaryButton:hover {{ background: #17568F; }}
            QPushButton#PrimaryButton:pressed {{ background: #123F6E; }}
            QFrame#RecentRow {{
                background: {theme.PANEL_BG};
                border: 1px solid {theme.BORDER};
                border-radius: 8px;
            }}
            QFrame#RecentRow:hover, QFrame#RecentRow:focus {{
                background: {theme.HOVER_BG};
                border: 1px solid {theme.ACCENT};
            }}
            QLabel#RecentName {{
                font-weight: {theme.W_MEDIUM};
                background: transparent;
            }}
            QLabel#RecentPath {{
                color: {theme.TEXT_MUTED};
                font-size: {theme.FS_SECONDARY}px;
                background: transparent;
            }}
        """)

    # -- selection --------------------------------------------------------- #
    def _open_dialog(self) -> None:
        """Open a native directory chooser, starting at the most-recent folder."""
        recent = appconfig.load_recent()
        start = recent[0] if recent else ""
        folder = QFileDialog.getExistingDirectory(self, _DIALOG_TITLE, start)
        if folder:
            self._pick(folder)

    def _pick(self, path: str) -> None:
        """Validate ``path``, record it, refresh recents, then announce it.

        Recents are refreshed *before* the signal is emitted so we never touch
        our own widgets after the host may have torn this screen down.
        """
        if not path:
            return
        folder = os.path.abspath(path)
        if not os.path.isdir(folder):
            return
        appconfig.add_recent(folder)
        self._refresh_recent()
        self.folderSelected.emit(folder)

    def _refresh_recent(self) -> None:
        """Rebuild the recents rows in place; hide the section when empty."""
        while self._rows_layout.count():
            item = self._rows_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()

        recent = appconfig.load_recent()
        for path in recent:
            row = _RecentRow(path)
            row.clicked.connect(self._pick)
            self._rows_layout.addWidget(row)
        self._recent_section.setVisible(bool(recent))
