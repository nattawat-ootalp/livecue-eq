"""File decoding via PyAV.

Every supported format is decoded, resampled to 48 kHz stereo ``float32`` and
handed to the audio engine as fixed :data:`~livecue.audio.dsp.BLOCK_SIZE` blocks
through a bounded queue.  The queue gives natural back-pressure so the decoder
thread never runs far ahead of playback and memory stays flat — a five-minute
WAV is never loaded whole.

The two-second *preload* lets a cue fire instantly: the first ~2 s of the
standby file are decoded into RAM while the container stays positioned to
continue, so pressing GO starts sound immediately while the decoder thread races
on behind it.

Video files are handled here too, but only their **audio** track: the picture is
decoded separately by :mod:`livecue.video.stream` for the second screen.  A video
with no audio track at all is not an error -- it decodes as silence for its full
length, so the countdown, the cue length and the second screen all still work.
"""

from __future__ import annotations

import math
import queue
import threading

import av
import numpy as np

from .dsp import BLOCK_SIZE, CHANNELS, SAMPLE_RATE

PRELOAD_SECONDS = 2.0
DECODER_QUEUE_MAX = 48        # ~0.5 s of audio buffered ahead of the callback
EOF = None                    # sentinel pushed onto the queue at end of stream


class DecodeError(RuntimeError):
    """Raised when a file cannot be opened or decoded."""


class Decoder:
    """Streams one audio file as 48 kHz stereo float32 blocks.

    Lifecycle::

        d = Decoder(path); d.open()
        d.prime(2.0)                 # decode first 2 s into RAM (optional)
        q = d.start_streaming()      # spawn decoder thread -> queue of blocks
        ...
        block = q.get()              # (BLOCK_SIZE, 2) float32, or EOF (None)
        d.stop()                     # stop early and release the container
    """

    def __init__(self, path: str):
        self.path = str(path)
        self.duration = 0.0          # seconds; 0 if unknown
        self.silent = False          # video with no audio track -> emit silence
        self._container = None
        self._stream = None
        self._resampler = None
        self._gen = None             # lazy block generator (post-preload)
        self._valid = 0              # exact resampled samples yielded (excl. pad)
        self._primed: list[np.ndarray] = []
        self._queue: queue.Queue | None = None
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()

    # ------------------------------------------------------------------ #
    # setup                                                              #
    # ------------------------------------------------------------------ #
    def open(self) -> "Decoder":
        try:
            self._container = av.open(self.path)
            if not self._container.streams.audio:
                # A silent video clip is legitimate cue material: play it as
                # silence so the cue still has a length and a countdown.  Only a
                # file with neither audio nor video is an error.
                if not self._container.streams.video:
                    raise DecodeError(f"no audio stream in {self.path!r}")
                self.silent = True
                self._stream = self._container.streams.video[0]
                self.duration = self._probe_duration()
                self._valid = 0
                self._gen = self._iter_silence()
                return self
            self._stream = self._container.streams.audio[0]
            self._stream.thread_type = "AUTO"
            # Force 48 kHz stereo planar float; mono is duplicated and any
            # multi-channel source is downmixed to stereo by the resampler.
            self._resampler = av.AudioResampler(
                format="fltp", layout="stereo", rate=SAMPLE_RATE)
            self.duration = self._probe_duration()
            self._valid = 0
            self._gen = self._iter_blocks()
        except DecodeError:
            raise
        except Exception as exc:  # pragma: no cover - depends on file/codec
            raise DecodeError(f"cannot open {self.path!r}: {exc}") from exc
        return self

    def _probe_duration(self) -> float:
        s = self._stream
        try:
            if s.duration is not None and s.time_base is not None:
                return float(s.duration * s.time_base)
        except Exception:
            pass
        try:
            if self._container.duration is not None:
                return float(self._container.duration) / 1_000_000.0
        except Exception:
            pass
        return 0.0

    # ------------------------------------------------------------------ #
    # decoding                                                           #
    # ------------------------------------------------------------------ #
    def _to_stereo(self, frame) -> np.ndarray:
        arr = frame.to_ndarray()          # planar fltp -> (2, n) float32
        if arr.ndim == 1:                 # defensive: mono packed
            arr = np.stack([arr, arr])
        if arr.shape[0] == 1:
            arr = np.repeat(arr, CHANNELS, axis=0)
        return np.ascontiguousarray(arr[:CHANNELS].T, dtype=np.float32)

    def _iter_resampled(self):
        for frame in self._container.decode(self._stream):
            if self._stop.is_set():
                return
            for rf in self._resampler.resample(frame):
                yield self._to_stereo(rf)
        # Flush any samples the resampler is still holding.
        for rf in self._resampler.resample(None):
            yield self._to_stereo(rf)

    def _iter_silence(self):
        """Yield ``BLOCK_SIZE`` blocks of silence covering a video's length.

        Used for video clips that carry no audio track.  Nothing is demuxed --
        the picture is decoded independently for the second screen.
        """
        total = int(round(self.duration * SAMPLE_RATE))
        block = np.zeros((BLOCK_SIZE, CHANNELS), dtype=np.float32)
        while self._valid < total:
            if self._stop.is_set():
                return
            self._valid += min(BLOCK_SIZE, total - self._valid)
            yield block.copy()

    def _iter_blocks(self):
        """Yield exactly ``BLOCK_SIZE`` blocks; the last one is zero-padded."""
        leftover = None
        for arr in self._iter_resampled():
            if arr.shape[0] == 0:
                continue
            leftover = arr if leftover is None else np.concatenate(
                [leftover, arr], axis=0)
            while leftover.shape[0] >= BLOCK_SIZE:
                self._valid += BLOCK_SIZE
                yield np.ascontiguousarray(leftover[:BLOCK_SIZE])
                leftover = leftover[BLOCK_SIZE:]
        if leftover is not None and leftover.shape[0] > 0:
            n = leftover.shape[0]
            self._valid += n
            pad = np.zeros((BLOCK_SIZE, CHANNELS), dtype=np.float32)
            pad[:n] = leftover
            yield pad

    @property
    def valid_samples(self) -> int:
        """Exact number of resampled samples yielded so far (excludes padding)."""
        return self._valid

    def render_all(self) -> tuple[np.ndarray, int]:
        """Decode the whole file synchronously (offline/testing helper).

        Returns ``(blocks, valid_samples)`` where ``blocks`` is the padded
        ``(N, 2)`` stream and ``valid_samples`` is the exact unpadded length.
        """
        if self._gen is None:
            raise DecodeError("render_all() called before open()")
        collected = [*self._primed]
        self._primed = []
        collected.extend(self._gen)
        data = (np.concatenate(collected, axis=0) if collected
                else np.zeros((0, CHANNELS), dtype=np.float32))
        return data, self._valid

    # ------------------------------------------------------------------ #
    # preload                                                            #
    # ------------------------------------------------------------------ #
    def prime(self, seconds: float = PRELOAD_SECONDS) -> None:
        """Decode the first ``seconds`` of audio into RAM, ready for instant GO."""
        if self._gen is None:
            raise DecodeError("prime() called before open()")
        n_blocks = max(1, math.ceil(seconds * SAMPLE_RATE / BLOCK_SIZE))
        self._primed = []
        for _ in range(n_blocks):
            try:
                self._primed.append(next(self._gen))
            except StopIteration:
                break

    # ------------------------------------------------------------------ #
    # streaming                                                          #
    # ------------------------------------------------------------------ #
    def start_streaming(self) -> queue.Queue:
        """Spawn the decoder thread and return the block queue."""
        if self._thread is not None:
            return self._queue
        self._queue = queue.Queue(maxsize=DECODER_QUEUE_MAX)
        self._thread = threading.Thread(
            target=self._run, name=f"decoder:{self.path}", daemon=True)
        self._thread.start()
        return self._queue

    def _safe_put(self, item) -> bool:
        """Put with back-pressure while staying responsive to stop()."""
        while not self._stop.is_set():
            try:
                self._queue.put(item, timeout=0.1)
                return True
            except queue.Full:
                continue
        return False

    def _run(self) -> None:
        try:
            for block in self._primed:
                if not self._safe_put(block):
                    return
            self._primed = []
            for block in self._gen:
                if self._stop.is_set():
                    return
                if not self._safe_put(block):
                    return
        except Exception:
            # A mid-stream decode failure ends the stream gracefully (silence).
            pass
        finally:
            try:
                self._queue.put(EOF, timeout=0.5)
            except queue.Full:
                pass

    # ------------------------------------------------------------------ #
    # teardown                                                           #
    # ------------------------------------------------------------------ #
    def stop(self) -> None:
        self._stop.set()
        t = self._thread
        if t is not None and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=1.0)
        self._close()

    def _close(self) -> None:
        if self._container is not None:
            try:
                self._container.close()
            except Exception:
                pass
            self._container = None


def probe_duration(path: str) -> float:
    """Return a file's duration in seconds without starting playback.

    Falls back to the video stream for silent video clips, so a cue with no
    audio track still shows its real length in the queue.
    """
    try:
        with av.open(str(path)) as container:
            streams = container.streams.audio or container.streams.video
            if not streams:
                return 0.0
            s = streams[0]
            if s.duration is not None and s.time_base is not None:
                return float(s.duration * s.time_base)
            if container.duration is not None:
                return float(container.duration) / 1_000_000.0
    except Exception:
        return 0.0
    return 0.0
