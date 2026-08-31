"""Real-time playback engine.

Signal flow (see the project spec)::

    Slot A: decode -> Track EQ A -> gain/fade ┐
                                              ├─ mix ─ Room EQ ─ master ─ limiter ─ out
    Slot B: decode -> Track EQ B -> gain/fade ┘
                                                    │
                                          spectrum tap (pre / post Room EQ)

Real-time rules honoured in :meth:`AudioEngine.render` (the callback body):

* no disk I/O or decoding — the decoder threads feed bounded queues;
* no blocking locks — new EQ coefficients arrive by atomic reference swap and
  are crossfaded in :class:`~livecue.audio.dsp.EQBank`;
* filter state (``zi``) is carried across blocks;
* every block is checked for NaN/Inf and replaced with silence if needed;
* buffers are pre-allocated and written in place.

The GUI never receives per-block signals from the audio thread; instead it polls
plain attributes (meters, spectrum ring buffers, remaining time, device error)
from its own 30 fps timer.  That keeps the callback lock-free and Qt-safe.
"""

from __future__ import annotations

import gc
import threading
import time

import numpy as np

from . import devices
from .decoder import EOF, Decoder, DecodeError
from .dsp import (
    BLOCK_SIZE,
    CHANNELS,
    ROOM_EQ_BANDS,
    SAMPLE_RATE,
    TRACK_EQ_BANDS,
    EQBank,
    Limiter,
    build_room_sos,
    build_track_sos,
    sanitize,
)

GO_DEBOUNCE_S = 0.4          # ignore repeat GO commands within this window
DEFAULT_FADE_MS = 300
STOP_FADE_MS = 500
SPECTRUM_RING = 8192        # mono history for the FFT display (power of two)
OUTPUT_LATENCY = 0.08       # seconds of output buffering — the cushion that
                            # absorbs Python/GIL jitter so the DAC never starves
_SLOT_LETTERS = ("A", "B")


def _db_to_lin(db: float) -> float:
    return float(10.0 ** (db / 20.0))


class _Slot:
    """One playback voice: a decoder, its 8-band Track EQ, and a fade gain."""

    def __init__(self):
        self.track_eq = EQBank(n_sections=TRACK_EQ_BANDS)
        self.decoder: Decoder | None = None
        self.queue = None
        self.filename: str | None = None
        self.duration = 0.0
        self.active = False
        self.bypass = False              # momentary A/B raw-audio compare
        self.eof = False
        self.position = 0                # valid samples consumed (for countdown)
        self._residual = None            # leftover tail of the last queue block
        # Linear gain envelope.
        self.gain = 0.0
        self.gain_step = 0.0             # per-sample delta while fading
        self.gain_target = 0.0

    # -- lifecycle --------------------------------------------------------- #
    def attach(self, decoder: Decoder, filename: str, bands, full_gain: bool):
        self.decoder = decoder
        self.queue = decoder.start_streaming()
        self.filename = filename
        self.duration = decoder.duration
        self.track_eq.set_sos(build_track_sos(bands))
        self.track_eq.reset()
        self.eof = False
        self.position = 0
        self._residual = None
        self.active = True
        self.bypass = False
        self.gain = 1.0 if full_gain else 0.0
        self.gain_step = 0.0
        self.gain_target = 1.0 if full_gain else 0.0

    def release(self):
        if self.decoder is not None:
            self.decoder.stop()
        self.decoder = None
        self.queue = None
        self.filename = None
        self.active = False
        self._residual = None
        self.gain = 0.0
        self.gain_step = 0.0

    def fade_to(self, target: float, samples: int):
        target = float(np.clip(target, 0.0, 1.0))
        self.gain_target = target
        if samples <= 0:
            self.gain = target
            self.gain_step = 0.0
        else:
            self.gain_step = (target - self.gain) / samples

    # -- pull decoded audio ------------------------------------------------ #
    def pull(self, n: int, out: np.ndarray) -> int:
        """Fill ``out[:n]`` with decoded audio; return valid frames written.

        Frames past end-of-file (or a momentary under-run) are left as zeros.
        Never blocks — uses ``get_nowait`` on the decoder queue.
        """
        out[:n] = 0.0
        filled = 0
        while filled < n:
            if self._residual is None or self._residual.shape[0] == 0:
                if self.eof or self.queue is None:
                    break
                try:
                    block = self.queue.get_nowait()
                except Exception:
                    break                       # under-run: leave the rest silent
                if block is EOF:
                    self.eof = True
                    break
                self._residual = block
            take = min(n - filled, self._residual.shape[0])
            out[filled:filled + take] = self._residual[:take]
            self._residual = self._residual[take:]
            filled += take
        self.position += filled
        return filled


class AudioEngine:
    """Owns the audio device, the two slots, and the master EQ/limiter chain."""

    def __init__(self):
        self._slots = [_Slot(), _Slot()]
        self._playing: int | None = None      # index of the primary slot
        self._room_eq = EQBank(n_sections=ROOM_EQ_BANDS)
        self._limiter = Limiter()
        self._room_gains = [0.0] * ROOM_EQ_BANDS
        self._room_enabled = True
        self._master_gain = _db_to_lin(-3.0)
        self.fade_ms = DEFAULT_FADE_MS
        self._bypass_all = False

        # Playlist / preload state.
        self._folder = None
        self._playlist: list[str] = []
        self.standby_index = 0
        self._standby_decoder: Decoder | None = None
        self._standby_for: str | None = None
        self._preload_lock = threading.Lock()
        self._track_bands_provider = None      # fn(filename) -> list[band dict]

        # Pre-allocated scratch buffers (reused every block).
        self._buf_a = np.zeros((BLOCK_SIZE, CHANNELS), dtype=np.float32)
        self._buf_b = np.zeros((BLOCK_SIZE, CHANNELS), dtype=np.float32)
        self._mix = np.zeros((BLOCK_SIZE, CHANNELS), dtype=np.float64)

        # Spectrum taps (mono ring buffers) — pre and post Room EQ.
        self._spec_pre = np.zeros(SPECTRUM_RING, dtype=np.float32)
        self._spec_post = np.zeros(SPECTRUM_RING, dtype=np.float32)
        self._spec_idx = 0
        self.spectrum_source = "post"          # "pre" or "post"

        # State published to the GUI (read-only from its polling timer).
        self.meter_l = 0.0
        self.meter_r = 0.0
        self.limiter_reduction_db = 0.0
        self.playing_filename: str | None = None
        self.fade_active = False
        self.device_error: str | None = None
        # Seconds of audio already handed to the device but not yet heard.  The
        # second screen subtracts this so the picture does not run ahead of the
        # sound; replaced with the stream's real figure once one is open.
        self.output_latency = OUTPUT_LATENCY

        self._stream = None
        self._intentional_stop = False
        self._last_go = 0.0
        self._device_index: int | None = None
        self._exclusive = False

    # ==================================================================== #
    # configuration                                                        #
    # ==================================================================== #
    def set_track_bands_provider(self, fn):
        self._track_bands_provider = fn

    def _bands_for(self, filename: str):
        if self._track_bands_provider is not None:
            try:
                return self._track_bands_provider(filename)
            except Exception:
                pass
        from .dsp import default_track_bands
        return default_track_bands()

    def set_playlist(self, folder, filenames: list[str]):
        """Point the engine at a folder and its ordered, on-disk cue list."""
        self._folder = folder
        self._playlist = list(filenames)
        if self.standby_index >= len(self._playlist):
            self.standby_index = 0
        self._trigger_preload()

    def set_room_gains(self, gains):
        self._room_gains = [float(g) for g in gains][:ROOM_EQ_BANDS]
        while len(self._room_gains) < ROOM_EQ_BANDS:
            self._room_gains.append(0.0)
        self._apply_room()

    def set_room_enabled(self, enabled: bool):
        self._room_enabled = bool(enabled)
        self._apply_room()

    def _apply_room(self):
        if self._room_enabled:
            self._room_eq.set_sos(build_room_sos(self._room_gains))
        else:
            from .dsp import identity_sos
            self._room_eq.set_sos(identity_sos(ROOM_EQ_BANDS))

    def set_master_gain_db(self, db: float):
        self._master_gain = _db_to_lin(db)

    def set_fade_ms(self, ms: int):
        self.fade_ms = int(np.clip(ms, 100, 1000))

    def set_bypass_all(self, on: bool):
        self._bypass_all = bool(on)

    def set_slot_bypass(self, letter: str, on: bool):
        for i, l in enumerate(_SLOT_LETTERS):
            if l == letter:
                self._slots[i].bypass = bool(on)

    def update_active_track_bands(self, bands):
        """Live-update the Track EQ of the currently playing slot (crossfaded)."""
        if self._playing is not None:
            self._slots[self._playing].track_eq.set_sos(build_track_sos(bands))

    def set_spectrum_source(self, source: str):
        if source in ("pre", "post"):
            self.spectrum_source = source

    # ==================================================================== #
    # preload                                                              #
    # ==================================================================== #
    def set_standby_index(self, index: int):
        if not self._playlist:
            self.standby_index = 0
            return
        self.standby_index = int(np.clip(index, 0, len(self._playlist) - 1))
        self._trigger_preload()

    def _standby_filename(self) -> str | None:
        if 0 <= self.standby_index < len(self._playlist):
            return self._playlist[self.standby_index]
        return None

    def _trigger_preload(self):
        name = self._standby_filename()
        if name is None or self._folder is None:
            return
        if self._standby_for == name and self._standby_decoder is not None:
            return
        threading.Thread(target=self._preload, args=(name,),
                          name="preload", daemon=True).start()

    def _preload(self, name: str):
        import os
        with self._preload_lock:
            if self._standby_for == name and self._standby_decoder is not None:
                return
            path = os.path.join(str(self._folder), name)
            try:
                dec = Decoder(path).open()
                dec.prime()
            except DecodeError:
                return
            # Discard a stale preload if the standby moved while we decoded.
            if self._standby_filename() != name:
                dec.stop()
                return
            old = self._standby_decoder
            self._standby_decoder = dec
            self._standby_for = name
            if old is not None:
                old.stop()

    def _take_standby_decoder(self, name: str) -> Decoder | None:
        import os
        with self._preload_lock:
            if self._standby_for == name and self._standby_decoder is not None:
                dec = self._standby_decoder
                self._standby_decoder = None
                self._standby_for = None
                return dec
        # Not preloaded (or wrong file): build it inline (a few ms).
        try:
            dec = Decoder(os.path.join(str(self._folder), name)).open()
            dec.prime()
            return dec
        except DecodeError:
            return None

    # ==================================================================== #
    # transport                                                            #
    # ==================================================================== #
    def go(self) -> bool:
        """Fire the standby cue.  Debounced: repeats within 400 ms are ignored."""
        now = time.monotonic()
        if now - self._last_go < GO_DEBOUNCE_S:
            return False
        self._last_go = now

        name = self._standby_filename()
        if name is None:
            return False
        decoder = self._take_standby_decoder(name)
        if decoder is None:
            return False

        fade_samples = int(self.fade_ms * SAMPLE_RATE / 1000)
        # Fade the current primary out; force-free a slot if both are busy.
        old = self._playing
        if old is not None and self._slots[old].active:
            self._slots[old].fade_to(0.0, fade_samples)

        slot_idx = self._acquire_slot(exclude=old)
        bands = self._bands_for(name)
        self._slots[slot_idx].attach(decoder, name, bands, full_gain=True)
        self._playing = slot_idx
        self.playing_filename = name
        self.fade_active = old is not None and self._slots[old].active

        # Advance the standby pointer and preload the next cue.
        if self.standby_index < len(self._playlist) - 1:
            self.standby_index += 1
        self._trigger_preload()
        return True

    def _acquire_slot(self, exclude: int | None) -> int:
        for i, slot in enumerate(self._slots):
            if not slot.active:
                return i
        # Both busy: reclaim the one that is not the outgoing primary.
        for i, slot in enumerate(self._slots):
            if i != exclude:
                slot.release()
                return i
        self._slots[0].release()
        return 0

    def stop(self):
        """Esc: fade everything out over 500 ms; the standby pointer stays put."""
        fade_samples = int(STOP_FADE_MS * SAMPLE_RATE / 1000)
        for slot in self._slots:
            if slot.active:
                slot.fade_to(0.0, fade_samples)
        self._playing = None
        self.playing_filename = None
        self.fade_active = True

    # ==================================================================== #
    # render (audio callback body)                                          #
    # ==================================================================== #
    def render(self, frames: int) -> np.ndarray:
        if frames == BLOCK_SIZE:
            buf_a, buf_b, mix = self._buf_a, self._buf_b, self._mix
        else:  # rare: device asked for a different block size
            buf_a = np.zeros((frames, CHANNELS), dtype=np.float32)
            buf_b = np.zeros((frames, CHANNELS), dtype=np.float32)
            mix = np.zeros((frames, CHANNELS), dtype=np.float64)
        mix[:] = 0.0

        any_fading = False
        for slot, buf in zip(self._slots, (buf_a, buf_b)):
            if not slot.active:
                continue
            slot.pull(frames, buf)

            # Track EQ (bypassed for the momentary A/B raw compare or global B).
            if slot.bypass or self._bypass_all:
                y = buf.astype(np.float64)
            else:
                y = slot.track_eq.process(buf)

            # Gain / fade envelope.
            if slot.gain_step != 0.0:
                idx = np.arange(1, frames + 1)
                ramp = slot.gain + slot.gain_step * idx
                np.clip(ramp, 0.0, 1.0, out=ramp)
                slot.gain = float(ramp[-1])
                y *= ramp[:, None]
                eps = 1e-6
                reached = (
                    (slot.gain_step < 0 and slot.gain <= slot.gain_target + eps)
                    or (slot.gain_step > 0 and slot.gain >= slot.gain_target - eps))
                if reached:
                    slot.gain = slot.gain_target
                    slot.gain_step = 0.0
                    if slot.gain_target <= 0.0:
                        slot.release()
                else:
                    any_fading = True
            elif slot.gain != 1.0:
                y *= slot.gain

            if slot.active:
                mix += y

            # A file that played to its end drops into silence; the standby
            # pointer does NOT advance (every cue waits for GO).
            if slot.active and slot.eof and (
                    slot._residual is None or slot._residual.shape[0] == 0):
                if slot.gain_step == 0.0:
                    slot.release()
                    if self._playing is not None and self._slots[self._playing] is slot:
                        self._playing = None
                        self.playing_filename = None

        self.fade_active = any_fading

        # Spectrum tap: pre Room EQ (mono).
        pre_mono = mix.mean(axis=1)

        # Room EQ (whole mix), then master gain and limiter.
        if self._bypass_all or not self._room_enabled:
            room = mix
        else:
            room = self._room_eq.process(mix)
        post_mono = room.mean(axis=1)

        room *= self._master_gain
        room = self._limiter.process(room)
        out = sanitize(room)

        self._write_spectrum(pre_mono, post_mono, frames)
        self.meter_l = float(np.abs(out[:, 0]).max())
        self.meter_r = float(np.abs(out[:, 1]).max())
        self.limiter_reduction_db = self._limiter.last_reduction_db

        result = out.astype(np.float32, copy=False)
        if result.shape[0] != frames:  # safety
            result = np.zeros((frames, CHANNELS), dtype=np.float32)
        return result

    def _write_spectrum(self, pre_mono, post_mono, frames):
        i = self._spec_idx
        end = i + frames
        if end <= SPECTRUM_RING:
            self._spec_pre[i:end] = pre_mono
            self._spec_post[i:end] = post_mono
        else:  # wrap
            first = SPECTRUM_RING - i
            self._spec_pre[i:] = pre_mono[:first]
            self._spec_pre[:end - SPECTRUM_RING] = pre_mono[first:]
            self._spec_post[i:] = post_mono[:first]
            self._spec_post[:end - SPECTRUM_RING] = post_mono[first:]
        self._spec_idx = end % SPECTRUM_RING

    # ==================================================================== #
    # state readers (called from the GUI polling timer)                     #
    # ==================================================================== #
    def get_spectrum(self, n: int = 2048) -> np.ndarray:
        """Return the most recent ``n`` mono samples of the selected tap."""
        ring = self._spec_pre if self.spectrum_source == "pre" else self._spec_post
        n = min(n, SPECTRUM_RING)
        i = self._spec_idx
        if i >= n:
            return ring[i - n:i].copy()
        return np.concatenate([ring[SPECTRUM_RING - (n - i):], ring[:i]])

    def playing_info(self):
        """Return ``(filename, remaining_s, duration_s, slot_letter)`` or ``None``."""
        if self._playing is None:
            return None
        slot = self._slots[self._playing]
        if not slot.active:
            return None
        remaining = max(0.0, slot.duration - slot.position / SAMPLE_RATE)
        return (slot.filename, remaining, slot.duration, _SLOT_LETTERS[self._playing])

    def playback_position(self):
        """Return ``(filename, seconds)`` of the primary slot, or ``None``.

        ``seconds`` is where the *listener* is, not where the decoder is:
        ``slot.position`` counts samples already pulled into the output buffer,
        which runs ahead of the speakers by the stream's latency, so that much is
        subtracted.  The second screen drives its frame clock off this, which is
        why the compensation matters -- without it the picture leads the sound by
        the best part of a tenth of a second.
        """
        if self._playing is None:
            return None
        slot = self._slots[self._playing]
        if not slot.active or slot.filename is None:
            return None
        seconds = slot.position / SAMPLE_RATE - self.output_latency
        return (slot.filename, max(0.0, seconds))

    def standby_info(self):
        """Return ``(filename, index, ready)`` for the standby cue."""
        name = self._standby_filename()
        ready = self._standby_for == name and self._standby_decoder is not None
        return (name, self.standby_index, ready)

    @property
    def is_playing(self) -> bool:
        return self._playing is not None and self._slots[self._playing].active

    # ==================================================================== #
    # device / stream                                                       #
    # ==================================================================== #
    def start_stream(self, device_index: int | None = None,
                     exclusive: bool = False):
        """(Re)open the output stream on the given WASAPI device."""
        import sounddevice as sd
        self.stop_stream()
        self._device_index = device_index
        self.device_error = None
        self._intentional_stop = False

        # Try the requested mode; if an exclusive lock fails (e.g. the device
        # will not do 48 kHz exclusively), fall back to shared mode, which uses
        # WASAPI auto-convert.
        attempts = [(device_index, exclusive)]
        if exclusive:
            attempts.append((device_index, False))

        last_exc = None
        for dev, excl in attempts:
            extra = devices.make_extra_settings(excl, dev)
            try:
                stream = sd.OutputStream(
                    samplerate=SAMPLE_RATE,
                    blocksize=BLOCK_SIZE,
                    device=dev,
                    channels=CHANNELS,
                    dtype="float32",
                    latency=OUTPUT_LATENCY,
                    extra_settings=extra,
                    callback=self._callback,
                    finished_callback=self._on_finished,
                )
                stream.start()
            except Exception as exc:
                last_exc = exc
                continue
            self._stream = stream
            self._exclusive = excl
            try:
                self.output_latency = float(stream.latency)
            except Exception:
                self.output_latency = OUTPUT_LATENCY
            # Keep the GC from pausing the audio thread once setup is done:
            # freeze the current objects out of collection, then stop the cyclic
            # collector entirely (refcounting still frees everything non-cyclic).
            gc.collect()
            gc.freeze()
            gc.disable()
            return True

        self._stream = None
        self.device_error = f"Could not open output device: {last_exc}"
        return False

    def _callback(self, outdata, frames, time_info, status):
        try:
            outdata[:] = self.render(frames)
        except Exception:
            outdata.fill(0.0)

    def _on_finished(self):
        # Fired when the stream stops.  If we did not ask for it, the device
        # most likely vanished (USB unplug) — surface it without crashing.
        if not self._intentional_stop and self.device_error is None:
            self.device_error = "Output device disconnected."

    def stop_stream(self):
        self._intentional_stop = True
        self.output_latency = OUTPUT_LATENCY
        if self._stream is not None:
            try:
                self._stream.stop()
                self._stream.close()
            except Exception:
                pass
            self._stream = None

    def shutdown(self):
        """Full teardown: stop the stream and release every decoder."""
        self.stop_stream()
        for slot in self._slots:
            slot.release()
        with self._preload_lock:
            if self._standby_decoder is not None:
                self._standby_decoder.stop()
                self._standby_decoder = None
