"""Application entrypoint for Macrocorder."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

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


APP_USER_MODEL_ID = "Macrocorder.App.1"


def _set_app_user_model_id() -> None:
    """Give the process its own taskbar identity so Windows shows Macrocorder's icon, not python's."""
    if sys.platform != "win32":
        return
    try:
        import ctypes

        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_USER_MODEL_ID)
    except Exception:
        pass


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="Macrocorder", allow_abbrev=False)
    parser.add_argument(
        "--follower-sync",
        action="store_true",
        help="start with Follow Host on: mirror playback of the Macrocorder sharing the sync folder",
    )
    parser.add_argument("--macros-dir", type=Path, default=None, help="use this macros folder instead of the default")
    parser.add_argument(
        "--sync-dir", type=Path, default=None, help="host/follower sync folder (default: .sync in the macros folder)"
    )
    parser.add_argument(
        "--auto-target-exe",
        metavar="NAME",
        default=None,
        help="pick the first window of this program (e.g. Game.exe) as Ghost BG target when it opens",
    )
    return parser.parse_known_args(argv)[0]  # Qt handles its own options


def run() -> int:
    args = parse_args(sys.argv[1:])
    enable_per_monitor_dpi_awareness()
    _set_app_user_model_id()  # must happen before any window exists

    app = QApplication(sys.argv)
    app.setApplicationName("Macrocorder")
    app.setOrganizationName("Macrocorder")
    app_icon = icons.app_logo_icon()
    app.setWindowIcon(app_icon)

    window = MacrocorderWindow(
        macros_dir=args.macros_dir or _resolve_macros_dir(),
        follower_sync=args.follower_sync,
        sync_dir=args.sync_dir,
        auto_target_exe=args.auto_target_exe,
    )
    window.setWindowIcon(app_icon)
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(run())
