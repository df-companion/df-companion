from __future__ import annotations

from pathlib import Path
import threading
from typing import Callable, Mapping, Optional, Union

from PIL import Image, ImageDraw, ImageFont
from PySide6.QtCore import QPointF, QRect, QRectF, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetricsF,
    QGuiApplication,
    QImage,
    QKeyEvent,
    QMouseEvent,
    QPainter,
    QPaintEvent,
    QPen,
)
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from df_tracker.capture.ocr_engine import OcrBackendProtocol
from df_tracker.capture.screen_grabber import (
    INNER_CITY_CAPTURE_REGIONS,
    OUTPOST_CAPTURE_REGIONS,
    NormalizedRegion,
)
from df_tracker.ui.themes import (
    DEFAULT_THEME_ID,
    THEME_DF_NATIVE,
    ThemePalette,
    get_theme,
)

CALIBRATOR_REGION_KEYS: tuple[str, ...] = ("xp", "cash", "loot")

REGION_STYLES: dict[str, tuple[str, str]] = {
    "xp": ("XP", "#57d947"),
    "cash": ("CASH", "#f59e0b"),
    "loot": ("LOOT", "#38bdf8"),
}

SNIP_STEP_INSTRUCTIONS: dict[str, dict[str, str]] = {
    "xp": {
        "title": "XP Line",
        "instruction": "Drag tightly around your level & XP text (top-left of Inner City HUD).",
        "sample": "LVL 207: 13,057K / 15,000K (87%)",
    },
    "cash": {
        "title": "Cash Readout",
        "instruction": "Drag around your Cash readout (or press S to skip if Cash is hidden).",
        "sample": "CASH: $2,344",
    },
    "loot": {
        "title": "Loot Popup Text",
        "instruction": "Clip ONLY the top text ('ITEM FOUND' + item name & qty) — skip the YES/NO buttons below to keep OCR under 150ms.",
        "sample": "ITEM FOUND — 12.7MM RIFLE BULLETS (397)",
    },
}

MIN_REGION_SIZE = 0.02
HANDLE_HIT_RADIUS_PX = 10.0


def _load_pil_font(size: int) -> ImageFont.ImageFont:
    for candidate in (
        "C:/Windows/Fonts/arial.ttf",
        "C:/Windows/Fonts/consola.ttf",
        "C:/Windows/Fonts/segoeui.ttf",
    ):
        if Path(candidate).exists():
            try:
                return ImageFont.truetype(candidate, size)
            except OSError:
                continue
    return ImageFont.load_default()


_REFERENCE_SCREENSHOT_PATH = (
    Path(__file__).resolve().parent / "assets" / "df1_tutorial_inner_city.jpg"
)


def load_reference_game_snapshot(
    *,
    width: int = 960,
    height: int = 540,
) -> Image.Image:
    if _REFERENCE_SCREENSHOT_PATH.exists():
        try:
            with Image.open(_REFERENCE_SCREENSHOT_PATH) as loaded:
                return loaded.convert("RGB")
        except Exception:
            pass
    return Image.new("RGB", (width, height), (14, 10, 8))


def pil_to_qimage(image: Image.Image) -> QImage:
    rgb = image.convert("RGB")
    data = rgb.tobytes("raw", "RGB")
    qimg = QImage(data, rgb.width, rgb.height, rgb.width * 3, QImage.Format.Format_RGB888)
    # Copy detaches the QImage from the temporary Python bytes buffer.
    return qimg.copy()


def _clamp_region_with_min(
    x1: float, y1: float, x2: float, y2: float
) -> NormalizedRegion:
    left = max(0.0, min(1.0 - MIN_REGION_SIZE, float(x1)))
    top = max(0.0, min(1.0 - MIN_REGION_SIZE, float(y1)))
    right = max(left + MIN_REGION_SIZE, min(1.0, float(x2)))
    bottom = max(top + MIN_REGION_SIZE, min(1.0, float(y2)))
    return NormalizedRegion(
        x=round(left, 4),
        y=round(top, 4),
        w=round(right - left, 4),
        h=round(bottom - top, 4),
    )


def _clamp_dragged_region(
    x: float, y: float, w: float, h: float
) -> NormalizedRegion:
    width = max(MIN_REGION_SIZE, min(1.0, float(w)))
    height = max(MIN_REGION_SIZE, min(1.0, float(h)))
    left = max(0.0, min(1.0 - width, float(x)))
    top = max(0.0, min(1.0 - height, float(y)))
    return NormalizedRegion(
        x=round(left, 4),
        y=round(top, 4),
        w=round(width, 4),
        h=round(height, 4),
    )


class RegionCanvasWidget(QWidget):
    region_changed = Signal(str, object)
    regions_changed = Signal(dict)
    interaction_finished = Signal(str)

    def __init__(
        self,
        *,
        theme: Union[str, ThemePalette] = DEFAULT_THEME_ID,
        regions: Optional[Mapping[str, NormalizedRegion]] = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._theme: ThemePalette = get_theme(theme)
        initial = regions or INNER_CITY_CAPTURE_REGIONS
        self._regions: dict[str, NormalizedRegion] = {
            key: initial[key].clamped() for key in CALIBRATOR_REGION_KEYS if key in initial
        }
        for key in CALIBRATOR_REGION_KEYS:
            self._regions.setdefault(key, INNER_CITY_CAPTURE_REGIONS[key])

        self._previews: dict[str, str] = {key: "" for key in CALIBRATOR_REGION_KEYS}
        self._pil_image: Image.Image = load_reference_game_snapshot()
        self._qimage: QImage = pil_to_qimage(self._pil_image)

        self._selected_key: Optional[str] = "xp"
        self._active_key: Optional[str] = None
        self._active_mode: Optional[str] = None
        self._drag_start_norm: tuple[float, float] = (0.0, 0.0)
        self._drag_start_region: Optional[NormalizedRegion] = None

        self.setMouseTracking(True)
        self.setMinimumSize(480, 270)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

    @property
    def regions(self) -> dict[str, NormalizedRegion]:
        return dict(self._regions)

    @property
    def snapshot_image(self) -> Image.Image:
        return self._pil_image

    @property
    def selected_region_key(self) -> Optional[str]:
        return self._selected_key

    def set_theme(self, theme: Union[str, ThemePalette]) -> None:
        self._theme = get_theme(theme)
        self.update()

    def set_snapshot_image(self, image: Image.Image) -> None:
        self._pil_image = image.convert("RGB")
        self._qimage = pil_to_qimage(self._pil_image)
        self.update()

    def set_regions(self, regions: Mapping[str, NormalizedRegion]) -> None:
        for key in CALIBRATOR_REGION_KEYS:
            if key in regions:
                reg = regions[key].clamped()
                self._regions[key] = _clamp_dragged_region(reg.x, reg.y, reg.w, reg.h)
        self.update()
        self.regions_changed.emit(self.regions)

    def set_region(self, key: str, region: NormalizedRegion) -> NormalizedRegion:
        if key not in CALIBRATOR_REGION_KEYS:
            raise KeyError(f"Unknown calibrator region: {key!r}")
        clamped = _clamp_dragged_region(region.x, region.y, region.w, region.h)
        self._regions[key] = clamped
        self.update()
        self.region_changed.emit(key, clamped)
        self.regions_changed.emit(self.regions)
        return clamped

    def set_preview_text(self, key: str, text: str) -> None:
        if key in CALIBRATOR_REGION_KEYS:
            self._previews[key] = str(text)
            self.update()

    def _image_rect(self) -> QRectF:
        pad = 10.0
        avail_w = max(10.0, float(self.width()) - pad * 2.0)
        avail_h = max(10.0, float(self.height()) - pad * 2.0)
        img_w = max(1.0, float(self._qimage.width()))
        img_h = max(1.0, float(self._qimage.height()))

        scale = min(avail_w / img_w, avail_h / img_h)
        draw_w = img_w * scale
        draw_h = img_h * scale
        left = (float(self.width()) - draw_w) / 2.0
        top = (float(self.height()) - draw_h) / 2.0
        return QRectF(left, top, draw_w, draw_h)

    def normalized_to_canvas(self, nx: float, ny: float) -> QPointF:
        rect = self._image_rect()
        return QPointF(
            rect.left() + float(nx) * rect.width(),
            rect.top() + float(ny) * rect.height(),
        )

    def canvas_to_normalized(self, point: QPointF) -> tuple[float, float]:
        rect = self._image_rect()
        nx = (point.x() - rect.left()) / max(1.0, rect.width())
        ny = (point.y() - rect.top()) / max(1.0, rect.height())
        return (nx, ny)

    def _region_rect_canvas(self, key: str) -> QRectF:
        reg = self._regions[key]
        tl = self.normalized_to_canvas(reg.x, reg.y)
        br = self.normalized_to_canvas(reg.x + reg.w, reg.y + reg.h)
        return QRectF(tl, br)

    def _handle_points(self, box: QRectF) -> dict[str, QPointF]:
        return {
            "nw": box.topLeft(),
            "ne": box.topRight(),
            "sw": box.bottomLeft(),
            "se": box.bottomRight(),
        }

    def _hit_test(self, pos: QPointF) -> tuple[Optional[str], Optional[str]]:
        order = list(reversed(CALIBRATOR_REGION_KEYS))
        if self._selected_key in order:
            order.remove(self._selected_key)
            order.insert(0, self._selected_key)

        for key in order:
            box = self._region_rect_canvas(key)
            for corner, pt in self._handle_points(box).items():
                if (
                    abs(pos.x() - pt.x()) <= HANDLE_HIT_RADIUS_PX
                    and abs(pos.y() - pt.y()) <= HANDLE_HIT_RADIUS_PX
                ):
                    return (key, corner)

        for key in order:
            if self._region_rect_canvas(key).contains(pos):
                return (key, "move")

        return (None, None)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() != Qt.MouseButton.LeftButton:
            super().mousePressEvent(event)
            return

        pos = event.position()
        key, mode = self._hit_test(pos)
        if key is not None and mode is not None:
            self._selected_key = key
            self._active_key = key
            self._active_mode = mode
            self._drag_start_norm = self.canvas_to_normalized(pos)
            self._drag_start_region = self._regions[key]
            self.update()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        pos = event.position()
        if (
            self._active_key is None
            or self._active_mode is None
            or self._drag_start_region is None
        ):
            _, hover_mode = self._hit_test(pos)
            if hover_mode in ("nw", "se"):
                self.setCursor(Qt.CursorShape.SizeFDiagCursor)
            elif hover_mode in ("ne", "sw"):
                self.setCursor(Qt.CursorShape.SizeBDiagCursor)
            elif hover_mode == "move":
                self.setCursor(Qt.CursorShape.SizeAllCursor)
            else:
                self.setCursor(Qt.CursorShape.ArrowCursor)
            super().mouseMoveEvent(event)
            return

        curr_x, curr_y = self.canvas_to_normalized(pos)
        start_x, start_y = self._drag_start_norm
        dx = curr_x - start_x
        dy = curr_y - start_y
        orig = self._drag_start_region

        if self._active_mode == "move":
            updated = _clamp_dragged_region(orig.x + dx, orig.y + dy, orig.w, orig.h)
        else:
            x1 = orig.x
            y1 = orig.y
            x2 = orig.x + orig.w
            y2 = orig.y + orig.h
            clamped_x = max(0.0, min(1.0, curr_x))
            clamped_y = max(0.0, min(1.0, curr_y))

            if "w" in self._active_mode:
                x1 = min(clamped_x, x2 - MIN_REGION_SIZE)
            if "e" in self._active_mode:
                x2 = max(clamped_x, x1 + MIN_REGION_SIZE)
            if "n" in self._active_mode:
                y1 = min(clamped_y, y2 - MIN_REGION_SIZE)
            if "s" in self._active_mode:
                y2 = max(clamped_y, y1 + MIN_REGION_SIZE)

            updated = _clamp_region_with_min(x1, y1, x2, y2)

        self._regions[self._active_key] = updated
        self.update()
        self.region_changed.emit(self._active_key, updated)
        event.accept()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if self._active_key is not None and event.button() == Qt.MouseButton.LeftButton:
            finished_key = self._active_key
            self._active_key = None
            self._active_mode = None
            self._drag_start_region = None
            self.regions_changed.emit(self.regions)
            self.interaction_finished.emit(finished_key)
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        try:
            painter.fillRect(self.rect(), QColor(self._theme.bg_input))
            border_color = (
                QColor(self._theme.border_accent)
                if self._theme.id == THEME_DF_NATIVE
                else QColor(self._theme.border_primary)
            )
            painter.setPen(QPen(border_color, float(self._theme.border_width)))
            painter.drawRect(
                QRectF(0.5, 0.5, self.width() - 1.0, self.height() - 1.0)
            )

            img_rect = self._image_rect()
            painter.drawImage(img_rect, self._qimage)

            tag_font = QFont("Consolas", 8, QFont.Weight.Bold)
            preview_font = QFont("Consolas", 8)
            tag_metrics = QFontMetricsF(tag_font)
            preview_metrics = QFontMetricsF(preview_font)

            for key in CALIBRATOR_REGION_KEYS:
                label, color_hex = REGION_STYLES[key]
                color = QColor(color_hex)
                box = self._region_rect_canvas(key)
                is_selected = key == self._selected_key

                fill = QColor(color)
                fill.setAlpha(48 if is_selected else 28)
                painter.setBrush(fill)
                painter.setPen(QPen(color, 2.2 if is_selected else 1.5))
                painter.drawRect(box)

                painter.setFont(tag_font)
                tag_w = tag_metrics.horizontalAdvance(label) + 12.0
                tag_h = 18.0
                tag_y = max(img_rect.top(), box.top() - tag_h)
                tag_rect = QRectF(box.left(), tag_y, tag_w, tag_h)
                painter.setBrush(color)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.drawRect(tag_rect)
                painter.setPen(QColor("#0a0a0a"))
                painter.drawText(tag_rect, Qt.AlignmentFlag.AlignCenter, label)

                handle_size = 7.0
                painter.setBrush(color)
                painter.setPen(QPen(QColor("#0a0a0a"), 1.0))
                for pt in self._handle_points(box).values():
                    painter.drawRect(
                        QRectF(
                            pt.x() - handle_size / 2.0,
                            pt.y() - handle_size / 2.0,
                            handle_size,
                            handle_size,
                        )
                    )
        finally:
            painter.end()


class ScreenSnipOverlay(QWidget):
    region_snipped = Signal(str, object)
    snip_completed = Signal(dict)
    snip_cancelled = Signal()

    def __init__(
        self,
        snapshot: Image.Image,
        *,
        steps: Optional[list[str]] = None,
        target_rect: Optional[QRect] = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._pil_image = snapshot.convert("RGB")
        self._qimage = pil_to_qimage(self._pil_image)
        valid_steps = [s for s in (steps or list(CALIBRATOR_REGION_KEYS)) if s in CALIBRATOR_REGION_KEYS]
        self._steps: list[str] = valid_steps or list(CALIBRATOR_REGION_KEYS)
        self._step_index: int = 0
        self._captured: dict[str, NormalizedRegion] = {}
        self._drag_start: Optional[QPointF] = None
        self._drag_current: Optional[QPointF] = None

        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, False)
        self.setCursor(Qt.CursorShape.CrossCursor)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

        geom = target_rect
        if geom is None:
            screen = QGuiApplication.primaryScreen()
            geom = screen.geometry() if screen is not None else QRect(0, 0, 1280, 720)
        self.setGeometry(geom)

    @property
    def current_step_key(self) -> Optional[str]:
        if 0 <= self._step_index < len(self._steps):
            return self._steps[self._step_index]
        return None

    @property
    def captured_regions(self) -> dict[str, NormalizedRegion]:
        return dict(self._captured)

    def _to_norm(self, pt: QPointF) -> tuple[float, float]:
        w = max(1.0, float(self.width()))
        h = max(1.0, float(self.height()))
        return (
            max(0.0, min(1.0, pt.x() / w)),
            max(0.0, min(1.0, pt.y() / h)),
        )

    def simulate_drag(
        self,
        start_norm: tuple[float, float],
        end_norm: tuple[float, float],
    ) -> Optional[NormalizedRegion]:
        step_key = self.current_step_key
        if step_key is None:
            return None
        x1, x2 = sorted((start_norm[0], end_norm[0]))
        y1, y2 = sorted((start_norm[1], end_norm[1]))
        region = _clamp_region_with_min(x1, y1, x2, y2)
        self._commit_region(step_key, region)
        return region

    def skip_current_step(self) -> None:
        self._drag_start = None
        self._drag_current = None
        self._advance_step()

    def _commit_region(self, step_key: str, region: NormalizedRegion) -> None:
        self._captured[step_key] = region
        self.region_snipped.emit(step_key, region)
        self._drag_start = None
        self._drag_current = None
        self._advance_step()

    def _advance_step(self) -> None:
        self._step_index += 1
        if self._step_index >= len(self._steps):
            captured = dict(self._captured)
            self.hide()
            self.close()
            self.snip_completed.emit(captured)
        else:
            self.update()

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self.hide()
            self.close()
            self.snip_cancelled.emit()
            event.accept()
            return
        if event.key() == Qt.Key.Key_S:
            self.skip_current_step()
            event.accept()
            return
        super().keyPressEvent(event)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_start = event.position()
            self._drag_current = event.position()
            self.update()
            event.accept()
            return
        if event.button() == Qt.MouseButton.RightButton:
            self.hide()
            self.close()
            self.snip_cancelled.emit()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._drag_start is not None:
            self._drag_current = event.position()
            self.update()
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if (
            event.button() == Qt.MouseButton.LeftButton
            and self._drag_start is not None
            and self.current_step_key is not None
        ):
            nx1, ny1 = self._to_norm(self._drag_start)
            nx2, ny2 = self._to_norm(event.position())
            if abs(nx2 - nx1) >= MIN_REGION_SIZE and abs(ny2 - ny1) >= MIN_REGION_SIZE:
                left, right = sorted((nx1, nx2))
                top, bottom = sorted((ny1, ny2))
                self._commit_region(
                    self.current_step_key,
                    _clamp_region_with_min(left, top, right, bottom),
                )
            else:
                self._drag_start = None
                self._drag_current = None
                self.update()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        try:
            full_rect = QRectF(0.0, 0.0, float(self.width()), float(self.height()))
            painter.drawImage(full_rect, self._qimage)
            painter.fillRect(full_rect, QColor(0, 0, 0, 150))

            step_key = self.current_step_key or "xp"
            _, color_hex = REGION_STYLES[step_key]
            accent = QColor(color_hex)

            if self._drag_start is not None and self._drag_current is not None:
                sel = QRectF(self._drag_start, self._drag_current).normalized()
                painter.save()
                painter.setClipRect(sel)
                painter.drawImage(full_rect, self._qimage)
                painter.restore()
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.setPen(QPen(accent, 2.2))
                painter.drawRect(sel)
                dim_text = f"{int(sel.width())}x{int(sel.height())} px"
                painter.setFont(QFont("Consolas", 9, QFont.Weight.Bold))
                painter.setPen(QColor("#0a0a0a"))
                tag_r = QRectF(sel.left(), max(0.0, sel.top() - 20.0), 92.0, 18.0)
                painter.setBrush(accent)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.drawRect(tag_r)
                painter.setPen(QColor("#0a0a0a"))
                painter.drawText(tag_r, Qt.AlignmentFlag.AlignCenter, dim_text)

            meta = SNIP_STEP_INSTRUCTIONS[step_key]
            card_w = min(560.0, max(340.0, self.width() - 40.0))
            card_h = 92.0
            card_rect = QRectF((self.width() - card_w) / 2.0, 16.0, card_w, card_h)
            painter.setBrush(QColor(12, 9, 7, 238))
            painter.setPen(QPen(accent, 2.0))
            painter.drawRoundedRect(card_rect, 4.0, 4.0)

            step_label = (
                f"STEP {self._step_index + 1}/{len(self._steps)}: "
                f"CLIP {meta['title'].upper()}   ·   Drag to clip · S = Skip · Esc = Cancel"
            )
            painter.setFont(QFont("Segoe UI", 10, QFont.Weight.Bold))
            painter.setPen(accent)
            painter.drawText(
                card_rect.adjusted(14.0, 8.0, -14.0, -56.0),
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                step_label,
            )
            painter.setFont(QFont("Segoe UI", 9))
            painter.setPen(QColor("#f0e6d6"))
            painter.drawText(
                card_rect.adjusted(14.0, 32.0, -14.0, -34.0),
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                meta["instruction"],
            )

            sample_rect = card_rect.adjusted(14.0, 58.0, -14.0, -8.0)
            painter.setBrush(QColor(45, 45, 45, 220))
            painter.setPen(QPen(QColor("#6e5336"), 1.0))
            painter.drawRoundedRect(sample_rect, 2.0, 2.0)
            painter.setFont(QFont("Consolas", 9, QFont.Weight.Bold))
            painter.setPen(QColor("#ffffff"))
            painter.drawText(
                sample_rect.adjusted(8.0, 0.0, -8.0, 0.0),
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                f"SAMPLE:  {meta['sample']}",
            )
        finally:
            painter.end()


class VisualCalibratorWidget(QWidget):
    regions_changed = Signal(dict)
    preset_applied = Signal(str)
    snapshot_requested = Signal()
    snip_requested = Signal(str)
    previews_updated = Signal(dict)
    _ocr_preview_ready = Signal(int, dict)

    def __init__(
        self,
        *,
        theme: Union[str, ThemePalette] = DEFAULT_THEME_ID,
        regions: Optional[Mapping[str, NormalizedRegion]] = None,
        ocr_engine: Optional[OcrBackendProtocol] = None,
        ocr_preview_callback: Optional[Callable[[str, Image.Image], str]] = None,
        snapshot_provider: Optional[Callable[[], Optional[Image.Image]]] = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._theme: ThemePalette = get_theme(theme)
        self._ocr_engine = ocr_engine
        self._ocr_preview_callback = ocr_preview_callback
        self._snapshot_provider = snapshot_provider
        self._active_preset = "inner_city"
        self._ocr_preview_gen = 0

        self._preview_labels: dict[str, QLabel] = {}
        self._coord_labels: dict[str, QLabel] = {}

        self._ocr_preview_ready.connect(self._on_async_ocr_preview_ready)
        self._build_ui(regions)
        self.set_theme(self._theme)
        self._sync_coord_labels()

    def _build_ui(self, regions: Optional[Mapping[str, NormalizedRegion]]) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(12, 10, 12, 10)
        root.setSpacing(10)

        header = QHBoxLayout()
        header.setSpacing(12)

        title_col = QVBoxLayout()
        title_col.setSpacing(2)
        title_lbl = QLabel("HUD Calibration", self)
        title_lbl.setStyleSheet("font-size: 16px; font-weight: 700;")
        subtitle_lbl = QLabel(
            "One click to align XP, Cash, and Loot with your game.", self
        )
        subtitle_lbl.setProperty("role", "muted")
        title_col.addWidget(title_lbl)
        title_col.addWidget(subtitle_lbl)
        header.addLayout(title_col, stretch=1)

        self.snip_all_button = QPushButton("Calibrate from Game", self)
        self.snip_all_button.setProperty("variant", "primary")
        self.snip_all_button.setMinimumHeight(34)
        self.snip_all_button.clicked.connect(lambda: self.snip_requested.emit("all"))
        header.addWidget(self.snip_all_button)

        root.addLayout(header)

        self.canvas = RegionCanvasWidget(
            theme=self._theme,
            regions=regions,
            parent=self,
        )
        self.canvas.region_changed.connect(self._on_region_changed)
        self.canvas.regions_changed.connect(self._on_regions_changed)
        self.canvas.interaction_finished.connect(self._on_interaction_finished)
        root.addWidget(self.canvas, stretch=1)

        cards_layout = QHBoxLayout()
        cards_layout.setSpacing(10)

        self.snip_buttons: dict[str, QPushButton] = {}
        for key in CALIBRATOR_REGION_KEYS:
            label_title, color_hex = REGION_STYLES[key]
            card = QFrame(self)
            card.setProperty("card", True)
            card_layout = QHBoxLayout(card)
            card_layout.setContentsMargins(10, 8, 8, 8)
            card_layout.setSpacing(8)

            swatch = QLabel(card)
            swatch.setFixedSize(9, 9)
            swatch.setStyleSheet(
                f"background-color: {color_hex}; border-radius: 4px; border: none;"
            )
            card_layout.addWidget(swatch)

            text_col = QVBoxLayout()
            text_col.setSpacing(1)
            row_title = QLabel(label_title.title(), card)
            row_title.setStyleSheet("font-weight: 700; font-size: 12px;")
            preview_lbl = QLabel("Ready", card)
            preview_lbl.setProperty("role", "muted")
            preview_lbl.setWordWrap(True)
            preview_lbl.setTextInteractionFlags(
                Qt.TextInteractionFlag.TextSelectableByMouse
            )
            text_col.addWidget(row_title)
            text_col.addWidget(preview_lbl)
            card_layout.addLayout(text_col, stretch=1)

            coord_lbl = QLabel("", card)
            coord_lbl.setVisible(False)
            self._coord_labels[key] = coord_lbl
            self._preview_labels[key] = preview_lbl

            sbtn = QPushButton("Re-snip", card)
            sbtn.setFlat(True)
            sbtn.setCursor(Qt.CursorShape.PointingHandCursor)
            sbtn.setToolTip(f"Re-snip {label_title}")
            sbtn.clicked.connect(lambda _checked=False, k=key: self.snip_requested.emit(k))
            self.snip_buttons[key] = sbtn
            card_layout.addWidget(sbtn)

            cards_layout.addWidget(card, stretch=1)

        root.addLayout(cards_layout)

        # Secondary controls stay off the default canvas and live in the collapsible Advanced drawer.
        self.advanced_panel = QFrame(self)
        self.advanced_panel.setProperty("card", True)
        adv_layout = QHBoxLayout(self.advanced_panel)
        adv_layout.setContentsMargins(10, 6, 10, 6)
        adv_layout.setSpacing(6)

        self.inner_city_preset_button = QPushButton("Inner City Preset", self.advanced_panel)
        self.inner_city_preset_button.clicked.connect(
            lambda: self.apply_preset("inner_city")
        )
        adv_layout.addWidget(self.inner_city_preset_button)

        self.outpost_preset_button = QPushButton("Outpost Preset", self.advanced_panel)
        self.outpost_preset_button.clicked.connect(
            lambda: self.apply_preset("outpost")
        )
        adv_layout.addWidget(self.outpost_preset_button)

        self.capture_snapshot_button = QPushButton("Capture Snapshot", self.advanced_panel)
        self.capture_snapshot_button.clicked.connect(self._on_capture_snapshot)
        adv_layout.addWidget(self.capture_snapshot_button)

        self.refresh_ocr_button = QPushButton("Run OCR Preview", self.advanced_panel)
        self.refresh_ocr_button.clicked.connect(self.refresh_ocr_previews_async)
        adv_layout.addWidget(self.refresh_ocr_button)
        adv_layout.addStretch(1)

        self.advanced_panel.setVisible(False)
        root.addWidget(self.advanced_panel)

    @property
    def regions(self) -> dict[str, NormalizedRegion]:
        return self.canvas.regions

    @property
    def active_preset(self) -> str:
        return self._active_preset

    def preview_texts(self) -> dict[str, str]:
        return {key: lbl.text() for key, lbl in self._preview_labels.items()}

    def set_theme(self, theme: Union[str, ThemePalette]) -> None:
        self._theme = get_theme(theme)
        self.canvas.set_theme(self._theme)

    def set_ocr_preview_callback(
        self, callback: Optional[Callable[[str, Image.Image], str]]
    ) -> None:
        self._ocr_preview_callback = callback

    def set_ocr_engine(self, engine: Optional[OcrBackendProtocol]) -> None:
        self._ocr_engine = engine

    def set_snapshot_image(
        self, image: Image.Image, *, refresh_preview: bool = False
    ) -> None:
        self.canvas.set_snapshot_image(image)
        if refresh_preview:
            self.refresh_ocr_previews()

    def set_region(self, key: str, region: NormalizedRegion) -> NormalizedRegion:
        updated = self.canvas.set_region(key, region)
        self._sync_coord_labels()
        return updated

    def set_regions(self, regions: Mapping[str, NormalizedRegion]) -> None:
        self.canvas.set_regions(regions)
        self._sync_coord_labels()

    def apply_preset(self, preset: str) -> dict[str, NormalizedRegion]:
        cleaned = str(preset or "").strip().lower()
        if cleaned in ("outpost", "outpost_sidebar"):
            source = OUTPOST_CAPTURE_REGIONS
            normalized_preset = "outpost"
        else:
            source = INNER_CITY_CAPTURE_REGIONS
            normalized_preset = "inner_city"

        self._active_preset = normalized_preset
        subset = {key: source[key] for key in CALIBRATOR_REGION_KEYS}
        self.canvas.set_regions(subset)
        self._sync_coord_labels()
        self.preset_applied.emit(normalized_preset)
        if self._ocr_preview_callback is not None or self._ocr_engine is not None:
            self.refresh_ocr_previews()
        return self.regions

    def crop_region(self, region_key: str) -> Image.Image:
        region = self.canvas.regions[region_key].clamped()
        img = self.canvas.snapshot_image
        w, h = img.size
        left = max(0, min(w - 1, int(round(region.x * w))))
        top = max(0, min(h - 1, int(round(region.y * h))))
        right = max(left + 1, min(w, int(round((region.x + region.w) * w))))
        bottom = max(top + 1, min(h, int(round((region.y + region.h) * h))))
        return img.crop((left, top, right, bottom))

    def _run_region_ocr_crop(self, region_key: str, crop: Image.Image) -> str:
        if self._ocr_preview_callback is not None:
            result = self._ocr_preview_callback(region_key, crop)
            return str(result or "").strip() or "(no text detected)"

        if self._ocr_engine is not None:
            if region_key == "xp":
                parsed, ocr_res = self._ocr_engine.read_xp(crop)
                if parsed is not None:
                    return f"{ocr_res.text}  [Lv.{parsed.level} {parsed.percent:.0f}%]"
                return ocr_res.text or "(no XP text detected)"
            if region_key == "cash":
                parsed, ocr_res = self._ocr_engine.read_cash(crop)
                if parsed is not None:
                    return f"{ocr_res.text}  [${parsed.amount:,}]"
                return ocr_res.text or "(no Cash text detected)"
            if region_key == "loot":
                parsed, ocr_res = self._ocr_engine.read_loot(crop)
                if parsed is not None:
                    detail = (
                        f"${parsed.cash_amount:,}"
                        if parsed.cash_amount > 0
                        else f"{parsed.quantity}x {parsed.item_name}"
                    )
                    return f"{ocr_res.text}  [{detail}]"
                return ocr_res.text or "(no Loot text detected)"

        return "(OCR preview idle)"

    def _run_region_ocr(self, region_key: str) -> str:
        return self._run_region_ocr_crop(region_key, self.crop_region(region_key))

    def refresh_ocr_previews(self) -> dict[str, str]:
        results: dict[str, str] = {}
        for key in CALIBRATOR_REGION_KEYS:
            try:
                text = self._run_region_ocr(key)
            except Exception as exc:
                text = f"OCR error: {exc}"
            results[key] = text
            self._preview_labels[key].setText(text)
            self.canvas.set_preview_text(key, text)
        self.previews_updated.emit(dict(results))
        return results

    def refresh_ocr_previews_async(self, keys: Optional[list[str]] = None) -> None:
        target_keys = [
            k
            for k in (keys or list(CALIBRATOR_REGION_KEYS))
            if k in CALIBRATOR_REGION_KEYS
        ]
        self._ocr_preview_gen += 1
        gen = self._ocr_preview_gen

        if self._ocr_preview_callback is None and self._ocr_engine is None:
            for key in target_keys:
                self._preview_labels[key].setText("(OCR preview idle)")
                self.canvas.set_preview_text(key, "(OCR preview idle)")
            self.previews_updated.emit(self.preview_texts())
            return

        crops = {key: self.crop_region(key) for key in target_keys}
        for key in target_keys:
            self._preview_labels[key].setText("Running OCR preview...")

        def _worker() -> None:
            results: dict[str, str] = {}
            for key, crop in crops.items():
                try:
                    results[key] = self._run_region_ocr_crop(key, crop)
                except Exception as exc:
                    results[key] = f"OCR error: {exc}"
            try:
                self._ocr_preview_ready.emit(gen, results)
            except RuntimeError:
                return

        threading.Thread(
            target=_worker,
            name="df-tracker-calibrator-ocr",
            daemon=True,
        ).start()

    def _on_async_ocr_preview_ready(self, gen: int, results: dict) -> None:
        if gen != self._ocr_preview_gen:
            return
        for key, text in results.items():
            if key in self._preview_labels:
                self._preview_labels[key].setText(text)
                self.canvas.set_preview_text(key, text)
        self.previews_updated.emit(self.preview_texts())

    def _refresh_single_preview(self, key: str) -> None:
        if self._ocr_preview_callback is None and self._ocr_engine is None:
            return
        try:
            text = self._run_region_ocr(key)
        except Exception as exc:
            text = f"OCR error: {exc}"
        self._preview_labels[key].setText(text)
        self.canvas.set_preview_text(key, text)
        self.previews_updated.emit(self.preview_texts())

    def _sync_coord_labels(self) -> None:
        for key, reg in self.canvas.regions.items():
            text = f"x={reg.x:.2f} y={reg.y:.2f} w={reg.w:.2f} h={reg.h:.2f}"
            if key in self._coord_labels:
                self._coord_labels[key].setText(text)
            if key in self._preview_labels:
                self._preview_labels[key].setToolTip(text)

    def _on_region_changed(self, _key: str, _region: object) -> None:
        self._sync_coord_labels()

    def _on_regions_changed(self, regions: dict[str, NormalizedRegion]) -> None:
        self._sync_coord_labels()
        self.regions_changed.emit(dict(regions))

    def _on_interaction_finished(self, key: str) -> None:
        self._refresh_single_preview(key)

    def _on_capture_snapshot(self) -> None:
        self.snapshot_requested.emit()
        if self._snapshot_provider is not None:
            shot = self._snapshot_provider()
            if shot is not None:
                self.set_snapshot_image(shot, refresh_preview=False)
                self.refresh_ocr_previews_async()
