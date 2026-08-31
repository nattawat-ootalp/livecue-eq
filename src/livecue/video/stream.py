"""Picture decoding for the second screen.

The sound of a video cue is **not** handled here.  It goes through the ordinary
:class:`~livecue.audio.decoder.Decoder` into the engine's slots, so a video is
shaped by exactly the same Track EQ, Room EQ, master gain and limiter as a plain
audio cue and leaves through the same chosen output device.  This module only
produces the picture, and the picture follows the sound:
:meth:`VideoStream.take_frame` is handed the engine's playback position and
returns the frame that belongs at that moment, dropping any that are already
late.  There is no separate video clock to drift against.

Two rules shape the implementation, both of them about the audio callback:

* **Stay off the audio thread's back.**  The callback is real-time and holds the
  GIL for short bursts; a decoder thread that ran flat out would starve it and
  produce exactly the clicks the engine works so hard to avoid.  So the thread
  decodes at most :data:`FRAME_CAPACITY` frames ahead and then *blocks* on a
  condition variable — no polling, no spinning, nothing to schedule.
* **Scale in C, not in Python.**  Frames are resized to their final on-screen
  size by libswscale inside :meth:`av.VideoFrame.reformat`, which releases the
  GIL, so painting is a straight blit and never a per-pixel Python loop.

The file is opened a second time here, independently of the audio decoder.  That
costs one extra demux of a local file and buys complete isolation: nothing in
this module can touch the container the real-time path is reading from.
"""

from __future__ import annotations

import collections
import threading

import av
import numpy as np

FRAME_CAPACITY = 8       # frames decoded ahead of the sound (~0.25 s at 30 fps)


class VideoError(RuntimeError):
    """Raised when a file has no usable video stream."""


def _even(value: int) -> int:
    """Round down to a positive even number (kinder to libswscale)."""
    return max(2, int(value) // 2 * 2)


class VideoStream:
    """Decodes one file's picture into a small queue of ready-to-paint frames.

    Lifecycle mirrors :class:`~livecue.audio.decoder.Decoder`::

        v = VideoStream(path).open()
        v.set_target_size(1920, 1080)   # final on-screen size
        v.start()                       # spawn the decode thread
        v.wait_first_frame(0.5)         # optional: preload before GO
        ...
        frame = v.take_frame(position)  # ndarray (h, w, 3) uint8, or None
        v.stop()
    """

    def __init__(self, path: str):
        self.path = str(path)
        self.width = 0               # coded size
        self.height = 0
        self.aspect = 16 / 9         # display aspect, sample aspect applied
        self.eof = False

        self._container = None
        self._stream = None
        self._frames: collections.deque = collections.deque()
        self._cv = threading.Condition()
        self._stop = threading.Event()
        self._first_frame = threading.Event()
        self._thread: threading.Thread | None = None
        self._target = (0, 0)        # (w, h); (0, 0) = keep the coded size

    # ------------------------------------------------------------------ #
    # setup                                                              #
    # ------------------------------------------------------------------ #
    def open(self) -> "VideoStream":
        try:
            self._container = av.open(self.path)
            if not self._container.streams.video:
                raise VideoError(f"no video stream in {self.path!r}")
            self._stream = self._container.streams.video[0]
            self._stream.thread_type = "AUTO"
            ctx = self._stream.codec_context
            self.width = int(ctx.width or 0)
            self.height = int(ctx.height or 0)
            self.aspect = self._display_aspect()
        except VideoError:
            self._close()
            raise
        except Exception as exc:  # pragma: no cover - depends on file/codec
            self._close()
            raise VideoError(f"cannot open {self.path!r}: {exc}") from exc
        return self

    def _display_aspect(self) -> float:
        """Return width/height as it should be *shown* (sample aspect applied)."""
        if not self.width or not self.height:
            return 16 / 9
        ratio = self.width / self.height
        try:
            sar = self._stream.sample_aspect_ratio
            if sar is not None and sar.numerator and sar.denominator:
                ratio *= float(sar.numerator) / float(sar.denominator)
        except Exception:
            pass
        return ratio if ratio > 0 else 16 / 9

    def set_target_size(self, width: int, height: int) -> None:
        """Set the size frames are scaled to; takes effect on the next frame."""
        self._target = (_even(width), _even(height))

    # ------------------------------------------------------------------ #
    # decoding                                                           #
    # ------------------------------------------------------------------ #
    def start(self) -> "VideoStream":
        if self._thread is None:
            self._thread = threading.Thread(
                target=self._run, name=f"video:{self.path}", daemon=True)
            self._thread.start()
        return self

    def wait_first_frame(self, timeout: float = 0.5) -> bool:
        """Block until at least one frame is decoded (used to preload a cue)."""
        return self._first_frame.wait(timeout)

    @property
    def ready(self) -> bool:
        return self._first_frame.is_set()

    def _run(self) -> None:
        try:
            for i, frame in enumerate(self._container.decode(self._stream)):
                if self._stop.is_set():
                    return
                if not self._wait_for_space():
                    return
                pts = self._frame_time(frame, i)
                width, height = self._target
                try:
                    if width and height:
                        rgb = frame.reformat(
                            width=width, height=height, format="rgb24")
                    else:
                        rgb = frame.reformat(format="rgb24")
                    array = rgb.to_ndarray()
                except Exception:
                    continue          # a single bad frame must not kill the show
                with self._cv:
                    self._frames.append((pts, array))
                self._first_frame.set()
        except Exception:
            # A mid-stream decode failure simply ends the picture; the sound
            # keeps playing and the screen holds its last frame.
            pass
        finally:
            self.eof = True
            self._first_frame.set()   # never leave a preloader waiting
            with self._cv:
                self._cv.notify_all()

    def _wait_for_space(self) -> bool:
        """Block while the queue is full.  Returns ``False`` once stopped."""
        with self._cv:
            while len(self._frames) >= FRAME_CAPACITY and not self._stop.is_set():
                self._cv.wait(timeout=0.1)
            return not self._stop.is_set()

    def _frame_time(self, frame, index: int) -> float:
        """Return a frame's presentation time in seconds, guessing if need be."""
        try:
            if frame.time is not None:
                return float(frame.time)
        except Exception:
            pass
        try:
            rate = self._stream.average_rate
            if rate:
                return index / float(rate)
        except Exception:
            pass
        return 0.0

    # ------------------------------------------------------------------ #
    # presentation                                                       #
    # ------------------------------------------------------------------ #
    def take_frame(self, position: float) -> np.ndarray | None:
        """Return the newest frame due at ``position`` seconds, or ``None``.

        Frames that came due earlier are discarded rather than shown, so a
        moment of slow decoding costs a frame or two instead of putting the
        picture permanently behind the sound.  ``None`` means "nothing new" —
        the caller keeps painting whatever it already has.
        """
        newest = None
        with self._cv:
            while self._frames and self._frames[0][0] <= position:
                newest = self._frames.popleft()[1]
            if newest is not None:
                self._cv.notify()
        return newest

    def pending(self) -> int:
        with self._cv:
            return len(self._frames)

    # ------------------------------------------------------------------ #
    # teardown                                                           #
    # ------------------------------------------------------------------ #
    def stop(self) -> None:
        self._stop.set()
        with self._cv:
            self._cv.notify_all()
        thread = self._thread
        if (thread is not None and thread.is_alive()
                and thread is not threading.current_thread()):
            thread.join(timeout=1.0)
        self._thread = None
        with self._cv:
            self._frames.clear()
        self._close()

    def _close(self) -> None:
        if self._container is not None:
            try:
                self._container.close()
            except Exception:
                pass
            self._container = None


def has_video_stream(path: str) -> bool:
    """Return ``True`` if ``path`` contains a decodable video stream."""
    try:
        with av.open(str(path)) as container:
            return bool(container.streams.video)
    except Exception:
        return False
