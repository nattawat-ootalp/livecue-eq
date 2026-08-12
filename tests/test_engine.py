"""Engine + decoder integration tests.

Short sample files are synthesised with PyAV for every supported extension, then
decoded back to verify format coverage, mono->stereo, and resample accuracy.
The engine's fade timing and GO debounce are exercised by driving
:meth:`AudioEngine.render` directly — no real audio device is opened.
"""

from __future__ import annotations

import time

import av
import numpy as np
import pytest

from livecue.audio.decoder import Decoder
from livecue.audio.dsp import SAMPLE_RATE, default_track_bands
from livecue.audio.engine import AudioEngine

# ext -> (codec, layout, channels)
FORMATS = {
    ".wav": ("pcm_s16le", "stereo", 2),
    ".flac": ("flac", "stereo", 2),
    ".mp3": ("libmp3lame", "stereo", 2),
    ".m4a": ("aac", "stereo", 2),
    ".aac": ("aac", "stereo", 2),
    ".ogg": ("libvorbis", "stereo", 2),
    ".opus": ("libopus", "stereo", 2),
    ".aiff": ("pcm_s16be", "stereo", 2),
}


def write_tone(path, seconds=0.4, rate=48000, layout="stereo", channels=2,
               codec="pcm_s16le", freq=220.0):
    """Encode a short sine tone to ``path`` in the codec for its extension."""
    container = av.open(str(path), mode="w")
    stream = container.add_stream(codec, rate=rate)
    stream.layout = layout
    n = int(seconds * rate)
    t = np.arange(n) / rate
    tone = (0.2 * np.sin(2 * np.pi * freq * t)).astype(np.float32)
    data = tone[np.newaxis, :] if channels == 1 else np.vstack([tone, tone])
    frame = av.AudioFrame.from_ndarray(
        np.ascontiguousarray(data), format="fltp", layout=layout)
    frame.rate = rate
    frame.pts = 0
    for packet in stream.encode(frame):
        container.mux(packet)
    for packet in stream.encode(None):
        container.mux(packet)
    container.close()


# --------------------------------------------------------------------------- #
# decoding / resampling                                                       #
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("ext", list(FORMATS))
def test_decodes_every_supported_format(tmp_path, ext):
    codec, layout, channels = FORMATS[ext]
    path = tmp_path / f"tone{ext}"
    write_tone(path, codec=codec, layout=layout, channels=channels)
    data, valid = Decoder(str(path)).open().render_all()
    assert data.dtype == np.float32
    assert data.shape[1] == 2
    assert valid > 0
    assert np.abs(data).max() > 0.05     # actually produced sound


def test_mono_is_duplicated_to_stereo(tmp_path):
    path = tmp_path / "mono.wav"
    write_tone(path, layout="mono", channels=1)
    data, _ = Decoder(str(path)).open().render_all()
    assert data.shape[1] == 2
    np.testing.assert_allclose(data[:, 0], data[:, 1])


def test_resample_44100_to_48000_sample_count(tmp_path):
    path = tmp_path / "src.wav"
    write_tone(path, seconds=1.0, rate=44100)
    _, valid = Decoder(str(path)).open().render_all()
    assert abs(valid - SAMPLE_RATE) <= 1


# --------------------------------------------------------------------------- #
# engine transport                                                            #
# --------------------------------------------------------------------------- #
def _engine_with_two_cues(tmp_path):
    a, b = tmp_path / "a.wav", tmp_path / "b.wav"
    write_tone(a, seconds=1.0)
    write_tone(b, seconds=1.0)
    eng = AudioEngine()
    eng.set_track_bands_provider(lambda name: default_track_bands())
    eng.set_playlist(str(tmp_path), ["a.wav", "b.wav"])
    return eng


def test_fade_out_reaches_zero_at_exactly_14400_samples(tmp_path):
    eng = _engine_with_two_cues(tmp_path)
    assert eng.go()                       # a.wav -> slot 0
    time.sleep(0.15)                      # let the decoder queue fill
    eng._last_go = 0.0                    # bypass GO debounce for the test
    assert eng.go()                       # b.wav -> slot 1, slot 0 fades out
    time.sleep(0.15)

    assert eng.fade_ms == 300             # 300 ms == 14400 samples @ 48 kHz
    outgoing = eng._slots[0]
    assert outgoing.active

    eng.render(14399)                     # one sample short of the full fade
    assert outgoing.active
    assert 0.0 < outgoing.gain < 1e-3

    eng.render(1)                         # the 14400th sample
    assert not outgoing.active            # slot released exactly on completion


def test_go_debounce_collapses_rapid_presses(tmp_path):
    eng = _engine_with_two_cues(tmp_path)
    results = [eng.go() for _ in range(5)]   # 5 presses inside 400 ms
    assert results.count(True) == 1          # only one cue fired
    # Standby advanced by exactly one (0 -> 1), playing the first cue.
    assert eng.playing_filename == "a.wav"
    assert eng.standby_index == 1

    eng.shutdown()
