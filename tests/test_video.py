"""Video cue tests: picture decoding, A/V sync selection, silent clips.

Short clips are synthesised with PyAV (the same trick ``test_engine.py`` uses for
audio) so the suite needs no fixture media.  Nothing here opens an audio device
or a Qt window -- the second screen's *policy* lives in the UI, but everything it
relies on is exercised below.
"""

from __future__ import annotations

from fractions import Fraction

import av
import numpy as np
import pytest

from livecue.audio.decoder import DecodeError, Decoder, probe_duration
from livecue.audio.dsp import BLOCK_SIZE, SAMPLE_RATE, default_track_bands
from livecue.audio.engine import AudioEngine
from livecue.model.session import MEDIA_EXTENSIONS, Session, is_video
from livecue.video.stream import VideoStream, has_video_stream

FPS = 25
WIDTH, HEIGHT = 320, 240


def write_clip(path, seconds=0.8, with_audio=True, freq=220.0,
               width=WIDTH, height=HEIGHT):
    """Encode a short clip: a colour ramp, optionally with a sine tone."""
    container = av.open(str(path), mode="w")
    video = container.add_stream("mpeg4", rate=FPS)
    video.width, video.height = width, height
    video.pix_fmt = "yuv420p"
    video.codec_context.time_base = Fraction(1, FPS)

    audio = None
    if with_audio:
        audio = container.add_stream("aac", rate=48000)
        audio.layout = "stereo"

    n_frames = int(seconds * FPS)
    for i in range(n_frames):
        # A flat frame whose brightness rises with time, so a test can tell
        # frames apart without decoding semantics.
        value = int(255 * (i + 1) / max(1, n_frames))
        picture = np.full((height, width, 3), value, dtype=np.uint8)
        frame = av.VideoFrame.from_ndarray(picture, format="rgb24")
        frame.pts = i
        frame.time_base = Fraction(1, FPS)
        for packet in video.encode(frame):
            container.mux(packet)
    for packet in video.encode(None):
        container.mux(packet)

    if audio is not None:
        rate = 48000
        n = int(seconds * rate)
        t = np.arange(n) / rate
        tone = (0.2 * np.sin(2 * np.pi * freq * t)).astype(np.float32)
        aframe = av.AudioFrame.from_ndarray(
            np.ascontiguousarray(np.vstack([tone, tone])),
            format="fltp", layout="stereo")
        aframe.rate = rate
        aframe.pts = 0
        for packet in audio.encode(aframe):
            container.mux(packet)
        for packet in audio.encode(None):
            container.mux(packet)

    container.close()


# --------------------------------------------------------------------------- #
# the cue list accepts video                                                   #
# --------------------------------------------------------------------------- #
def test_video_files_join_the_cue_list(tmp_path):
    write_clip(tmp_path / "02_clip.mp4")
    (tmp_path / "01_tone.wav").write_bytes(b"")     # extension is what counts
    (tmp_path / "notes.txt").write_text("ignored")

    session = Session.load(tmp_path)
    assert session.order == ["01_tone.wav", "02_clip.mp4"]
    assert "notes.txt" not in session.order


def test_is_video_recognises_extensions():
    assert is_video("clip.mp4") and is_video("CLIP.MOV") and is_video("a.mkv")
    assert not is_video("song.wav") and not is_video("song.mp3")
    assert ".mp4" in MEDIA_EXTENSIONS and ".wav" in MEDIA_EXTENSIONS


def test_video_cue_keeps_its_own_track_eq(tmp_path):
    """A video cue is an ordinary cue: EQ, display name and preset all apply."""
    write_clip(tmp_path / "clip.mp4")
    session = Session.load(tmp_path)
    bands = session.track_bands("clip.mp4")
    bands[0]["gain"] = 4.5
    session.set_track_bands("clip.mp4", bands, preset="speech")
    session.set_display_name("clip.mp4", "วิดีโอเปิดงาน")
    session.save()

    reloaded = Session.load(tmp_path)
    assert reloaded.track_bands("clip.mp4")[0]["gain"] == 4.5
    assert reloaded.track_preset_name("clip.mp4") == "speech"
    assert reloaded.display_name("clip.mp4") == "วิดีโอเปิดงาน"


# --------------------------------------------------------------------------- #
# audio side of a video file                                                   #
# --------------------------------------------------------------------------- #
def test_video_audio_decodes_through_the_normal_decoder(tmp_path):
    path = tmp_path / "clip.mp4"
    write_clip(path, seconds=0.8)
    decoder = Decoder(str(path)).open()
    assert decoder.silent is False
    data, valid = decoder.render_all()
    assert data.shape[1] == 2
    assert valid > 0
    assert np.abs(data).max() > 0.05          # the tone really is in there


def test_silent_video_plays_as_silence_for_its_full_length(tmp_path):
    path = tmp_path / "silent.mp4"
    write_clip(path, seconds=0.8, with_audio=False)

    decoder = Decoder(str(path)).open()
    assert decoder.silent is True
    assert decoder.duration == pytest.approx(0.8, abs=0.1)

    data, valid = decoder.render_all()
    assert valid == pytest.approx(0.8 * SAMPLE_RATE, rel=0.15)
    assert np.abs(data).max() == 0.0          # silence, not noise

    # The queue still needs a length for the countdown.
    assert probe_duration(str(path)) == pytest.approx(0.8, abs=0.1)


def test_file_with_neither_audio_nor_video_still_raises(tmp_path):
    path = tmp_path / "broken.mp4"
    path.write_bytes(b"not a media file at all")
    with pytest.raises(DecodeError):
        Decoder(str(path)).open()


# --------------------------------------------------------------------------- #
# picture decoding                                                             #
# --------------------------------------------------------------------------- #
def test_frames_are_scaled_to_the_target_size(tmp_path):
    path = tmp_path / "clip.mp4"
    write_clip(path, seconds=0.6)

    stream = VideoStream(str(path)).open()
    assert stream.aspect == pytest.approx(WIDTH / HEIGHT, rel=0.01)
    stream.set_target_size(160, 120)
    stream.start()
    assert stream.wait_first_frame(5.0)

    frame = stream.take_frame(10.0)           # everything decoded so far is due
    assert frame is not None
    assert frame.shape == (120, 160, 3)
    assert frame.dtype == np.uint8
    stream.stop()


def test_take_frame_follows_the_audio_position(tmp_path):
    path = tmp_path / "clip.mp4"
    write_clip(path, seconds=1.0)

    stream = VideoStream(str(path)).open()
    stream.set_target_size(64, 48)
    stream.start()
    assert stream.wait_first_frame(5.0)

    # Nothing is due before the first frame's presentation time.
    assert stream.take_frame(-1.0) is None

    first = stream.take_frame(0.0)
    assert first is not None

    # Jumping ahead skips the frames in between rather than showing them: the
    # brightness ramp means a later frame is strictly brighter than an earlier.
    later = stream.take_frame(0.5)
    if later is not None:
        assert later.mean() > first.mean()
    stream.stop()


def test_stop_is_idempotent_and_releases_the_thread(tmp_path):
    path = tmp_path / "clip.mp4"
    write_clip(path, seconds=0.4)
    stream = VideoStream(str(path)).open()
    stream.set_target_size(64, 48)
    stream.start()
    stream.wait_first_frame(5.0)
    stream.stop()
    stream.stop()                              # must not raise
    assert stream.pending() == 0


def test_has_video_stream_distinguishes_audio_only(tmp_path):
    clip = tmp_path / "clip.mp4"
    write_clip(clip, seconds=0.3)
    assert has_video_stream(str(clip))
    assert not has_video_stream(str(tmp_path / "missing.mp4"))


def test_audio_only_file_has_no_video_stream(tmp_path):
    from tests.test_engine import write_tone
    path = tmp_path / "tone.wav"
    write_tone(path)
    assert not has_video_stream(str(path))
    with pytest.raises(Exception):
        VideoStream(str(path)).open()


# --------------------------------------------------------------------------- #
# the clock the picture follows                                                #
# --------------------------------------------------------------------------- #
def test_playback_position_is_none_when_nothing_is_playing(tmp_path):
    engine = AudioEngine()
    assert engine.playback_position() is None


def test_playback_position_compensates_for_output_latency(tmp_path):
    """The picture must follow the *ears*, not the decoder.

    ``slot.position`` counts samples already handed to the device, so it leads
    the sound by the output latency.  Showing frames on that raw figure puts the
    picture about a tenth of a second ahead of the audio -- clearly visible on
    anything with a face in it.
    """
    import time

    path = tmp_path / "clip.mp4"
    write_clip(path, seconds=2.0)
    engine = AudioEngine()
    engine.set_track_bands_provider(lambda name: default_track_bands())
    engine.set_playlist(str(tmp_path), ["clip.mp4"])
    assert engine.go()
    time.sleep(0.15)                       # let the decoder queue fill

    blocks = 20
    for _ in range(blocks):
        engine.render(BLOCK_SIZE)

    filename, position = engine.playback_position()
    assert filename == "clip.mp4"

    decoded = blocks * BLOCK_SIZE / SAMPLE_RATE
    assert position == pytest.approx(decoded - engine.output_latency, abs=1e-6)
    assert position < decoded            # i.e. it really is behind the decoder


def test_playback_position_never_goes_negative(tmp_path):
    """The first blocks of a cue are still inside the latency cushion."""
    path = tmp_path / "clip.mp4"
    write_clip(path, seconds=1.0)
    engine = AudioEngine()
    engine.set_track_bands_provider(lambda name: default_track_bands())
    engine.set_playlist(str(tmp_path), ["clip.mp4"])
    assert engine.go()
    engine.render(BLOCK_SIZE)

    _filename, position = engine.playback_position()
    assert position == 0.0
