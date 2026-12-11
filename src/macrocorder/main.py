"""Application entrypoint for Macrocorder."""

from __future__ import annotations

import sys
from pathlib import Path

from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication

from macrocorder.core.win32_input import enable_per_monitor_dpi_awareness
from macrocorder.ui import icons
from macrocorder.ui.main_window import MacrocorderWindow


def _resolve_macros_dir() -> Path:
    """Resolve persistent macros/ folder next to the project or frozen executable."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent / "macros"
    # src/macrocorder/main.py -> project root
    project_root = Path(__file__).resolve().parents[2]
    return project_root / "macros"


def run() -> int:
    enable_per_monitor_dpi_awareness()

    app = QApplication(sys.argv)
    app.setApplicationName("Macrocorder")
    app.setOrganizationName("Macrocorder")
    app.setWindowIcon(QIcon(icons.app_logo_pixmap(64)))

    window = MacrocorderWindow(macros_dir=_resolve_macros_dir())
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(run())
