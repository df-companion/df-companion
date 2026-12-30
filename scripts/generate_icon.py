from __future__ import annotations

import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image
from PySide6.QtCore import QBuffer, QIODevice
from PySide6.QtWidgets import QApplication

from df_tracker.ui.tray import _render_app_icon_pixmap

ICON_SIZES = (16, 24, 32, 48, 64, 128, 256)
OUTPUT_PATH = Path(__file__).resolve().parent.parent / "df_tracker" / "ui" / "assets" / "df_tracker.ico"


def _pixmap_to_pil(size: int) -> Image.Image:
    pixmap = _render_app_icon_pixmap(size)
    buf = QBuffer()
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    pixmap.save(buf, "PNG")
    data = bytes(buf.data())
    buf.close()
    import io

    return Image.open(io.BytesIO(data)).convert("RGBA")


def main() -> None:
    _app = QApplication.instance() or QApplication([])
    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    frames = [_pixmap_to_pil(sz) for sz in ICON_SIZES]
    frames[-1].save(
        OUTPUT_PATH,
        format="ICO",
        sizes=[(sz, sz) for sz in ICON_SIZES],
        append_images=frames[:-1],
    )
    print(f"Generated {OUTPUT_PATH} ({OUTPUT_PATH.stat().st_size} bytes)")


if __name__ == "__main__":
    main()
