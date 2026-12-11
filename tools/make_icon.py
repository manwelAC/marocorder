"""Generate assets/macrocorder.ico (16-256 px PNG frames) and assets/macrocorder.png (256 px).

Usage:  python tools/make_icon.py [assets_dir]
Uses the existing app logo drawing code (macrocorder.ui.icons.app_logo_pixmap).
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")  # no window, works headless

from PySide6.QtGui import QGuiApplication  # noqa: E402

from macrocorder.ui import icons  # noqa: E402


def main(argv: list[str]) -> int:
    assets_dir = Path(argv[1]) if len(argv) > 1 else PROJECT_ROOT / "assets"
    app = QGuiApplication.instance() or QGuiApplication(argv[:1])  # noqa: F841 (QPixmap needs it)
    ico_path, png_path = icons.write_app_icon_files(assets_dir)
    print(f"Wrote {ico_path} ({ico_path.stat().st_size} bytes, sizes {list(icons.ICO_SIZES)})")
    print(f"Wrote {png_path} ({png_path.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
