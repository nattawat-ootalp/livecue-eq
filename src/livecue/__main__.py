"""Application entry point.

Run with ``python -m livecue`` (dev) or via the packaged ``LiveCueEQ.exe``.
"""

from __future__ import annotations

import sys


def main() -> int:
    # Import Qt lazily so ``python -m livecue --version`` stays cheap.
    from PySide6.QtGui import QFont
    from PySide6.QtWidgets import QApplication

    # Absolute imports: this module is the *entry script* under PyInstaller,
    # where it runs as top-level ``__main__`` with no parent package, so relative
    # imports would fail.  Absolute imports work both frozen and via ``-m``.
    from livecue import __version__
    from livecue.ui import theme
    from livecue.ui.main_window import MainWindow

    if "--version" in sys.argv:
        print(f"LiveCue EQ {__version__}")
        return 0

    # Headless diagnostic: try to open an output device and exit 0/2.  Useful for
    # verifying the packaged app can open a specific device without the GUI.
    if "--check-device" in sys.argv:
        from livecue.audio import devices
        from livecue.audio.engine import AudioEngine
        i = sys.argv.index("--check-device")
        name = sys.argv[i + 1] if i + 1 < len(sys.argv) else None
        idx = (devices.find_device_index(name) if name
               else devices.default_output_index())
        engine = AudioEngine()
        ok = engine.start_stream(idx, False)
        engine.shutdown()
        return 0 if ok else 2

    app = QApplication(sys.argv)
    app.setApplicationName("LiveCue EQ")
    app.setApplicationDisplayName("LiveCue EQ")
    app.setOrganizationName("LiveCueEQ")
    base_font = QFont()
    base_font.setFamilies(["Segoe UI", "Leelawadee UI", "Noto Sans Thai"])
    base_font.setPointSize(theme.FS_NORMAL)
    app.setFont(base_font)
    app.setStyleSheet(theme.qss())

    window = MainWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
