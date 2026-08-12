"""Application entry point.

Run with ``python -m livecue`` (dev) or via the packaged ``LiveCueEQ.exe``.
"""

from __future__ import annotations

import sys


def main() -> int:
    # Import Qt lazily so ``python -m livecue --version`` stays cheap.
    from PySide6.QtGui import QFont
    from PySide6.QtWidgets import QApplication

    from . import __version__
    from .ui import theme
    from .ui.main_window import MainWindow

    if "--version" in sys.argv:
        print(f"LiveCue EQ {__version__}")
        return 0

    app = QApplication(sys.argv)
    app.setApplicationName("LiveCue EQ")
    app.setApplicationDisplayName("LiveCue EQ")
    app.setOrganizationName("LiveCueEQ")
    app.setFont(QFont("Segoe UI", theme.FS_NORMAL))
    app.setStyleSheet(theme.qss())

    window = MainWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
