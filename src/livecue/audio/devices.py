"""Output-device enumeration and selection (WASAPI-first).

Wraps :mod:`sounddevice`/PortAudio so the rest of the app deals in small
:class:`DeviceInfo` records instead of raw dictionaries.  WASAPI devices are
listed first because exclusive mode (locking the card so Windows notification
sounds cannot leak into the show) is a WASAPI feature.
"""

from __future__ import annotations

from dataclasses import dataclass

import sounddevice as sd


@dataclass(frozen=True)
class DeviceInfo:
    index: int
    name: str
    hostapi: str
    max_output_channels: int
    default_samplerate: float
    is_wasapi: bool

    @property
    def label(self) -> str:
        """Human-friendly dropdown label, e.g. ``Speakers (WASAPI)``."""
        api = "WASAPI" if self.is_wasapi else self.hostapi
        return f"{self.name}  ·  {api}"


def _hostapi_name(index: int) -> str:
    try:
        return sd.query_hostapis(index)["name"]
    except Exception:
        return "?"


def list_output_devices(wasapi_only: bool = True) -> list[DeviceInfo]:
    """Return output-capable devices, WASAPI-first.

    With ``wasapi_only`` and at least one WASAPI device present, only WASAPI
    devices are returned; otherwise every output device is listed (so the app
    still works on machines/host configs without WASAPI).
    """
    result: list[DeviceInfo] = []
    try:
        devices = sd.query_devices()
    except Exception:
        return result

    for idx, dev in enumerate(devices):
        if dev.get("max_output_channels", 0) < 1:
            continue
        api = _hostapi_name(dev.get("hostapi", -1))
        info = DeviceInfo(
            index=idx,
            name=dev.get("name", f"device {idx}"),
            hostapi=api,
            max_output_channels=int(dev.get("max_output_channels", 0)),
            default_samplerate=float(dev.get("default_samplerate", 48000.0)),
            is_wasapi="WASAPI" in api,
        )
        result.append(info)

    wasapi = [d for d in result if d.is_wasapi]
    if wasapi_only and wasapi:
        return wasapi
    # WASAPI first, then the rest, so the default pick is a WASAPI device.
    return wasapi + [d for d in result if not d.is_wasapi]


def default_output_index() -> int | None:
    """PortAudio's current default output device index, if any."""
    try:
        dev = sd.default.device
        idx = dev[1] if isinstance(dev, (list, tuple)) else dev
        return int(idx) if idx is not None and idx >= 0 else None
    except Exception:
        return None


def find_device_index(name: str | None) -> int | None:
    """Resolve a saved device *name* back to a current index (exact match first)."""
    if not name:
        return None
    devices = list_output_devices(wasapi_only=False)
    for dev in devices:
        if dev.name == name:
            return dev.index
    for dev in devices:  # tolerate driver-appended suffixes
        if dev.name.startswith(name) or name.startswith(dev.name):
            return dev.index
    return None


def device_name(index: int | None) -> str | None:
    if index is None:
        return None
    try:
        return sd.query_devices(index)["name"]
    except Exception:
        return None


def is_wasapi_device(index: int | None) -> bool:
    if index is None:
        return False
    try:
        dev = sd.query_devices(index)
        return "WASAPI" in _hostapi_name(dev.get("hostapi", -1))
    except Exception:
        return False


def make_extra_settings(exclusive: bool, index: int | None):
    """WASAPI settings: an exclusive lock, or shared-mode auto-convert.

    In shared mode we enable ``auto_convert`` so WASAPI resamples our fixed
    48 kHz output to whatever the device's mix format is.  Many devices —
    especially virtual ones like FxSound or VoiceMeeter — reject a hard 48 kHz
    stream otherwise (``PaErrorCode -9997``, invalid sample rate).
    """
    if not is_wasapi_device(index):
        return None
    try:
        if exclusive:
            return sd.WasapiSettings(exclusive=True)
        return sd.WasapiSettings(auto_convert=True)
    except TypeError:
        # Older sounddevice without auto_convert support.
        return sd.WasapiSettings(exclusive=True) if exclusive else None
    except Exception:
        return None


def refresh() -> None:
    """Force PortAudio to re-scan devices (after a hot-plug / refresh click)."""
    try:
        sd._terminate()
        sd._initialize()
    except Exception:
        pass
