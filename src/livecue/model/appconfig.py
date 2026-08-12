"""Application-level configuration in ``%APPDATA%\\LiveCueEQ``.

This is distinct from the per-folder :class:`~livecue.model.session.Session`
(``.eqshow.json``).  Here we keep machine-local preferences that follow the
*install*, not the show: the recent-folders list and the last-used output
device / exclusive-mode choice.
"""

from __future__ import annotations

import json
import os
import pathlib
import tempfile

APP_NAME = "LiveCueEQ"
RECENT_MAX = 5


def config_dir() -> pathlib.Path:
    base = os.environ.get("APPDATA") or os.path.expanduser("~")
    path = pathlib.Path(base) / APP_NAME
    path.mkdir(parents=True, exist_ok=True)
    return path


def _read_json(name: str) -> dict | list | None:
    try:
        return json.loads((config_dir() / name).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _write_json(name: str, data) -> None:
    folder = config_dir()
    fd, tmp = tempfile.mkstemp(dir=str(folder), prefix="." + name, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)
        os.replace(tmp, folder / name)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


# --------------------------------------------------------------------------- #
# Recent folders                                                               #
# --------------------------------------------------------------------------- #
def load_recent() -> list[str]:
    """Return recent folder paths that still exist (most-recent first, max 5)."""
    data = _read_json("recent.json")
    items = data if isinstance(data, list) else []
    out = []
    for p in items:
        if isinstance(p, str) and os.path.isdir(p) and p not in out:
            out.append(p)
    return out[:RECENT_MAX]


def add_recent(path: str) -> list[str]:
    """Push ``path`` to the front of the recent list and persist it."""
    path = os.path.abspath(path)
    recent = [p for p in load_recent() if os.path.normcase(p) != os.path.normcase(path)]
    recent.insert(0, path)
    recent = recent[:RECENT_MAX]
    _write_json("recent.json", recent)
    return recent


# --------------------------------------------------------------------------- #
# Machine settings (output device etc.)                                        #
# --------------------------------------------------------------------------- #
def load_settings() -> dict:
    data = _read_json("settings.json")
    return data if isinstance(data, dict) else {}


def save_settings(settings: dict) -> None:
    _write_json("settings.json", dict(settings))


def update_settings(**kwargs) -> dict:
    settings = load_settings()
    settings.update(kwargs)
    save_settings(settings)
    return settings
