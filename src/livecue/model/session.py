"""Per-folder show persistence for LiveCue EQ (``.eqshow.json``).

A :class:`Session` captures everything the operator has configured for one
*show folder*: the cue order, custom display names, the two EQ layers (31-band
Room EQ and per-track 8-band parametric EQ), saved presets, and playback
settings.  It is stored **inside the show folder** as ``.eqshow.json`` so that
copying the folder to another machine carries the whole show with it.

This is a pure-Python model: **no Qt, no numpy, no audio**.  The only project
dependency is the band-layout defaults from :mod:`livecue.audio.dsp`.

Key invariants
--------------
* ``order`` holds **bare filenames**, never full paths.
* A cue may be an audio file or a video file; both are ordinary entries in
  ``order`` and both carry their own Track EQ.
* Files newly appearing on disk are appended to ``order`` (sorted); files that
  vanish are **kept** in ``order`` (rendered greyed-out later), never dropped.
* Saving is **atomic** (temp file + :func:`os.replace`) and never leaves a
  stray ``*.tmp`` behind.
* Display names are cosmetic only -- a real file on disk is **never** renamed.
* A missing or partly-corrupt JSON file falls back to defaults, never crashes.
"""

from __future__ import annotations

import copy
import json
import os
import pathlib
import tempfile

from livecue.audio.dsp import ROOM_EQ_BANDS, default_track_bands

# --------------------------------------------------------------------------- #
# Module constants                                                             #
# --------------------------------------------------------------------------- #
SCHEMA_VERSION = 1

# Audio file types LiveCue recognises (compared case-insensitively).  Other
# modules import this tuple, so keep it authoritative here.
AUDIO_EXTENSIONS = (
    ".wav", ".mp3", ".flac", ".m4a", ".aac", ".ogg", ".opus", ".aiff",
)

# Video file types.  A video cue behaves exactly like an audio cue -- its audio
# track is decoded through the same engine and the same two EQ layers -- but it
# also lights up the second screen (see ``livecue.ui.display_window``).  A video
# with no audio track plays as silence for its full length.
VIDEO_EXTENSIONS = (
    ".mp4", ".mov", ".mkv", ".webm", ".m4v", ".avi", ".wmv",
)

# Everything that may appear in the cue list.
MEDIA_EXTENSIONS = AUDIO_EXTENSIONS + VIDEO_EXTENSIONS


def is_video(filename: str) -> bool:
    """Return ``True`` if ``filename`` is one of :data:`VIDEO_EXTENSIONS`."""
    return str(filename).lower().endswith(VIDEO_EXTENSIONS)


def default_room_gains() -> list[float]:
    """Return a flat (all-zero) Room EQ gain vector of length ``ROOM_EQ_BANDS``."""
    return [0.0] * ROOM_EQ_BANDS


# --------------------------------------------------------------------------- #
# Small, defensive value coercers (robust against hand-corrupted JSON)         #
# --------------------------------------------------------------------------- #
def _coerce_float(value, default: float) -> float:
    """Best-effort ``float(value)``; fall back to ``default`` on bad input."""
    try:
        return float(value)
    except (TypeError, ValueError):
        return float(default)


def _coerce_int(value, default: int) -> int:
    """Best-effort ``int(value)``; fall back to ``default`` on bad input."""
    try:
        return int(value)
    except (TypeError, ValueError):
        return int(default)


def _as_str_list(value) -> list[str]:
    """Keep only the string items of a list; anything else yields ``[]``."""
    if isinstance(value, list):
        return [item for item in value if isinstance(item, str)]
    return []


def _as_str_dict(value) -> dict[str, str]:
    """Keep only ``str -> str`` pairs of a dict; anything else yields ``{}``."""
    if isinstance(value, dict):
        return {k: v for k, v in value.items()
                if isinstance(k, str) and isinstance(v, str)}
    return {}


def _coerce_gains(value) -> list[float]:
    """Return exactly ``ROOM_EQ_BANDS`` gains, padded/truncated/zeroed as needed."""
    gains = default_room_gains()
    if isinstance(value, list):
        for i in range(min(len(value), ROOM_EQ_BANDS)):
            gains[i] = _coerce_float(value[i], 0.0)
    return gains


def _coerce_bands(value) -> list[dict]:
    """Return a list of band dicts (deep-copied), or fresh defaults if unusable.

    Numeric types are preserved as-is so a save/load round-trip is exact; only
    non-dict junk entries are filtered out.
    """
    if isinstance(value, list):
        bands = [copy.deepcopy(b) for b in value if isinstance(b, dict)]
        if bands:
            return bands
    return default_track_bands()


def _coerce_track_eq(value) -> dict[str, dict]:
    """Normalise the ``trackEq`` mapping to ``filename -> {preset, bands}``."""
    track: dict[str, dict] = {}
    if isinstance(value, dict):
        for name, entry in value.items():
            if not isinstance(name, str) or not isinstance(entry, dict):
                continue
            preset = entry.get("preset")
            track[name] = {
                "preset": preset if isinstance(preset, str) else None,
                "bands": _coerce_bands(entry.get("bands")),
            }
    return track


def _coerce_presets(value) -> dict[str, dict]:
    """Normalise the ``presets`` mapping to ``name -> {bands}``."""
    presets: dict[str, dict] = {}
    if isinstance(value, dict):
        for name, entry in value.items():
            if not isinstance(name, str) or not isinstance(entry, dict):
                continue
            raw = entry.get("bands")
            if isinstance(raw, list):
                bands = [copy.deepcopy(b) for b in raw if isinstance(b, dict)]
            else:
                bands = []
            presets[name] = {"bands": bands}
    return presets


# --------------------------------------------------------------------------- #
# Session model                                                                #
# --------------------------------------------------------------------------- #
class Session:
    """In-memory show settings for one audio folder, persisted as JSON.

    Construct with a folder path for a defaults-only session, or use
    :meth:`load` to read an existing ``.eqshow.json`` and reconcile it against
    the files currently on disk.
    """

    FILENAME = ".eqshow.json"

    def __init__(self, folder) -> None:
        """Create a defaults-only session bound to ``folder`` (nothing read yet)."""
        self.folder: pathlib.Path = pathlib.Path(folder)
        self.order: list[str] = []
        self.display_names: dict[str, str] = {}
        self.room_eq_enabled: bool = False
        self.room_eq_gains: list[float] = default_room_gains()
        self.track_eq: dict[str, dict] = {}
        self.presets: dict[str, dict] = {}
        self.master_gain_db: float = -3.0
        self.fade_ms: int = 300
        self.output_device: str | None = None
        self.exclusive_mode: bool = False

    # -- construction / persistence ---------------------------------------- #
    @classmethod
    def load(cls, folder) -> "Session":
        """Load ``<folder>/.eqshow.json`` (or defaults), then :meth:`reconcile`.

        A missing or corrupt file is not an error -- the session simply starts
        from defaults.  After parsing, on-disk files are reconciled into
        ``order`` so the caller always sees an up-to-date cue list.
        """
        folder = pathlib.Path(folder)
        try:
            raw = (folder / cls.FILENAME).read_text(encoding="utf-8")
            data = json.loads(raw)
        except (OSError, ValueError):
            data = {}
        session = cls.from_dict(folder, data)
        session.reconcile()
        return session

    def save(self) -> None:
        """Atomically write ``.eqshow.json`` into ``self.folder`` right now.

        The document is written to a uniquely-named temp file in the *same*
        directory and then :func:`os.replace`-d onto the target, so a crash or
        power loss can never leave a half-written settings file behind.  On
        success no temp file remains; on failure the temp file is removed.
        """
        self.folder.mkdir(parents=True, exist_ok=True)
        target = self.folder / self.FILENAME
        text = json.dumps(self.to_dict(), indent=2, ensure_ascii=False)

        fd, tmp_name = tempfile.mkstemp(
            dir=str(self.folder), prefix=".eqshow-", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(text)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_name, target)  # atomic; consumes the temp file
        except BaseException:
            # Never leave a stray temp file behind on any failure path.
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise

    # -- (de)serialisation ------------------------------------------------- #
    def to_dict(self) -> dict:
        """Return a JSON-ready snapshot following schema :data:`SCHEMA_VERSION`."""
        return {
            "version": SCHEMA_VERSION,
            "order": list(self.order),
            "displayNames": dict(self.display_names),
            "roomEq": {
                "enabled": bool(self.room_eq_enabled),
                "gains": list(self.room_eq_gains),
            },
            "trackEq": copy.deepcopy(self.track_eq),
            "presets": copy.deepcopy(self.presets),
            "masterGainDb": float(self.master_gain_db),
            "fadeMs": int(self.fade_ms),
            "outputDevice": self.output_device,
            "exclusiveMode": bool(self.exclusive_mode),
        }

    @classmethod
    def from_dict(cls, folder, data: dict) -> "Session":
        """Build a session from a parsed JSON dict, defaulting any bad field."""
        self = cls(folder)
        if not isinstance(data, dict):
            return self

        self.order = _as_str_list(data.get("order"))
        self.display_names = _as_str_dict(data.get("displayNames"))

        room = data.get("roomEq")
        if isinstance(room, dict):
            self.room_eq_enabled = bool(room.get("enabled", self.room_eq_enabled))
            self.room_eq_gains = _coerce_gains(room.get("gains"))

        self.track_eq = _coerce_track_eq(data.get("trackEq"))
        self.presets = _coerce_presets(data.get("presets"))

        self.master_gain_db = _coerce_float(
            data.get("masterGainDb"), self.master_gain_db)
        self.fade_ms = _coerce_int(data.get("fadeMs"), self.fade_ms)

        device = data.get("outputDevice")
        self.output_device = device if isinstance(device, str) else None
        self.exclusive_mode = bool(
            data.get("exclusiveMode", self.exclusive_mode))
        return self

    # -- disk reconciliation ----------------------------------------------- #
    def scan_folder(self) -> list[str]:
        """Return the sorted media filenames currently present in the folder."""
        try:
            entries = os.listdir(self.folder)
        except OSError:
            return []
        names = [
            name for name in entries
            if name.lower().endswith(MEDIA_EXTENSIONS)
            and (self.folder / name).is_file()
        ]
        return sorted(names)

    def is_video(self, filename: str) -> bool:
        """Return ``True`` if the cue is a video file (lights the second screen)."""
        return is_video(filename)

    def reconcile(self) -> None:
        """Append on-disk media files not yet in ``order`` (sorted); keep the rest.

        Existing order is preserved, missing entries are retained, and any brand
        new files are added to the end in sorted order.
        """
        known = set(self.order)
        new_files = [name for name in self.scan_folder() if name not in known]
        self.order.extend(sorted(new_files))

    def missing_files(self) -> list[str]:
        """Return ``order`` entries that are not present on disk (in order)."""
        on_disk = set(self.scan_folder())
        return [name for name in self.order if name not in on_disk]

    def existing_files(self) -> list[str]:
        """Return ``order`` entries that *are* present on disk (in order)."""
        on_disk = set(self.scan_folder())
        return [name for name in self.order if name in on_disk]

    # -- display names (cosmetic only; never touch disk) ------------------- #
    def display_name(self, filename: str) -> str:
        """Return the custom display name for ``filename``, or the filename."""
        return self.display_names.get(filename, filename)

    def set_display_name(self, filename: str, name: str) -> None:
        """Set or clear a display name; empty/equal-to-filename clears it.

        This only edits the in-memory mapping -- the real file on disk is never
        renamed or otherwise modified.
        """
        filename = str(filename)
        if not name or name == filename:
            self.display_names.pop(filename, None)
        else:
            self.display_names[filename] = str(name)

    # -- per-track EQ ------------------------------------------------------- #
    def track_bands(self, filename: str) -> list[dict]:
        """Return a deep copy of the file's stored bands, or fresh defaults."""
        entry = self.track_eq.get(str(filename))
        if isinstance(entry, dict):
            bands = entry.get("bands")
            if isinstance(bands, list) and bands:
                return copy.deepcopy(bands)
        return default_track_bands()

    def set_track_bands(self, filename: str, bands: list[dict],
                        preset: str | None = None) -> None:
        """Store ``bands`` (deep-copied) for ``filename`` with an optional preset tag."""
        cleaned = ([copy.deepcopy(b) for b in bands if isinstance(b, dict)]
                   if isinstance(bands, list) else [])
        if not cleaned:
            cleaned = default_track_bands()
        self.track_eq[str(filename)] = {
            "preset": preset if isinstance(preset, str) else None,
            "bands": cleaned,
        }

    def track_preset_name(self, filename: str) -> str | None:
        """Return the preset name tagged on the file's EQ, or ``None``."""
        entry = self.track_eq.get(str(filename))
        if isinstance(entry, dict):
            preset = entry.get("preset")
            if isinstance(preset, str):
                return preset
        return None
