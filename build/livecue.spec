# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for LiveCue EQ (Windows, onedir).

Build from the repo root:
    pyinstaller build/livecue.spec --clean --noconfirm

Produces dist/LiveCueEQ/LiveCueEQ.exe. This is deliberately a *onedir* build,
NOT onefile: a Qt onefile app unpacks itself to a temp directory on every
launch, which is too slow to start for live event use.
"""

import os

from PyInstaller.utils.hooks import collect_dynamic_libs, collect_data_files

# SPECPATH is the directory that contains this spec file (build/), so ROOT is
# the repo root. Deriving paths this way keeps the build working no matter what
# the current working directory is when pyinstaller runs.
ROOT = os.path.dirname(os.path.abspath(SPECPATH))
SRC = os.path.join(ROOT, "src")

# Bundle native libraries explicitly. This is belt-and-suspenders on top of
# PyInstaller's contributed hooks: PyAV ships the FFmpeg DLLs, and sounddevice
# ships the PortAudio DLL inside its _sounddevice_data folder.
binaries = collect_dynamic_libs("av") + collect_dynamic_libs("sounddevice")
datas = collect_data_files("sounddevice")  # includes _sounddevice_data PortAudio DLL

a = Analysis(
    [os.path.join(SRC, "livecue", "__main__.py")],
    pathex=[SRC],
    binaries=binaries,
    datas=datas,
    hiddenimports=["scipy.signal", "av", "sounddevice"],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["matplotlib", "tkinter", "PIL", "pandas"],
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,           # onedir: binaries live beside the exe
    name="LiveCueEQ",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,                       # UPX can corrupt Qt / FFmpeg DLLs
    console=False,                   # GUI app: no console window
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=os.path.join(ROOT, "assets", "livecue.ico"),
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="LiveCueEQ",                # -> dist/LiveCueEQ/
)
