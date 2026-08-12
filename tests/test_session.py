"""Tests for :mod:`livecue.model.session` (per-folder show persistence)."""

from __future__ import annotations

import os

from livecue.audio.dsp import ROOM_EQ_BANDS, default_track_bands
from livecue.model.session import (
    AUDIO_EXTENSIONS,
    Session,
    default_room_gains,
)


# --------------------------------------------------------------------------- #
# Helpers                                                                      #
# --------------------------------------------------------------------------- #
def _write_audio(tmp_path, name: str, data: bytes = b"\x00\x01\x02\x03") -> None:
    """Create a dummy (non-audio) file that merely *looks* like a cue file."""
    (tmp_path / name).write_bytes(data)


def _list_tmp_files(folder) -> list[str]:
    """Return names of leftover ``*.tmp`` files in ``folder`` (dotfiles included)."""
    return [n for n in os.listdir(folder) if n.endswith(".tmp")]


# --------------------------------------------------------------------------- #
# Constants                                                                    #
# --------------------------------------------------------------------------- #
def test_audio_extensions_constant():
    assert AUDIO_EXTENSIONS == (
        ".wav", ".mp3", ".flac", ".m4a", ".aac", ".ogg", ".opus", ".aiff",
    )


def test_default_room_gains_length_and_flat():
    gains = default_room_gains()
    assert len(gains) == ROOM_EQ_BANDS == 31
    assert gains == [0.0] * 31
    # Fresh list each call (no shared mutable state).
    assert default_room_gains() is not gains


# --------------------------------------------------------------------------- #
# Full-field round-trip through save()/load()                                  #
# --------------------------------------------------------------------------- #
def test_round_trip_all_fields(tmp_path):
    _write_audio(tmp_path, "01_opening.wav")
    _write_audio(tmp_path, "02_mc_intro.mp3")

    s = Session(tmp_path)
    s.order = ["02_mc_intro.mp3", "01_opening.wav"]
    s.set_display_name("01_opening.wav", "Opening Theme")
    s.room_eq_enabled = True
    gains = [float(i) - 5.0 for i in range(ROOM_EQ_BANDS)]
    s.room_eq_gains = list(gains)

    bands = default_track_bands()
    bands[0]["gain"] = 3.5
    bands[2]["enabled"] = False
    s.set_track_bands("02_mc_intro.mp3", bands, preset="speech")

    s.presets = {"speech": {"bands": default_track_bands()}}
    s.master_gain_db = -6.5
    s.fade_ms = 500
    s.output_device = "Focusrite Scarlett 2i2"
    s.exclusive_mode = True
    s.save()

    s2 = Session.load(tmp_path)
    assert s2.order == ["02_mc_intro.mp3", "01_opening.wav"]
    assert s2.display_names == {"01_opening.wav": "Opening Theme"}
    assert s2.display_name("01_opening.wav") == "Opening Theme"
    assert s2.room_eq_enabled is True
    assert s2.room_eq_gains == list(gains)
    assert len(s2.room_eq_gains) == ROOM_EQ_BANDS
    assert s2.track_bands("02_mc_intro.mp3") == s.track_bands("02_mc_intro.mp3")
    assert s2.track_bands("02_mc_intro.mp3")[0]["gain"] == 3.5
    assert s2.track_bands("02_mc_intro.mp3")[2]["enabled"] is False
    assert s2.track_preset_name("02_mc_intro.mp3") == "speech"
    assert s2.presets == s.presets
    assert s2.master_gain_db == -6.5
    assert s2.fade_ms == 500
    assert s2.output_device == "Focusrite Scarlett 2i2"
    assert s2.exclusive_mode is True


def test_to_dict_from_dict_round_trip(tmp_path):
    s = Session(tmp_path)
    s.order = ["a.wav"]
    s.master_gain_db = -1.5
    s.exclusive_mode = True

    data = s.to_dict()
    assert data["version"] == 1
    assert data["order"] == ["a.wav"]

    s2 = Session.from_dict(tmp_path, data)
    assert s2.order == ["a.wav"]
    assert s2.master_gain_db == -1.5
    assert s2.exclusive_mode is True


# --------------------------------------------------------------------------- #
# Reconciliation against disk                                                  #
# --------------------------------------------------------------------------- #
def test_new_file_appended_on_load(tmp_path):
    _write_audio(tmp_path, "01_opening.wav")
    s = Session(tmp_path)
    s.order = ["01_opening.wav"]
    s.save()

    # A new cue file is dropped into the folder after the show was saved.
    _write_audio(tmp_path, "02_new.flac")
    s2 = Session.load(tmp_path)
    assert "02_new.flac" in s2.order
    assert s2.order == ["01_opening.wav", "02_new.flac"]


def test_reconcile_appends_unknown_files_sorted(tmp_path):
    _write_audio(tmp_path, "c.wav")
    _write_audio(tmp_path, "a.mp3")
    _write_audio(tmp_path, "b.flac")

    s = Session(tmp_path)
    s.order = ["c.wav"]          # already-known file keeps its position
    s.reconcile()
    assert s.order == ["c.wav", "a.mp3", "b.flac"]  # new ones appended, sorted


def test_scan_folder_case_insensitive_and_filtered(tmp_path):
    _write_audio(tmp_path, "song.WAV")
    _write_audio(tmp_path, "clip.Mp3")
    _write_audio(tmp_path, "voice.OPUS")
    _write_audio(tmp_path, "notes.txt")       # not audio
    (tmp_path / "subdir").mkdir()             # directory, ignored

    found = Session(tmp_path).scan_folder()
    assert found == sorted(["song.WAV", "clip.Mp3", "voice.OPUS"])
    assert "notes.txt" not in found
    assert "subdir" not in found


# --------------------------------------------------------------------------- #
# Missing files are kept, not dropped                                          #
# --------------------------------------------------------------------------- #
def test_missing_file_kept_in_order(tmp_path):
    _write_audio(tmp_path, "present.wav")

    s = Session(tmp_path)
    s.order = ["present.wav", "gone.wav"]     # "gone.wav" never existed on disk
    s.save()

    s2 = Session.load(tmp_path)
    assert "gone.wav" in s2.order             # kept despite being absent
    assert s2.missing_files() == ["gone.wav"]
    assert s2.existing_files() == ["present.wav"]
    assert "present.wav" not in s2.missing_files()


# --------------------------------------------------------------------------- #
# Atomic write leaves no leftover temp file                                    #
# --------------------------------------------------------------------------- #
def test_atomic_write_leaves_no_tmp(tmp_path):
    s = Session(tmp_path)
    s.order = ["x.wav"]
    s.save()

    assert (tmp_path / Session.FILENAME).is_file()
    assert _list_tmp_files(tmp_path) == []

    # Re-saving (replacing an existing file) also leaves nothing behind.
    s.master_gain_db = -9.0
    s.save()
    assert _list_tmp_files(tmp_path) == []
    assert list(tmp_path.glob("*.tmp")) == []


# --------------------------------------------------------------------------- #
# Display names never touch the real files                                     #
# --------------------------------------------------------------------------- #
def test_set_display_name_does_not_touch_disk(tmp_path):
    audio = tmp_path / "03_bgm.wav"
    payload = b"\x52\x49\x46\x46original-audio-bytes\x00\xff"
    audio.write_bytes(payload)

    s = Session(tmp_path)
    s.order = ["03_bgm.wav"]
    s.set_display_name("03_bgm.wav", "Background Music")
    s.save()

    # The real file is untouched: same name, byte-for-byte identical.
    assert audio.is_file()
    assert audio.read_bytes() == payload
    assert s.display_name("03_bgm.wav") == "Background Music"
    assert "03_bgm.wav" in s.order

    # Survives a reload, and the file is still intact.
    s2 = Session.load(tmp_path)
    assert s2.display_name("03_bgm.wav") == "Background Music"
    assert audio.is_file()
    assert audio.read_bytes() == payload

    # Clearing the display name reverts to the filename; disk still untouched.
    s2.set_display_name("03_bgm.wav", "")
    assert s2.display_name("03_bgm.wav") == "03_bgm.wav"
    assert "03_bgm.wav" not in s2.display_names
    assert audio.read_bytes() == payload


# --------------------------------------------------------------------------- #
# Robustness: missing / corrupt JSON falls back to defaults                    #
# --------------------------------------------------------------------------- #
def test_load_missing_json_uses_defaults(tmp_path):
    s = Session.load(tmp_path)
    assert s.order == []
    assert s.display_names == {}
    assert s.room_eq_enabled is False
    assert s.room_eq_gains == default_room_gains()
    assert len(s.room_eq_gains) == ROOM_EQ_BANDS
    assert s.track_eq == {}
    assert s.presets == {}
    assert s.master_gain_db == -3.0
    assert s.fade_ms == 300
    assert s.output_device is None
    assert s.exclusive_mode is False


def test_load_corrupt_json_falls_back_and_reconciles(tmp_path):
    (tmp_path / Session.FILENAME).write_text(
        "{ this is : not valid json ]", encoding="utf-8")
    _write_audio(tmp_path, "01_cue.wav")

    s = Session.load(tmp_path)          # must not raise
    assert s.master_gain_db == -3.0     # defaults applied
    assert "01_cue.wav" in s.order      # reconcile still ran against disk


def test_track_bands_returns_defaults_for_unknown_file(tmp_path):
    s = Session(tmp_path)
    bands = s.track_bands("never_configured.wav")
    assert bands == default_track_bands()
    # Deep copy: mutating the result must not affect a fresh default.
    bands[0]["gain"] = 99.0
    assert s.track_bands("never_configured.wav")[0]["gain"] != 99.0
