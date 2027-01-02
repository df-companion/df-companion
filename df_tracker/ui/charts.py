from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from datetime import datetime
import math
from typing import Deque, Optional, Sequence, Union

from PySide6.QtCore import QEvent, QPointF, QRectF, Qt
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetricsF,
    QLinearGradient,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPaintEvent,
    QPen,
    QPixmap,
    QResizeEvent,
)
from PySide6.QtWidgets import QSizePolicy, QWidget

from df_tracker.core.models import PriceHistoryPoint, SampleRecord
from df_tracker.core.perf_monitor import PerfSample, SpikeEvent, VERDICT_APP_SPIKE
from df_tracker.core.tracer import SpanRecord
from df_tracker.ui.themes import (
    DEFAULT_THEME_ID,
    THEME_DF_NATIVE,
    ThemePalette,
    get_df_grit_pixmap,
    get_theme,
)


@dataclass(frozen=True, slots=True)
class ChartPoint:
    elapsed_seconds: float
    xp_per_hour: float
    cash_per_hour: float
    timestamp: Optional[float] = None


def format_rate_compact(value: float, *, prefix: str = "") -> str:
    val = float(value)
    if not math.isfinite(val):
        return f"{prefix}--"
    sign = "-" if val < 0 else ""
    mag = abs(val)
    if mag >= 1_000_000_000:
        return f"{sign}{prefix}{mag / 1_000_000_000:.2f}B"
    if mag >= 1_000_000:
        return f"{sign}{prefix}{mag / 1_000_000:.2f}M"
    if mag >= 10_000:
        return f"{sign}{prefix}{mag / 1_000:.1f}K"
    if mag >= 1_000:
        return f"{sign}{prefix}{mag / 1_000:.2f}K"
    return f"{sign}{prefix}{int(round(mag))}"


def format_elapsed_short(seconds: float) -> str:
    val = float(seconds)
    if not math.isfinite(val):
        return "--:--"
    total = max(0, int(round(val)))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours > 0:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


def _nice_ceiling(max_value: float, minimum: float = 100.0) -> float:
    raw = float(max_value)
    if not math.isfinite(raw):
        return minimum
    val = max(raw, 0.0)
    if val <= 0.0:
        return minimum
    padded = val * 1.15
    if not math.isfinite(padded) or padded <= 0.0:
        return minimum
    exponent = math.floor(math.log10(padded))
    magnitude = 10.0**exponent
    fraction = padded / magnitude
    if fraction <= 1.0:
        step = 1.0
    elif fraction <= 2.0:
        step = 2.0
    elif fraction <= 2.5:
        step = 2.5
    elif fraction <= 5.0:
        step = 5.0
    else:
        step = 10.0
    return max(minimum, step * magnitude)


class PerformanceChartWidget(QWidget):
    def __init__(
        self,
        *,
        theme: Union[str, ThemePalette] = DEFAULT_THEME_ID,
        title: str = "LIVE PERFORMANCE TELEMETRY",
        use_rolling: bool = False,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._theme: ThemePalette = get_theme(theme)
        self._title = title
        self._use_rolling = bool(use_rolling)
        self._points: Deque[ChartPoint] = deque(maxlen=600)
        self._show_xp = True
        self._show_cash = True
        self._hovered_index: Optional[int] = None
        self._hover_text: str = ""
        self._max_points = 600
        self._cached_pixmap: Optional[QPixmap] = None
        self._cache_dirty: bool = True

        self._title_font = QFont("Segoe UI", 9, QFont.Weight.Bold)
        self._legend_font = QFont("Consolas", 8, QFont.Weight.DemiBold)
        self._axis_font = QFont("Consolas", 8)
        self._empty_font = QFont("Segoe UI", 10, QFont.Weight.DemiBold)
        self._rebuild_theme_cache()

        self.setMouseTracking(True)
        self.setMinimumSize(320, 180)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

    def _rebuild_theme_cache(self) -> None:
        t = self._theme
        self._bg_color = QColor(t.chart_bg)
        self._header_bg_color = QColor(t.header_bg)
        self._header_text_color = QColor(t.header_text)
        self._text_primary_color = QColor(t.text_primary)
        self._text_muted_color = QColor(t.text_muted)
        self._xp_color = QColor(t.chart_xp_line)
        self._cash_color = QColor(t.chart_cash_line)
        self._axis_color = QColor(t.chart_axis)
        self._grid_pen = QPen(QColor(t.chart_grid), 1.0, Qt.PenStyle.DashLine)
        self._axis_pen = QPen(QColor(t.border_primary), 1.0)
        self._border_pen = QPen(QColor(t.border_primary), 1.0)
        self._hi_pen = QPen(QColor(t.border_accent), 1.6)
        self._lo_pen = QPen(QColor(t.border_shadow), 1.6)
        self._rivet_brush = QColor(t.border_accent)
        self._rivet_pen = QPen(QColor("#0a0705"), 0.8)
        self._guide_pen = QPen(QColor(t.border_accent), 1.0, Qt.PenStyle.DotLine)
        self._xp_line_pen = QPen(self._xp_color, 2.0)
        self._xp_line_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        self._xp_line_pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        self._cash_line_pen = QPen(self._cash_color, 2.0)
        self._cash_line_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        self._cash_line_pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        self._marker_outline_pen = QPen(self._bg_color, 1.0)
        self._single_outline_pen = QPen(self._bg_color, 1.5)
        self._hover_outline_pen = QPen(self._text_primary_color, 1.5)
        self._tip_bg_color = QColor(t.bg_elevated)
        self._tip_bg_color.setAlpha(235)
        self._tip_border_pen = QPen(QColor(t.border_accent), 1.0)
        self._xp_fill_top = QColor(self._xp_color)
        self._xp_fill_top.setAlpha(46)
        self._xp_fill_bot = QColor(self._xp_color)
        self._xp_fill_bot.setAlpha(4)
        self._cash_fill_top = QColor(self._cash_color)
        self._cash_fill_top.setAlpha(34)
        self._cash_fill_bot = QColor(self._cash_color)
        self._cash_fill_bot.setAlpha(4)
        self._legend_metrics = QFontMetricsF(self._legend_font)

    @property
    def theme(self) -> ThemePalette:
        return self._theme

    @property
    def points(self) -> tuple[ChartPoint, ...]:
        return tuple(self._points)

    @property
    def hovered_index(self) -> Optional[int]:
        return self._hovered_index

    @property
    def hover_text(self) -> str:
        return self._hover_text

    def set_theme(self, theme: Union[str, ThemePalette]) -> None:
        self._theme = get_theme(theme)
        self._rebuild_theme_cache()
        self._cache_dirty = True
        self.update()

    def set_title(self, title: str) -> None:
        self._title = str(title)
        self._cache_dirty = True
        self.update()

    def set_series_visibility(
        self,
        *,
        show_xp: Optional[bool] = None,
        show_cash: Optional[bool] = None,
    ) -> None:
        if show_xp is not None:
            self._show_xp = bool(show_xp)
        if show_cash is not None:
            self._show_cash = bool(show_cash)
        self._cache_dirty = True
        self.update()

    def clear(self) -> None:
        self._points.clear()
        self._hovered_index = None
        self._hover_text = ""
        self._cache_dirty = True
        self.update()

    def set_points(self, points: Sequence[ChartPoint]) -> None:
        self._points.clear()
        self._points.extend(points[-self._max_points :])
        if self._hovered_index is not None and self._hovered_index >= len(self._points):
            self._hovered_index = None
            self._hover_text = ""
        self._cache_dirty = True
        self.update()

    def append_point(self, point: ChartPoint) -> None:
        if self._points and point.elapsed_seconds < self._points[-1].elapsed_seconds:
            # Async loot events carry earlier capture timestamps; keep timeline monotonic.
            items = list(self._points)
            inserted = False
            for idx, existing in enumerate(items):
                if point.elapsed_seconds < existing.elapsed_seconds:
                    items.insert(idx, point)
                    inserted = True
                    break
                if point.elapsed_seconds == existing.elapsed_seconds:
                    items[idx] = point
                    inserted = True
                    break
            if not inserted:
                items.append(point)
            self._points = deque(items, maxlen=self._points.maxlen)
        else:
            self._points.append(point)
        self._cache_dirty = True
        if self.isVisible():
            self.update()

    def resizeEvent(self, event: QResizeEvent) -> None:
        self._cache_dirty = True
        super().resizeEvent(event)

    def set_samples(
        self,
        samples: Sequence[SampleRecord],
        *,
        use_rolling: Optional[bool] = None,
    ) -> None:
        rolling = self._use_rolling if use_rolling is None else bool(use_rolling)
        points = [
            ChartPoint(
                elapsed_seconds=float(sample.active_seconds),
                xp_per_hour=float(
                    sample.rolling_xp_per_hour if rolling else sample.session_xp_per_hour
                ),
                cash_per_hour=float(
                    sample.rolling_cash_per_hour
                    if rolling
                    else sample.session_cash_per_hour
                ),
                timestamp=float(sample.timestamp),
            )
            for sample in samples
        ]
        self.set_points(points)

    def _plot_rect(self) -> QRectF:
        left = 68.0
        right = 68.0
        top = 40.0
        bottom = 34.0
        width = max(10.0, float(self.width()) - left - right)
        height = max(10.0, float(self.height()) - top - bottom)
        return QRectF(left, top, width, height)

    def _x_bounds(self) -> tuple[float, float]:
        if not self._points:
            return (0.0, 60.0)
        first = self._points[0].elapsed_seconds
        x_min = x_max = first
        for p in self._points:
            val = p.elapsed_seconds
            if val < x_min:
                x_min = val
            elif val > x_max:
                x_max = val
        if x_max <= x_min:
            return (x_min, x_min + 60.0)
        return (x_min, x_max)

    def _point_x_fast(
        self,
        elapsed: float,
        x_min: float,
        inv_span: float,
        plot_left: float,
        plot_w: float,
        count: int,
        plot_center_x: float,
    ) -> float:
        if count <= 1:
            return plot_center_x
        ratio = (elapsed - x_min) * inv_span
        if ratio < 0.0:
            ratio = 0.0
        elif ratio > 1.0:
            ratio = 1.0
        return plot_left + ratio * plot_w

    def _point_x(self, index: int, plot: QRectF) -> float:
        count = len(self._points)
        if count <= 1:
            return plot.center().x()
        x_min, x_max = self._x_bounds()
        inv_span = 1.0 / max(1e-6, x_max - x_min)
        return self._point_x_fast(
            self._points[index].elapsed_seconds,
            x_min,
            inv_span,
            plot.left(),
            plot.width(),
            count,
            plot.center().x(),
        )

    def _point_y(self, value: float, ceiling: float, plot: QRectF) -> float:
        ratio = value / max(1e-6, ceiling)
        if ratio < 0.0:
            ratio = 0.0
        elif ratio > 1.0:
            ratio = 1.0
        return plot.bottom() - ratio * plot.height()

    def _format_hover_text(self, pt: ChartPoint) -> str:
        t_str = format_elapsed_short(pt.elapsed_seconds)
        xp_str = format_rate_compact(pt.xp_per_hour)
        cash_str = format_rate_compact(pt.cash_per_hour, prefix="$")
        return f"{t_str}  |  EXP/hr: {xp_str}  |  $/hr: {cash_str}"

    def inspect_at_x(self, x: float) -> Optional[ChartPoint]:
        count = len(self._points)
        if count == 0:
            self._hovered_index = None
            self._hover_text = ""
            return None
        plot = self._plot_rect()
        if x < plot.left() - 12.0 or x > plot.right() + 12.0:
            self._hovered_index = None
            self._hover_text = ""
            return None

        x_min, x_max = self._x_bounds()
        inv_span = 1.0 / max(1e-6, x_max - x_min)
        plot_left = plot.left()
        plot_w = plot.width()
        center_x = plot.center().x()

        best_idx = 0
        best_dist = float("inf")
        for idx, pt in enumerate(self._points):
            px = self._point_x_fast(
                pt.elapsed_seconds, x_min, inv_span, plot_left, plot_w, count, center_x
            )
            dist = abs(px - x)
            if dist < best_dist:
                best_dist = dist
                best_idx = idx
        self._hovered_index = best_idx
        pt = self._points[best_idx]
        self._hover_text = self._format_hover_text(pt)
        return pt

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        pos = event.position()
        prev_idx = self._hovered_index
        self.inspect_at_x(pos.x())
        if self._hovered_index != prev_idx:
            self._cache_dirty = True
            self.update()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event: QEvent) -> None:
        if self._hovered_index is not None:
            self._hovered_index = None
            self._hover_text = ""
            self._cache_dirty = True
            self.update()
        super().leaveEvent(event)

    def paintEvent(self, event: QPaintEvent) -> None:
        if (
            self._cache_dirty
            or self._cached_pixmap is None
            or self._cached_pixmap.size() != self.size()
        ):
            pix = QPixmap(self.size())
            pix.fill(Qt.GlobalColor.transparent)
            p = QPainter(pix)
            p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            try:
                self._paint_into(p)
            finally:
                p.end()
            self._cached_pixmap = pix
            self._cache_dirty = False

        painter = QPainter(self)
        try:
            painter.drawPixmap(0, 0, self._cached_pixmap)
        finally:
            painter.end()

    def _paint_into(self, painter: QPainter) -> None:
        self._paint_frame(painter)
        plot = self._plot_rect()
        self._paint_header(painter, plot)

        if not self._points:
            self._paint_grid_and_axes(painter, plot, 10_000.0, 1_000.0, 0.0, 60.0)
            self._paint_empty_state(painter, plot)
            return

        xp_max = 0.0
        cash_max = 0.0
        first_x = self._points[0].elapsed_seconds
        x_min = x_max = first_x
        for p in self._points:
            if p.xp_per_hour > xp_max:
                xp_max = p.xp_per_hour
            if p.cash_per_hour > cash_max:
                cash_max = p.cash_per_hour
            px = p.elapsed_seconds
            if px < x_min:
                x_min = px
            elif px > x_max:
                x_max = px
        if x_max <= x_min:
            x_max = x_min + 60.0

        xp_ceil = _nice_ceiling(xp_max, minimum=10_000.0)
        cash_ceil = _nice_ceiling(cash_max, minimum=1_000.0)
        inv_span = 1.0 / max(1e-6, x_max - x_min)

        self._paint_grid_and_axes(painter, plot, xp_ceil, cash_ceil, x_min, x_max)

        if self._show_xp:
            self._paint_series(
                painter,
                plot,
                is_xp=True,
                ceiling=xp_ceil,
                x_min=x_min,
                inv_span=inv_span,
            )

        if self._show_cash:
            self._paint_series(
                painter,
                plot,
                is_xp=False,
                ceiling=cash_ceil,
                x_min=x_min,
                inv_span=inv_span,
            )

        if self._hovered_index is not None and 0 <= self._hovered_index < len(self._points):
            self._paint_hover(
                painter, plot, self._hovered_index, xp_ceil, cash_ceil, x_min, inv_span
            )

    def _paint_frame(self, painter: QPainter) -> None:
        rect = QRectF(0.5, 0.5, self.width() - 1.0, self.height() - 1.0)
        radius = float(self._theme.border_radius)

        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(self._bg_color)
        painter.drawRoundedRect(rect, radius, radius)

        header_rect = QRectF(1.0, 1.0, self.width() - 2.0, 30.0)
        painter.setBrush(self._header_bg_color)
        painter.drawRoundedRect(header_rect, radius, radius)

        if self._theme.id == THEME_DF_NATIVE:
            grit = get_df_grit_pixmap()
            if grit is not None:
                painter.drawTiledPixmap(rect, grit)
            painter.setPen(self._hi_pen)
            painter.drawLine(QPointF(1, 1), QPointF(self.width() - 2, 1))
            painter.drawLine(QPointF(1, 1), QPointF(1, self.height() - 2))
            painter.setPen(self._lo_pen)
            painter.drawLine(
                QPointF(self.width() - 1.5, 1),
                QPointF(self.width() - 1.5, self.height() - 1.5),
            )
            painter.drawLine(
                QPointF(1, self.height() - 1.5),
                QPointF(self.width() - 1.5, self.height() - 1.5),
            )
            inner_rect = rect.adjusted(2.0, 2.0, -2.0, -2.0)
            painter.setPen(self._border_pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRect(inner_rect)
            painter.setBrush(self._rivet_brush)
            painter.setPen(self._rivet_pen)
            for rx, ry in (
                (6.0, 6.0),
                (self.width() - 6.0, 6.0),
                (6.0, self.height() - 6.0),
                (self.width() - 6.0, self.height() - 6.0),
            ):
                painter.drawEllipse(QPointF(rx, ry), 2.1, 2.1)
        else:
            painter.setPen(self._border_pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(rect, radius, radius)

    def _paint_header(self, painter: QPainter, plot: QRectF) -> None:
        painter.setFont(self._title_font)
        painter.setPen(self._header_text_color)
        painter.drawText(
            QRectF(12.0, 4.0, self.width() * 0.5, 24.0),
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            self._title,
        )

        painter.setFont(self._legend_font)
        latest_xp = format_rate_compact(self._points[-1].xp_per_hour) if self._points else "--"
        latest_cash = (
            format_rate_compact(self._points[-1].cash_per_hour, prefix="$")
            if self._points
            else "--"
        )

        cursor_x = float(self.width()) - 14.0
        for visible, label, color in (
            (self._show_cash, f"$/hr {latest_cash}", self._cash_color),
            (self._show_xp, f"EXP/hr {latest_xp}", self._xp_color),
        ):
            if not visible:
                continue
            text_w = self._legend_metrics.horizontalAdvance(label)
            cursor_x -= text_w
            painter.setPen(self._text_primary_color)
            painter.drawText(
                QRectF(cursor_x, 4.0, text_w + 2.0, 24.0),
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                label,
            )
            cursor_x -= 14.0
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(color)
            painter.drawEllipse(QPointF(cursor_x + 4.0, 16.0), 4.0, 4.0)
            cursor_x -= 14.0

    def _paint_grid_and_axes(
        self,
        painter: QPainter,
        plot: QRectF,
        xp_ceil: float,
        cash_ceil: float,
        x_min: float,
        x_max: float,
    ) -> None:
        painter.setFont(self._axis_font)

        rows = 4
        for idx in range(rows + 1):
            frac = idx / rows
            y = plot.bottom() - frac * plot.height()
            painter.setPen(self._grid_pen)
            painter.drawLine(QPointF(plot.left(), y), QPointF(plot.right(), y))

            if self._show_xp:
                painter.setPen(self._xp_color)
                painter.drawText(
                    QRectF(6.0, y - 8.0, plot.left() - 12.0, 16.0),
                    Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight,
                    format_rate_compact(xp_ceil * frac),
                )
            if self._show_cash:
                painter.setPen(self._cash_color)
                painter.drawText(
                    QRectF(plot.right() + 6.0, y - 8.0, self.width() - plot.right() - 12.0, 16.0),
                    Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                    format_rate_compact(cash_ceil * frac, prefix="$"),
                )

        painter.setPen(self._axis_pen)
        painter.drawLine(QPointF(plot.left(), plot.top()), QPointF(plot.left(), plot.bottom()))
        painter.drawLine(QPointF(plot.left(), plot.bottom()), QPointF(plot.right(), plot.bottom()))

        painter.setPen(self._axis_color)
        cols = 4
        for idx in range(cols + 1):
            frac = idx / cols
            x = plot.left() + frac * plot.width()
            elapsed = x_min + frac * (x_max - x_min)
            painter.drawText(
                QRectF(x - 28.0, plot.bottom() + 6.0, 56.0, 18.0),
                Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop,
                format_elapsed_short(elapsed),
            )

    def _paint_empty_state(self, painter: QPainter, plot: QRectF) -> None:
        painter.setFont(self._empty_font)
        painter.setPen(self._text_muted_color)
        painter.drawText(
            plot,
            Qt.AlignmentFlag.AlignCenter,
            "No telemetry samples yet — enter Inner City to start tracking",
        )

    def _paint_series(
        self,
        painter: QPainter,
        plot: QRectF,
        *,
        is_xp: bool,
        ceiling: float,
        x_min: float,
        inv_span: float,
    ) -> None:
        count = len(self._points)
        if count == 0:
            return

        color = self._xp_color if is_xp else self._cash_color
        line_pen = self._xp_line_pen if is_xp else self._cash_line_pen
        fill_top = self._xp_fill_top if is_xp else self._cash_fill_top
        fill_bot = self._xp_fill_bot if is_xp else self._cash_fill_bot

        plot_left = plot.left()
        plot_bottom = plot.bottom()
        plot_w = plot.width()
        plot_h = plot.height()
        inv_ceil = 1.0 / max(1e-6, ceiling)

        if count == 1:
            p0 = self._points[0]
            val = p0.xp_per_hour if is_xp else p0.cash_per_hour
            ratio_y = 0.0 if val <= 0.0 else (1.0 if val >= ceiling else val * inv_ceil)
            pt = QPointF(plot.center().x(), plot_bottom - ratio_y * plot_h)
            glow = QColor(color)
            glow.setAlpha(70)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(glow)
            painter.drawEllipse(pt, 9.0, 9.0)
            painter.setBrush(color)
            painter.setPen(self._single_outline_pen)
            painter.drawEllipse(pt, 4.5, 4.5)
            return

        line_path = QPainterPath()
        draw_dots = count <= 40
        dot_coords: Optional[list[QPointF]] = [] if draw_dots else None
        first_x = 0.0
        last_x = 0.0
        step = 1 if count <= 180 else count // 180
        last_idx = count - 1

        for idx, p in enumerate(self._points):
            if step > 1 and idx != 0 and idx != last_idx and (idx % step) != 0:
                continue
            rx = (p.elapsed_seconds - x_min) * inv_span
            if rx < 0.0:
                rx = 0.0
            elif rx > 1.0:
                rx = 1.0
            px = plot_left + rx * plot_w
            val = p.xp_per_hour if is_xp else p.cash_per_hour
            ry = val * inv_ceil
            if ry < 0.0:
                ry = 0.0
            elif ry > 1.0:
                ry = 1.0
            py = plot_bottom - ry * plot_h
            if idx == 0:
                first_x = px
                line_path.moveTo(px, py)
            else:
                line_path.lineTo(px, py)
            last_x = px
            if dot_coords is not None:
                dot_coords.append(QPointF(px, py))

        area_path = QPainterPath(line_path)
        area_path.lineTo(last_x, plot_bottom)
        area_path.lineTo(first_x, plot_bottom)
        area_path.closeSubpath()

        grad = QLinearGradient(0.0, plot.top(), 0.0, plot_bottom)
        grad.setColorAt(0.0, fill_top)
        grad.setColorAt(1.0, fill_bot)

        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(grad)
        painter.drawPath(area_path)

        painter.setPen(line_pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(line_path)

        if dot_coords is not None:
            painter.setBrush(color)
            painter.setPen(self._marker_outline_pen)
            for pt in dot_coords:
                painter.drawEllipse(pt, 2.8, 2.8)

    def _paint_hover(
        self,
        painter: QPainter,
        plot: QRectF,
        index: int,
        xp_ceil: float,
        cash_ceil: float,
        x_min: float,
        inv_span: float,
    ) -> None:
        pt = self._points[index]
        x = self._point_x_fast(
            pt.elapsed_seconds,
            x_min,
            inv_span,
            plot.left(),
            plot.width(),
            len(self._points),
            plot.center().x(),
        )

        painter.setPen(self._guide_pen)
        painter.drawLine(QPointF(x, plot.top()), QPointF(x, plot.bottom()))

        if self._show_xp:
            y_xp = self._point_y(pt.xp_per_hour, xp_ceil, plot)
            painter.setBrush(self._xp_color)
            painter.setPen(self._hover_outline_pen)
            painter.drawEllipse(QPointF(x, y_xp), 4.5, 4.5)

        if self._show_cash:
            y_cash = self._point_y(pt.cash_per_hour, cash_ceil, plot)
            painter.setBrush(self._cash_color)
            painter.setPen(self._hover_outline_pen)
            painter.drawEllipse(QPointF(x, y_cash), 4.5, 4.5)

        painter.setFont(self._legend_font)
        text = self._hover_text or self._format_hover_text(pt)
        tip_w = self._legend_metrics.horizontalAdvance(text) + 18.0
        tip_h = 24.0

        tip_x = x + 10.0
        if tip_x + tip_w > plot.right():
            tip_x = x - tip_w - 10.0
        tip_x = max(plot.left() + 2.0, min(tip_x, plot.right() - tip_w - 2.0))
        tip_y = plot.top() + 6.0

        tip_rect = QRectF(tip_x, tip_y, tip_w, tip_h)
        painter.setBrush(self._tip_bg_color)
        painter.setPen(self._tip_border_pen)
        painter.drawRoundedRect(tip_rect, 4.0, 4.0)

        painter.setPen(self._text_primary_color)
        painter.drawText(tip_rect, Qt.AlignmentFlag.AlignCenter, text)


class PerfTimelineChart(QWidget):
    def __init__(
        self,
        parent: Optional[QWidget] = None,
        *,
        theme: Union[str, ThemePalette] = DEFAULT_THEME_ID,
    ) -> None:
        super().__init__(parent)
        self._theme = get_theme(theme)
        self._samples: list[PerfSample] = []
        self._spikes: list[SpikeEvent] = []
        self.setMinimumHeight(200)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

    def set_theme(self, theme: Union[str, ThemePalette]) -> None:
        self._theme = get_theme(theme)
        self.update()

    def set_data(
        self,
        samples: Sequence[PerfSample],
        spikes: Sequence[SpikeEvent],
    ) -> None:
        self._samples = list(samples)
        self._spikes = list(spikes)
        self.update()

    def paintEvent(self, _event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        w, h = float(self.width()), float(self.height())
        painter.fillRect(QRectF(0.0, 0.0, w, h), QColor(self._theme.bg_secondary))

        pad_l, pad_r, pad_t, pad_b = 46.0, 52.0, 26.0, 28.0
        plot = QRectF(pad_l, pad_t, max(10.0, w - pad_l - pad_r), max(10.0, h - pad_t - pad_b))

        grid_pen = QPen(QColor(self._theme.border_subtle), 1.0)
        painter.setPen(grid_pen)
        painter.drawRect(plot)
        for step in (0.25, 0.5, 0.75):
            y = plot.top() + plot.height() * step
            painter.drawLine(QPointF(plot.left(), y), QPointF(plot.right(), y))

        title_font = QFont("Segoe UI", 9, QFont.Weight.DemiBold)
        painter.setFont(title_font)
        painter.setPen(QColor(self._theme.accent_xp))
        painter.drawText(int(plot.left()), 17, "App CPU (%)")
        painter.setPen(QColor(self._theme.accent_cash))
        painter.drawText(int(plot.left() + 92), 17, "OCR Latency (ms)")
        painter.setBrush(QColor(self._theme.status_tracking))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawEllipse(QPointF(plot.left() + 216.0, 12.5), 4.0, 4.0)
        painter.setPen(QColor(self._theme.status_tracking))
        painter.drawText(int(plot.left() + 225), 17, "Not DF Companion")
        painter.setBrush(QColor(self._theme.accent_danger))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawEllipse(QPointF(plot.left() + 344.0, 12.5), 4.0, 4.0)
        painter.setPen(QColor(self._theme.accent_danger))
        painter.drawText(int(plot.left() + 353), 17, "App Spike")

        if not self._samples:
            painter.setPen(QColor(self._theme.text_muted))
            painter.drawText(plot, Qt.AlignmentFlag.AlignCenter, "Collecting performance telemetry...")
            return

        ordered = sorted(self._samples, key=lambda s: s.elapsed_seconds)
        t_min = ordered[0].elapsed_seconds
        t_max = ordered[-1].elapsed_seconds
        t_span = max(1.0, t_max - t_min)
        cpu_ceil = max(25.0, max(s.cpu_percent for s in ordered) * 1.15)
        ocr_ceil = max(200.0, max(s.ocr_ms for s in ordered) * 1.15)

        axis_font = QFont("Segoe UI", 8)
        painter.setFont(axis_font)
        painter.setPen(QColor(self._theme.text_muted))
        painter.drawText(4, int(plot.top() + 8), f"{cpu_ceil:.0f}%")
        painter.drawText(4, int(plot.bottom()), "0%")
        painter.drawText(int(plot.right() + 4), int(plot.top() + 8), f"{ocr_ceil:.0f}ms")
        painter.drawText(int(plot.right() + 4), int(plot.bottom()), "0ms")
        painter.drawText(int(plot.left()), int(h - 8), format_elapsed_short(t_min))
        painter.drawText(int(plot.right() - 42), int(h - 8), format_elapsed_short(t_max))

        def _x(elapsed: float) -> float:
            return plot.left() + ((elapsed - t_min) / t_span) * plot.width()

        cpu_path = QPainterPath()
        ocr_path = QPainterPath()
        for idx, sample in enumerate(ordered):
            x = _x(sample.elapsed_seconds)
            y_cpu = plot.bottom() - min(1.0, max(0.0, sample.cpu_percent / cpu_ceil)) * plot.height()
            y_ocr = plot.bottom() - min(1.0, max(0.0, sample.ocr_ms / ocr_ceil)) * plot.height()
            if idx == 0:
                cpu_path.moveTo(x, y_cpu)
                ocr_path.moveTo(x, y_ocr)
            else:
                cpu_path.lineTo(x, y_cpu)
                ocr_path.lineTo(x, y_ocr)

        painter.save()
        painter.setClipRect(plot)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(QColor(self._theme.accent_xp), 2.0))
        painter.drawPath(cpu_path)
        painter.setPen(QPen(QColor(self._theme.accent_cash), 1.6, Qt.PenStyle.DashLine))
        painter.drawPath(ocr_path)

        for spike in self._spikes:
            if spike.elapsed_seconds < t_min or spike.elapsed_seconds > t_max:
                continue
            sx = _x(spike.elapsed_seconds)
            color = QColor(
                self._theme.accent_danger
                if spike.verdict == VERDICT_APP_SPIKE
                else self._theme.status_tracking
            )
            painter.setPen(QPen(color, 1.2, Qt.PenStyle.DotLine))
            painter.drawLine(QPointF(sx, plot.top()), QPointF(sx, plot.bottom()))
            painter.setBrush(color)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawEllipse(QPointF(sx, plot.top() + 8.0), 4.0, 4.0)
        painter.restore()


class FlameChartWidget(QWidget):
    def __init__(
        self,
        parent: Optional[QWidget] = None,
        *,
        theme: Union[str, ThemePalette] = DEFAULT_THEME_ID,
    ) -> None:
        super().__init__(parent)
        self._theme = get_theme(theme)
        self._spans: list[SpanRecord] = []
        self._bars: list[tuple[QRectF, SpanRecord]] = []
        self._hovered_span: Optional[SpanRecord] = None
        self.setMinimumHeight(260)
        self.setMouseTracking(True)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

    def set_theme(self, theme: Union[str, ThemePalette]) -> None:
        self._theme = get_theme(theme)
        self.update()

    def set_spans(self, spans: Sequence[SpanRecord]) -> None:
        self._spans = list(spans)
        self._hovered_span = None
        self.update()

    def _category_color(self, category: str, status: str) -> QColor:
        if status == "ERROR":
            return QColor(self._theme.accent_danger)
        cat = category.lower()
        if cat == "ocr":
            return QColor("#d96b27")
        if cat == "capture":
            return QColor("#3f8fd6")
        if cat == "ui":
            return QColor("#39a96b")
        if cat == "db":
            return QColor("#9a6fd1")
        return QColor(self._theme.accent_cash)

    def _compute_depths(self, spans: Sequence[SpanRecord]) -> dict[str, int]:
        by_id = {s.span_id: s for s in spans}
        memo: dict[str, int] = {}

        def _depth(span: SpanRecord) -> int:
            if span.span_id in memo:
                return memo[span.span_id]
            if span.parent_span_id and span.parent_span_id in by_id:
                d = _depth(by_id[span.parent_span_id]) + 1
            else:
                d = 0
            memo[span.span_id] = d
            return d

        for s in spans:
            _depth(s)
        return memo

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        pos = event.position()
        hit: Optional[SpanRecord] = None
        for rect, span in self._bars:
            if rect.contains(pos):
                hit = span
                break
        if hit != self._hovered_span:
            self._hovered_span = hit
            self.update()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event: QEvent) -> None:
        if self._hovered_span is not None:
            self._hovered_span = None
            self.update()
        super().leaveEvent(event)

    def paintEvent(self, _event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        w, h = float(self.width()), float(self.height())
        painter.fillRect(QRectF(0.0, 0.0, w, h), QColor(self._theme.bg_secondary))

        pad_l, pad_r, pad_t, pad_b = 14.0, 14.0, 30.0, 28.0
        plot = QRectF(pad_l, pad_t, max(10.0, w - pad_l - pad_r), max(10.0, h - pad_t - pad_b))
        painter.setPen(QPen(QColor(self._theme.border_subtle), 1.0))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRect(plot)

        legend_font = QFont("Segoe UI", 8, QFont.Weight.DemiBold)
        painter.setFont(legend_font)
        lx = plot.left()
        for label, col in (
            ("OCR", QColor("#d96b27")),
            ("Capture", QColor("#3f8fd6")),
            ("UI", QColor("#39a96b")),
            ("DB", QColor("#9a6fd1")),
            ("Error", QColor(self._theme.accent_danger)),
        ):
            painter.setBrush(col)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawRect(QRectF(lx, 10.0, 10.0, 10.0))
            painter.setPen(QColor(self._theme.text_secondary))
            painter.drawText(int(lx + 14), 19, label)
            lx += 66.0

        self._bars = []
        if not self._spans:
            painter.setPen(QColor(self._theme.text_muted))
            painter.drawText(
                plot,
                Qt.AlignmentFlag.AlignCenter,
                "Waiting for trace spans (OCR / Capture / UI)...",
            )
            return

        t_min = min(s.start_ns for s in self._spans)
        t_max = max(s.end_ns for s in self._spans)
        span_ns = max(1_000_000, t_max - t_min)
        depths = self._compute_depths(self._spans)
        row_h = 26.0
        row_gap = 4.0

        painter.save()
        painter.setClipRect(plot)
        label_font = QFont("Consolas", 8)
        painter.setFont(label_font)
        fm = QFontMetricsF(label_font)

        for span in self._spans:
            depth = depths.get(span.span_id, 0)
            y = plot.top() + 8.0 + depth * (row_h + row_gap)
            if y > plot.bottom():
                continue
            x0 = plot.left() + ((span.start_ns - t_min) / span_ns) * plot.width()
            x1 = plot.left() + ((span.end_ns - t_min) / span_ns) * plot.width()
            bar_w = max(4.0, x1 - x0)
            rect = QRectF(x0, y, bar_w, row_h)
            self._bars.append((rect, span))

            color = self._category_color(span.category, span.status)
            painter.setBrush(color)
            border_color = (
                QColor("#ffffff")
                if span == self._hovered_span
                else QColor(self._theme.bg_primary)
            )
            painter.setPen(QPen(border_color, 1.5 if span == self._hovered_span else 0.8))
            painter.drawRoundedRect(rect, 3.0, 3.0)

            if bar_w >= 44.0:
                text = f"{span.name} ({span.duration_ms:.1f}ms)"
                elided = fm.elidedText(text, Qt.TextElideMode.ElideRight, bar_w - 8.0)
                painter.setPen(QColor("#0a0a0a"))
                painter.drawText(
                    rect.adjusted(4.0, 0.0, -4.0, 0.0),
                    Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                    elided,
                )
        painter.restore()

        painter.setFont(QFont("Segoe UI", 8))
        painter.setPen(QColor(self._theme.text_muted))
        total_ms = span_ns / 1_000_000.0
        painter.drawText(int(plot.left()), int(h - 8), "0.0 ms")
        painter.drawText(int(plot.right() - 72), int(h - 8), f"{total_ms:.1f} ms")

        if self._hovered_span is not None:
            hs = self._hovered_span
            tip = f"{hs.name} · {hs.duration_ms:.2f} ms · cat={hs.category} · thread={hs.thread_name}"
            tw = fm.horizontalAdvance(tip) + 20.0
            tip_rect = QRectF(
                max(plot.left() + 4.0, plot.right() - tw - 6.0),
                plot.bottom() - 28.0,
                tw,
                22.0,
            )
            painter.setBrush(QColor(self._theme.bg_primary))
            painter.setPen(QPen(QColor(self._theme.border_accent), 1.0))
            painter.drawRoundedRect(tip_rect, 3.0, 3.0)
            painter.setPen(QColor(self._theme.text_primary))
            painter.drawText(tip_rect, Qt.AlignmentFlag.AlignCenter, tip)


def _format_price_axis(value: float) -> str:
    return format_rate_compact(value, prefix="$")


class PriceHistoryChartWidget(QWidget):
    def __init__(
        self,
        *,
        theme: Union[str, ThemePalette] = DEFAULT_THEME_ID,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._theme: ThemePalette = get_theme(theme)
        self._item_name: str = ""
        self._range_label: str = "All"
        self._points: list[PriceHistoryPoint] = []
        self._scrap_value: int = 0
        self._hovered_index: Optional[int] = None
        self._title_font = QFont("Segoe UI", 9, QFont.Weight.Bold)
        self._legend_font = QFont("Consolas", 8, QFont.Weight.DemiBold)
        self._axis_font = QFont("Consolas", 8)
        self._empty_font = QFont("Segoe UI", 10, QFont.Weight.DemiBold)
        self.setMouseTracking(True)
        self.setMinimumSize(360, 240)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

    @property
    def points(self) -> tuple[PriceHistoryPoint, ...]:
        return tuple(self._points)

    @property
    def hovered_index(self) -> Optional[int]:
        return self._hovered_index

    def set_theme(self, theme: Union[str, ThemePalette]) -> None:
        self._theme = get_theme(theme)
        self.update()

    def set_data(
        self,
        item_name: str,
        points: Sequence[PriceHistoryPoint],
        *,
        scrap_value: int = 0,
        range_label: str = "All",
    ) -> None:
        self._item_name = str(item_name or "").strip()
        self._range_label = str(range_label or "All")
        valid_points = [
            p
            for p in points
            if math.isfinite(float(p.timestamp))
            and math.isfinite(float(p.min_price))
            and (p.avg_price is None or math.isfinite(float(p.avg_price)))
        ]
        self._points = sorted(valid_points, key=lambda p: p.timestamp)
        self._scrap_value = max(0, int(scrap_value))
        self._hovered_index = None
        self.update()

    def clear(self) -> None:
        self.set_data("", (), scrap_value=0, range_label=self._range_label)

    def _plot_rect(self) -> QRectF:
        return QRectF(72.0, 38.0, max(10.0, self.width() - 94.0), max(10.0, self.height() - 68.0))

    def _price_bounds(self) -> tuple[float, float]:
        values: list[float] = []
        for p in self._points:
            mp = float(p.min_price)
            if math.isfinite(mp):
                values.append(mp)
            if p.avg_price is not None:
                ap = float(p.avg_price)
                if math.isfinite(ap) and ap > 0:
                    values.append(ap)
        if self._scrap_value > 0:
            values.append(float(self._scrap_value))
        if not values:
            return 0.0, 1000.0
        lo = min(values)
        hi = max(values)
        if hi <= lo:
            pad = max(100.0, hi * 0.2)
            return max(0.0, lo - pad), hi + pad
        span = hi - lo
        padded_lo = max(0.0, lo - span * 0.12)
        padded_hi = hi + span * 0.14
        return padded_lo, padded_hi

    def _x_for_ts(self, ts: float, plot: QRectF, t_min: float, t_span: float) -> float:
        if t_span <= 0.0:
            return plot.left() + plot.width() * 0.5
        return plot.left() + ((ts - t_min) / t_span) * plot.width()

    def _y_for_price(self, price: float, plot: QRectF, p_min: float, p_max: float) -> float:
        span = max(1.0, p_max - p_min)
        ratio = (price - p_min) / span
        return plot.bottom() - ratio * plot.height()

    def _update_hover(self, pos: QPointF) -> None:
        if not self._points:
            self._hovered_index = None
            return
        plot = self._plot_rect()
        if not plot.contains(pos):
            if self._hovered_index is not None:
                self._hovered_index = None
                self.update()
            return
        t_min = self._points[0].timestamp
        t_max = self._points[-1].timestamp
        t_span = max(0.0, t_max - t_min)
        best_idx = 0
        best_dist = float("inf")
        for idx, pt in enumerate(self._points):
            px = self._x_for_ts(pt.timestamp, plot, t_min, t_span)
            dist = abs(px - pos.x())
            if dist < best_dist:
                best_dist = dist
                best_idx = idx
        if best_idx != self._hovered_index:
            self._hovered_index = best_idx
            self.update()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        self._update_hover(event.position())
        super().mouseMoveEvent(event)

    def leaveEvent(self, event: QEvent) -> None:
        if self._hovered_index is not None:
            self._hovered_index = None
            self.update()
        super().leaveEvent(event)

    def paintEvent(self, _event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        t = self._theme
        w = float(self.width())
        h = float(self.height())
        plot = self._plot_rect()

        painter.fillRect(self.rect(), QColor(t.chart_bg))
        painter.setPen(QPen(QColor(t.border_primary), 1.0))
        painter.drawRect(QRectF(0.5, 0.5, w - 1.0, h - 1.0))

        header_rect = QRectF(1.0, 1.0, w - 2.0, 28.0)
        painter.fillRect(header_rect, QColor(t.header_bg))
        painter.setFont(self._title_font)
        painter.setPen(QColor(t.header_text))
        title = (
            f"PRICE HISTORY  —  {self._item_name.upper()}  ({self._range_label})"
            if self._item_name
            else "PRICE HISTORY"
        )
        painter.drawText(
            QRectF(10.0, 1.0, max(100.0, w - 310.0), 28.0),
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            title,
        )

        # Draw legend dots with ellipses to avoid tofu glyphs across fonts.
        min_color = QColor(t.chart_cash_line)
        avg_color = QColor(t.chart_xp_line)
        scrap_color = QColor(t.accent_warning)
        legend_items: list[tuple[str, QColor]] = [("Min", min_color), ("Avg", avg_color)]
        if self._scrap_value > 0:
            legend_items.append(("Scrap", scrap_color))
        painter.setFont(self._legend_font)
        fm_leg = QFontMetricsF(self._legend_font)
        lx = w - 12.0
        for label, color in reversed(legend_items):
            tw = fm_leg.horizontalAdvance(label)
            lx -= tw
            painter.setPen(QColor(t.text_secondary))
            painter.drawText(QPointF(lx, 19.0), label)
            lx -= 12.0
            painter.setBrush(color)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawEllipse(QPointF(lx + 4.0, 15.0), 3.5, 3.5)
            lx -= 14.0

        painter.setBrush(Qt.BrushStyle.NoBrush)

        if not self._points:
            painter.setFont(self._empty_font)
            painter.setPen(QColor(t.text_muted))
            msg = (
                f"No price history recorded yet for {self._item_name}"
                if self._item_name
                else "Select an item or wait for price history sync"
            )
            painter.drawText(plot, Qt.AlignmentFlag.AlignCenter, msg)
            return

        p_min, p_max = self._price_bounds()
        t_min = self._points[0].timestamp
        t_max = self._points[-1].timestamp
        t_span = max(0.0, t_max - t_min)

        painter.setFont(self._axis_font)
        grid_pen = QPen(QColor(t.chart_grid), 1.0, Qt.PenStyle.DashLine)
        for i in range(5):
            frac = i / 4.0
            gy = plot.bottom() - frac * plot.height()
            painter.setPen(grid_pen)
            painter.drawLine(QPointF(plot.left(), gy), QPointF(plot.right(), gy))
            val = p_min + frac * (p_max - p_min)
            painter.setPen(QColor(t.chart_axis))
            painter.drawText(
                QRectF(4.0, gy - 8.0, plot.left() - 10.0, 16.0),
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight,
                _format_price_axis(val),
            )

        painter.setPen(QPen(QColor(t.border_primary), 1.0))
        painter.drawLine(QPointF(plot.left(), plot.top()), QPointF(plot.left(), plot.bottom()))
        painter.drawLine(QPointF(plot.left(), plot.bottom()), QPointF(plot.right(), plot.bottom()))

        x_labels = 4 if len(self._points) >= 4 else len(self._points)
        span_days = t_span / 86400.0
        ts_fmt = "%m/%d" if span_days >= 2.0 else "%m/%d %H:%M"
        if x_labels == 1:
            try:
                dt = datetime.fromtimestamp(t_min).strftime(ts_fmt)
            except (OSError, OverflowError, ValueError):
                dt = "--"
            painter.setPen(QColor(t.chart_axis))
            painter.drawText(
                QRectF(plot.center().x() - 48.0, plot.bottom() + 4.0, 96.0, 18.0),
                Qt.AlignmentFlag.AlignCenter,
                dt,
            )
        else:
            for i in range(x_labels):
                frac = i / (x_labels - 1)
                ts_val = t_min + frac * t_span
                lx_pos = plot.left() + frac * plot.width()
                try:
                    dt = datetime.fromtimestamp(ts_val).strftime(ts_fmt)
                except (OSError, OverflowError, ValueError):
                    dt = "--"
                painter.setPen(QColor(t.chart_axis))
                align = Qt.AlignmentFlag.AlignCenter
                rect_x = lx_pos - 46.0
                if i == 0:
                    align = Qt.AlignmentFlag.AlignLeft
                    rect_x = plot.left()
                elif i == x_labels - 1:
                    align = Qt.AlignmentFlag.AlignRight
                    rect_x = plot.right() - 92.0
                painter.drawText(
                    QRectF(rect_x, plot.bottom() + 4.0, 92.0, 18.0),
                    align | Qt.AlignmentFlag.AlignVCenter,
                    dt,
                )

        painter.save()
        painter.setClipRect(plot)

        if self._scrap_value > 0:
            sy = self._y_for_price(float(self._scrap_value), plot, p_min, p_max)
            scrap_pen = QPen(scrap_color, 1.3, Qt.PenStyle.DashDotLine)
            painter.setPen(scrap_pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawLine(QPointF(plot.left(), sy), QPointF(plot.right(), sy))
            badge_text = f"SCRAP ${self._scrap_value:,}"
            fm_ax = QFontMetricsF(self._axis_font)
            bw = fm_ax.horizontalAdvance(badge_text) + 10.0
            by = max(plot.top() + 2.0, sy - 18.0)
            badge_rect = QRectF(plot.right() - bw - 4.0, by, bw, 15.0)
            bg_badge = QColor(t.bg_elevated)
            bg_badge.setAlpha(220)
            painter.setBrush(bg_badge)
            painter.setPen(QPen(scrap_color, 0.8))
            painter.drawRoundedRect(badge_rect, 2.0, 2.0)
            painter.setPen(scrap_color)
            painter.drawText(badge_rect, Qt.AlignmentFlag.AlignCenter, badge_text)

        min_pts = [
            QPointF(
                self._x_for_ts(p.timestamp, plot, t_min, t_span),
                self._y_for_price(float(p.min_price), plot, p_min, p_max),
            )
            for p in self._points
        ]
        avg_pts = [
            QPointF(
                self._x_for_ts(p.timestamp, plot, t_min, t_span),
                self._y_for_price(float(p.avg_price), plot, p_min, p_max),
            )
            for p in self._points
            if p.avg_price is not None and p.avg_price > 0
        ]

        if len(min_pts) >= 2:
            fill_path = QPainterPath()
            fill_path.moveTo(min_pts[0].x(), plot.bottom())
            for pt in min_pts:
                fill_path.lineTo(pt)
            fill_path.lineTo(min_pts[-1].x(), plot.bottom())
            fill_path.closeSubpath()
            grad = QLinearGradient(0.0, plot.top(), 0.0, plot.bottom())
            top_c = QColor(min_color)
            top_c.setAlpha(48)
            bot_c = QColor(min_color)
            bot_c.setAlpha(4)
            grad.setColorAt(0.0, top_c)
            grad.setColorAt(1.0, bot_c)
            painter.fillPath(fill_path, grad)

            painter.setBrush(Qt.BrushStyle.NoBrush)
            min_pen = QPen(min_color, 2.0)
            min_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            min_pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            painter.setPen(min_pen)
            min_path = QPainterPath()
            min_path.moveTo(min_pts[0])
            for pt in min_pts[1:]:
                min_path.lineTo(pt)
            painter.drawPath(min_path)
        elif len(min_pts) == 1:
            painter.setBrush(min_color)
            painter.setPen(QPen(QColor(t.chart_bg), 1.5))
            painter.drawEllipse(min_pts[0], 4.5, 4.5)

        if len(avg_pts) >= 2:
            painter.setBrush(Qt.BrushStyle.NoBrush)
            avg_pen = QPen(avg_color, 1.6, Qt.PenStyle.DashLine)
            avg_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            avg_pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            painter.setPen(avg_pen)
            avg_path = QPainterPath()
            avg_path.moveTo(avg_pts[0])
            for pt in avg_pts[1:]:
                avg_path.lineTo(pt)
            painter.drawPath(avg_path)
        elif len(avg_pts) == 1:
            painter.setBrush(avg_color)
            painter.setPen(QPen(QColor(t.chart_bg), 1.5))
            painter.drawEllipse(avg_pts[0], 4.0, 4.0)

        painter.setBrush(Qt.BrushStyle.NoBrush)
        if self._hovered_index is not None and 0 <= self._hovered_index < len(self._points):
            hp = self._points[self._hovered_index]
            hx = min_pts[self._hovered_index].x()
            hy = min_pts[self._hovered_index].y()
            painter.setPen(QPen(QColor(t.border_accent), 1.0, Qt.PenStyle.DotLine))
            painter.drawLine(QPointF(hx, plot.top()), QPointF(hx, plot.bottom()))

            painter.setBrush(min_color)
            painter.setPen(QPen(QColor(t.text_primary), 1.5))
            painter.drawEllipse(QPointF(hx, hy), 4.5, 4.5)

            try:
                dt_full = datetime.fromtimestamp(hp.timestamp).strftime("%Y-%m-%d %H:%M")
            except (OSError, OverflowError, ValueError):
                dt_full = "--"
            avg_str = f"${hp.avg_price:,}" if hp.avg_price is not None and hp.avg_price > 0 else "--"
            parts = [
                dt_full,
                f"Min: ${hp.min_price:,}",
                f"Avg: {avg_str}",
                f"Listings: {hp.sample_count}",
            ]
            if self._scrap_value > 0:
                pct = ((hp.min_price - self._scrap_value) / self._scrap_value) * 100.0
                parts.append(f"vs Scrap: {pct:+.1f}%")
            tip_text = "  |  ".join(parts)
            fm_tip = QFontMetricsF(self._axis_font)
            tw = fm_tip.horizontalAdvance(tip_text) + 18.0
            tx = min(max(plot.left() + 6.0, hx - tw * 0.5), plot.right() - tw - 6.0)
            ty = plot.top() + 8.0
            tip_rect = QRectF(tx, ty, tw, 24.0)
            tip_bg = QColor(t.bg_elevated)
            tip_bg.setAlpha(238)
            painter.setBrush(tip_bg)
            painter.setPen(QPen(QColor(t.border_accent), 1.0))
            painter.drawRoundedRect(tip_rect, 3.0, 3.0)
            painter.setPen(QColor(t.text_primary))
            painter.drawText(tip_rect, Qt.AlignmentFlag.AlignCenter, tip_text)

        painter.restore()
