<!-- markdownlint-disable MD033 MD041 -->
<h1 align="center">LiveCue EQ</h1>

<p align="center">
  <b>Live cue-based audio player with two-layer real-time EQ, for events.</b><br>
  Open a folder of audio files, order them into cues, and fire them one at a time
  with a big GO button while shaping the sound live to fit the room.
</p>

<p align="center">
  <img src="docs/screenshot-main.png" alt="LiveCue EQ main window" width="80%">
</p>

<p align="center">
  <img src="docs/screenshot-track-eq.png" alt="Track EQ and live spectrum" width="80%">
</p>

---

## What it is

LiveCue EQ is a Windows desktop app for running audio during live events — school
ceremonies, award nights, anything where an operator sits at the sound desk and
presses a cue at a time following the MC. It is built around three ideas:

- **Every cue waits for GO.** A file that finishes just goes silent; the standby
  pointer never advances on its own. There is no auto-advance, ever.
- **Two EQ layers, live.** A per-track **8-band parametric** EQ (tied to each
  file) sits before the mix; a **31-band graphic Room EQ** sits after it to fix
  the room. Both update in real time with no zipper noise (coefficient changes
  are crossfaded).
- **Nothing gets in the way.** One high-contrast light theme for bright rooms, a
  countdown that turns the whole card amber at 10 s and red at 5 s, GO and Stop
  kept far apart, and a spacebar that flashes GO the instant it's pressed and
  ignores rapid double-taps so you never skip two cues.
- **A second screen for the audience.** Video cues sit in the same list as audio
  cues and play their picture on a second monitor, in step with the sound —
  which still goes through both EQ layers on the way out.

The signal chain:

```
Slot A: decode -> Track EQ A (parametric 8) -> gain/fade ┐
                                                         ├─ mix ─ Room EQ (graphic 31) ─ master ─ limiter ─ out
Slot B: decode -> Track EQ B (parametric 8) -> gain/fade ┘
```

Two slots let a 300 ms crossfade play two files at once, each through its own
Track EQ, before they hit the shared Room EQ, master gain and a brick-wall
limiter that can't be switched off.

**Formats:** audio `.wav .mp3 .flac .m4a .aac .ogg .opus .aiff` and video
`.mp4 .mov .mkv .webm .m4v .avi .wmv` (decoded with PyAV, which bundles FFmpeg —
no separate FFmpeg install needed).

## The second screen

A video file is an ordinary cue: it sits in the same list, waits for GO like
everything else, and carries its own Track EQ. What it adds is a picture on a
second monitor.

Open the second screen with the **🖵 จอที่สอง** button in the header, and pick the
monitors with the **จอหลัก** / **จอภาพ** dropdowns beside the output device —
the control window stays put on the main screen, and the picture goes to the
other one. In fullscreen the audience screen has no title bar, no controls, no
overlay and no mouse pointer; there is only the picture, letterboxed on black.
`F11` or a double-click toggles fullscreen. `Esc` does **not** — it is the stop
key, and it works from either window.

What the audience sees:

| Playing | Second screen |
| --- | --- |
| A video cue | Its picture, in step with the sound |
| An audio cue | Black |
| Nothing / stopped / file finished | Black |

**The sound of a video is not treated as a special case.** Its audio track is
decoded into the same A/B slots as any other cue, through the same Track EQ, the
same Room EQ, the same master gain and the same limiter, and out of the same
chosen output device. Only the picture is decoded separately, and the picture
follows the audio: each frame is shown at the point the *sound* has reached, so
there is no second clock to drift against. A video with no audio track is fine
too — it plays as silence for its full length, countdown and all.

If both dropdowns point at the same monitor (or the machine only has one), the
window opens framed instead of fullscreen, so a black rectangle can never bury
the controls in the middle of a show.

## Download

Grab the latest installer from the **[Releases page](https://github.com/nattawat-ootalp/livecue-eq/releases/latest)**
— `LiveCueEQ-Setup-x.y.z.exe`. It installs per-user (no admin required), works on
Windows 10/11 x64, and uninstalls cleanly. Your per-show settings
(`.eqshow.json`, see below) live next to your audio and are never touched by an
uninstall.

## Keyboard shortcuts

| Key | Action |
| --- | --- |
| `Space` | GO — fire the standby cue |
| `Esc` (hold 1 s) | Fade everything out and stop. A quick tap does nothing (on purpose). |
| `↑` / `↓` | Move the standby pointer |
| `B` (hold) | Bypass all EQ while held (raw-sound compare) |
| `Ctrl+L` | Toggle Rehearse / Show mode |
| `Ctrl+S` | Save now |
| `F11` | Fullscreen on/off for the second screen (or double-click it) |

In **Show mode**, cue order, Room EQ, renaming and output-device/screen changes
are locked; only Track EQ, GO and Stop stay live. A yellow banner makes the mode
obvious. The second-screen button stays live even in Show mode — losing the
audience screen mid-show has to be recoverable without unlocking everything
else.

## The `.eqshow.json` file

All settings for a folder are saved **inside that folder** as `.eqshow.json`, so
copying the folder to another machine carries the whole show with it. It is
written atomically (temp file + rename) and autosaves 2 s after any change.

```jsonc
{
  "version": 1,
  "order": ["01_opening.wav", "02_mc_intro.mp3"],   // filenames only, never paths
  "displayNames": { "03_bgm.wav": "เพลงคลอตอนมอบรางวัล" },  // display only
  "roomEq": { "enabled": true, "gains": [/* 31 values, -12..+12 dB */] },
  "trackEq": {
    "02_mc_intro.mp3": {
      "preset": "speech",
      "bands": [ { "type": "hpf", "freq": 100, "gain": 0.0, "q": 0.707, "enabled": true } ]
    }
  },
  "presets": { "speech": { "bands": [ /* ... */ ] } },
  "masterGainDb": -3.0,
  "fadeMs": 300,
  "outputDevice": "Speakers (Realtek Audio)",
  "exclusiveMode": false
}
```

- New files that appear in the folder are appended to `order` automatically.
- Files listed in `order` but missing from disk stay in the list (shown greyed
  with a ⚠) and are never dropped.
- **Real files on disk are never renamed** — a custom name lives only in
  `displayNames`.
- Video cues are stored exactly like audio cues; the monitor choices are *not*
  in here, because they belong to the room's hardware rather than to the show.
  They live in `%APPDATA%\LiveCueEQ` with the output-device choice.

## This app does not suppress microphone feedback

LiveCue EQ plays **files**. Microphones do not pass through it, so it does
nothing about howling/feedback from a live mic — that is a job for your hardware
mixer (ring-out, notch filters, gain structure). The Room EQ here shapes the
program audio for the room; it is not a feedback suppressor.

## For developers

Requires **Python 3.11 or 3.12** (newer versions still lack stable wheels for
parts of the audio stack).

```bash
git clone https://github.com/nattawat-ootalp/livecue-eq.git
cd livecue-eq
py -3.12 -m venv .venv
.venv\Scripts\activate
pip install --prefer-binary -r requirements-dev.txt
python -m livecue           # run
pytest -q                   # run the test suite
```

### Build the .exe and installer

```bash
python assets/make_icon.py                              # regenerate the icon
pyinstaller build/livecue.spec --clean --noconfirm      # -> dist/LiveCueEQ/
iscc installer/livecue.iss                              # -> installer/Output/ (needs Inno Setup 6)
```

The build is deliberately **onedir** (not onefile): a Qt onefile app unpacks to a
temp folder on every launch, which is too slow to start for live use.

## Architecture

| Module | Responsibility |
| --- | --- |
| `audio/dsp.py` | RBJ biquads, stateful `EQBank` with crossfaded coefficient handover, master `Limiter`, NaN safety |
| `audio/decoder.py` | PyAV → 48 kHz stereo float32 blocks, 2 s preload, bounded queue |
| `audio/engine.py` | A/B ping-pong slots, real-time callback, fades, GO debounce, spectrum taps |
| `audio/devices.py` | WASAPI device enumeration + exclusive mode |
| `video/stream.py` | PyAV picture decoding on its own thread, frames pre-scaled to screen size |
| `model/session.py` | `.eqshow.json` load/save (atomic) |
| `model/appconfig.py` | `%APPDATA%\LiveCueEQ` recent folders + device |
| `ui/screens.py` | Monitor enumeration; screens are remembered by name, never by index |
| `ui/display_window.py` | The audience screen: black, chrome-free, frames driven off the audio position |
| `ui/*` | PySide6: folder picker, cue queue, EQ panel, spectrum graph, transport bar, main window |

## License

MIT — see [LICENSE](LICENSE).
