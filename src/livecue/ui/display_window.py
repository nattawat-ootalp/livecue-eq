"""The second screen — the one the audience sees.

It shows one thing at a time and nothing else:

* a **video cue** — its picture, letterboxed on black, in step with the sound;
* **anything else** — a plain black screen.  An audio cue, a stopped show, a
  finished file and an empty standby all look identical from the floor, which is
  exactly right: the moment the sound is not a video, the screen must not be
  showing the last one.

Fullscreen is bare by construction: no title bar, no controls, no overlay, and no
mouse pointer.  Nothing is ever painted on top of the picture -- not a filename,
not a countdown, not an error.  Problems are reported on the operator's screen.

Sound never comes from here.  A video's audio track is decoded by the engine like
any other cue, through its Track EQ, the Room EQ, the master gain and the
limiter, out of the chosen device.  This window only asks the engine *where* the
sound has got to and paints the frame that belongs there, so the picture follows
the audio rather than the two running on separate clocks.

``Esc`` deliberately does **not** leave fullscreen: it is the show's stop key
(held for a second) and is forwarded to the control window like every other
transport key, so the operator can fire cues even when this window has focus.
Use ``F11`` or a double-click to come back out.
"""

from __future__ import annotations

import os
import threading

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QImage, QPainter
from PySide6.QtWidgets import QVBoxLayout, QWidget

from ..model.session import is_video
from ..video.stream import VideoError, VideoStream

FRAME_INTERVAL_MS = 16       # ~60 fps; the picture is resampled to the audio clock


def _stop_async(stream) -> None:
    """Tear a stream down off the GUI thread.

    :meth:`VideoStream.stop` joins its decode thread, and GO is the worst
    possible moment to block the event loop -- the operator would see the
    countdown and the meters freeze for as long as the join took.
    """
    if stream is not None:
        threading.Thread(target=stream.stop, name="video-stop",
                         daemon=True).start()


class VideoSurface(QWidget):
    """A black rectangle that paints one frame, centred and aspect-correct."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("DisplaySurface")
        self.setAutoFillBackground(True)
        self.setAttribute(Qt.WA_OpaquePaintEvent, True)
        self._image: QImage | None = None
        self._array = None       # the QImage borrows this buffer; keep it alive

    def set_frame(self, array) -> None:
        """Show an ``(h, w, 3)`` uint8 RGB array (no copy is made)."""
        height, width, _ = array.shape
        self._array = array
        self._image = QImage(
            array.data, width, height, array.strides[0], QImage.Format_RGB888)
        self.update()

    def clear(self) -> None:
        if self._image is None:
            return
        self._image = None
        self._array = None
        self.update()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.fillRect(self.rect(), Qt.black)
        image = self._image
        if image is None or image.isNull():
            return
        # Frames are decoded at their final size, so this is a straight blit;
        # the offsets are the letterbox bars.
        x = (self.width() - image.width()) // 2
        y = (self.height() - image.height()) // 2
        painter.drawImage(x, y, image)


class DisplayWindow(QWidget):
    """Top-level window for the audience screen.

    The control window owns it: it decides which monitor to use and when to open
    or close it.  Everything else -- which cue is on screen, when to swap, when
    to go black -- is decided here from engine state alone, so no cue change has
    to be routed through a signal to keep the picture right.
    """

    closed = Signal()

    def __init__(self, engine, parent: QWidget | None = None) -> None:
        super().__init__(parent, Qt.Window)
        self.setObjectName("DisplayWindow")
        self.setWindowTitle("LiveCue EQ — จอภาพ")
        self.setAutoFillBackground(True)
        self.setMinimumSize(320, 180)

        self.engine = engine
        self.folder: str | None = None
        self.key_target: QWidget | None = None   # control window; gets the keys

        self.surface = VideoSurface(self)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.surface)

        self._current: VideoStream | None = None
        self._current_name: str | None = None
        self._standby: VideoStream | None = None
        self._standby_name: str | None = None

        self._timer = QTimer(self)
        self._timer.setInterval(FRAME_INTERVAL_MS)
        self._timer.timeout.connect(self._tick)

    # ==================================================================== #
    # placement                                                            #
    # ==================================================================== #
    def show_on(self, screen, fullscreen: bool = True) -> None:
        """Show the window on ``screen`` (a ``QScreen``), fullscreen or windowed.

        The order matters on Windows: the window has to be *on* the target screen
        before it goes fullscreen, otherwise it fills the monitor it happened to
        be created on -- which, on a two-monitor desk, is the operator's.
        """
        if screen is not None:
            geometry = screen.geometry()
            if fullscreen:
                self.setGeometry(geometry)
            else:
                self.resize(geometry.width() // 2, geometry.height() // 2)
                self.move(geometry.center() - self.rect().center())
        if fullscreen:
            self.showFullScreen()
        else:
            self.showNormal()
        handle = self.windowHandle()
        if handle is not None and screen is not None:
            handle.setScreen(screen)
            if fullscreen:                    # re-assert after the screen move
                self.setGeometry(screen.geometry())
        self._apply_cursor()
        self.raise_()
        self._resize_streams()
        self._timer.start()

    def toggle_fullscreen(self) -> None:
        if self.isFullScreen():
            self.showNormal()
        else:
            self.showFullScreen()
        self._apply_cursor()
        self._resize_streams()

    def _apply_cursor(self) -> None:
        # Nothing on the audience screen, pointer included.
        self.setCursor(Qt.BlankCursor if self.isFullScreen() else Qt.ArrowCursor)

    # ==================================================================== #
    # cue sources                                                          #
    # ==================================================================== #
    def set_folder(self, folder: str | None) -> None:
        """Point at the show folder and drop any picture from the previous one."""
        self.folder = folder
        self._release_current()
        self._release_standby()

    def _path_for(self, filename: str) -> str | None:
        if not self.folder or not filename:
            return None
        return os.path.join(self.folder, filename)

    def _open_stream(self, filename: str) -> VideoStream | None:
        path = self._path_for(filename)
        if path is None or not os.path.isfile(path):
            return None
        try:
            stream = VideoStream(path).open()
        except VideoError:
            return None                    # e.g. a .mp4 that holds only audio
        self._size_stream(stream)
        stream.start()
        return stream

    def _size_stream(self, stream: VideoStream) -> None:
        """Tell a stream the exact pixel size its frames should come out at."""
        width, height = self._letterbox(stream.aspect)
        stream.set_target_size(width, height)

    def _letterbox(self, aspect: float) -> tuple[int, int]:
        """Fit ``aspect`` inside the surface, in device pixels."""
        # The surface fills the window (zero margins); using the window's size
        # avoids depending on whether the layout has been applied yet.
        ratio = self.devicePixelRatioF() or 1.0
        width = max(2, int(self.width() * ratio))
        height = max(2, int(self.height() * ratio))
        if aspect <= 0:
            return width, height
        if width / height > aspect:
            width = max(2, int(round(height * aspect)))
        else:
            height = max(2, int(round(width / aspect)))
        return width, height

    def _resize_streams(self) -> None:
        for stream in (self._current, self._standby):
            if stream is not None:
                self._size_stream(stream)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._resize_streams()

    # ==================================================================== #
    # the frame clock                                                      #
    # ==================================================================== #
    def _tick(self) -> None:
        info = self.engine.playback_position()
        filename, position = info if info is not None else (None, 0.0)

        if filename is None or not is_video(filename):
            # Audio cue, stopped, or finished: black, and let go of the picture.
            self._release_current()
            self.surface.clear()
        else:
            if filename != self._current_name:
                self._activate(filename)
            if self._current is not None:
                frame = self._current.take_frame(position)
                if frame is not None:
                    self.surface.set_frame(frame)

        self._prepare_standby()

    def _activate(self, filename: str) -> None:
        """Cut to ``filename``: take the preloaded stream if it is the right one."""
        previous = self._current
        if self._standby is not None and self._standby_name == filename:
            self._current, self._standby = self._standby, None
            self._standby_name = None
            self._size_stream(self._current)
        else:
            self._current = self._open_stream(filename)
        # Remember the name even when the picture failed to open, so a clip we
        # cannot decode stays a black screen instead of being retried on every
        # frame for the length of the cue.
        self._current_name = filename
        self.surface.clear()               # never show the old cue's last frame
        _stop_async(previous)

    def _prepare_standby(self) -> None:
        """Keep the standby cue's picture decoded and waiting, so GO is instant.

        Without this the screen sits black for as long as it takes to open the
        container and decode the first frame -- small, but visible from the floor
        on every single video cue.
        """
        filename, _index, _ready = self.engine.standby_info()
        wanted = filename if (filename and is_video(filename)
                              and filename != self._current_name) else None
        if wanted == self._standby_name:
            return
        self._release_standby()
        self._standby_name = wanted
        if wanted is not None:
            self._standby = self._open_stream(wanted)

    # ==================================================================== #
    # teardown                                                             #
    # ==================================================================== #
    def _release_current(self, wait: bool = False) -> None:
        if self._current is not None:
            if wait:
                self._current.stop()
            else:
                _stop_async(self._current)
        self._current = None
        self._current_name = None

    def _release_standby(self, wait: bool = False) -> None:
        if self._standby is not None:
            if wait:
                self._standby.stop()
            else:
                _stop_async(self._standby)
        self._standby = None
        self._standby_name = None

    def shutdown(self) -> None:
        """Stop the timer and every decode thread (called on app close)."""
        self._timer.stop()
        self._release_current(wait=True)
        self._release_standby(wait=True)

    def closeEvent(self, event) -> None:
        self.shutdown()
        self.surface.clear()
        self.closed.emit()
        super().closeEvent(event)

    def hideEvent(self, event) -> None:
        self._timer.stop()
        super().hideEvent(event)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._timer.start()

    # ==================================================================== #
    # keyboard                                                             #
    # ==================================================================== #
    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key_F11:
            self.toggle_fullscreen()
            return
        # Esc is the stop key, not an exit-fullscreen key: forward it, along with
        # GO and the standby keys, so the show is still driveable from here.
        if self.key_target is not None:
            self.key_target.keyPressEvent(event)
            return
        super().keyPressEvent(event)

    def keyReleaseEvent(self, event) -> None:
        if event.key() == Qt.Key_F11:
            return
        if self.key_target is not None:
            self.key_target.keyReleaseEvent(event)
            return
        super().keyReleaseEvent(event)

    def mouseDoubleClickEvent(self, _event) -> None:
        self.toggle_fullscreen()
