"""Cairo-drawn widgets in a terminal-monitor style: line charts, dot graphs and block meters."""
from __future__ import annotations

import math
import time
from dataclasses import dataclass, field
from typing import Callable

from gi.repository import Gdk, Gtk, Pango, PangoCairo

from . import themes
from .themes import rgb

# Checked for colour-blind separation and contrast on dark and light backgrounds.
SERIES_COLORS = {True: ("#338ced", "#e76624", "#00a888"), False: ("#257de0", "#d95a1a", "#008f73")}
KIND_GRADIENTS = {"percent": "load", "temperature": "temperature", "rate": "down", "ms": "down", "loss": "load", "power": "available"}
DOT = 4
Point = tuple[float, float, float, float]


def series_color(index: int) -> tuple[float, float, float]:
    return rgb(SERIES_COLORS[themes.current.dark][index])


def gradient(name: str, position: float) -> tuple[float, float, float]:
    low, middle, high = (rgb(color) for color in getattr(themes.current, name))
    position = max(0.0, min(1.0, position)) * 2
    start, end, part = (low, middle, position) if position < 1 else (middle, high, position - 1)
    return tuple(a + (b - a) * part for a, b in zip(start, end))


def value_at(points: list[tuple[float, float]], stamp: float, cursor: int, max_gap: float) -> tuple[float | None, int]:
    """Interpolate between samples. `cursor` only moves forward, so a whole graph is one pass."""
    while cursor + 1 < len(points) and points[cursor + 1][0] < stamp:
        cursor += 1
    if not points or stamp < points[0][0] or stamp > points[-1][0] + 1:
        return None, cursor
    if cursor + 1 >= len(points):
        return points[-1][1], cursor
    (start, first), (end, second) = points[cursor], points[cursor + 1]
    if end - start > max_gap:
        return None, cursor
    return first + (second - first) * max(0.0, (stamp - start) / (end - start)), cursor


def draw_dots(context, points: list[tuple[float, float]], start: float, end: float, low: float, high: float,
              area: tuple[float, float, float, float], colors: str, inverted: bool = False, max_gap: float = 15) -> None:
    """Fill the area below the curve with small dots, coloured by height like a terminal graph."""
    left, top, width, height = area
    columns, rows = int(width // DOT), int(height // DOT)
    if columns < 2 or rows < 1 or high <= low:
        return
    levels: list[list[int]] = [[] for _ in range(rows)]
    cursor = 0
    for column in range(columns):
        value, cursor = value_at(points, start + (end - start) * (column + 1) / columns, cursor, max_gap)
        if value is None:
            continue
        # Always at least one row, so a quiet system shows a baseline instead of nothing.
        filled = max(1, round(rows * min(1.0, max(0.0, (value - low) / (high - low)))))
        for row in range(filled):
            levels[row].append(column)
    for row, filled in enumerate(levels):
        if not filled:
            break
        y = top + row * DOT if inverted else top + height - (row + 1) * DOT
        for column in filled:
            context.rectangle(left + column * DOT, y + 0.75, DOT - 1.25, DOT - 1.25)
        context.set_source_rgb(*gradient(colors, row / max(1, rows - 1)))
        context.fill()


def nice_ceiling(value: float) -> float:
    if value <= 0:
        return 1.0
    magnitude = 10 ** math.floor(math.log10(value))
    for step in (1, 1.2, 2, 4, 6, 8, 10):  # quarters of these are short numbers
        if value <= step * magnitude * 1.0001:
            return step * magnitude
    return 10 * magnitude


def y_range(kind: str, points: list[Point]) -> tuple[float, float]:
    if kind == "percent":
        return 0.0, 100.0
    if kind == "rate":
        # An idle network should look idle, not like a mountain range of tiny packets.
        return 0.0, nice_ceiling(max([point[3] for point in points] + [100_000.0]))
    floors = {"ms": 40.0, "loss": 10.0, "power": 20.0}
    if kind in floors:
        return 0.0, nice_ceiling(max([point[3] for point in points] + [floors[kind]]))
    if not points:
        return 20.0, 100.0
    low = math.floor((min(point[2] for point in points) - 2) / 10) * 10
    high = math.ceil((max(point[3] for point in points) + 2) / 10) * 10
    while high - low < 40:
        high += 10
        if high - low < 40:
            low -= 10
    # Four equal steps must land on whole numbers.
    return float(low), float(low + math.ceil((high - low) / 20) * 20)


def split_on_gaps(points: list[Point], max_gap: float) -> list[list[Point]]:
    """Missing data (computer off) is shown as a gap, never as a straight line."""
    runs: list[list[Point]] = []
    for point in points:
        if runs and point[0] - runs[-1][-1][0] <= max_gap:
            runs[-1].append(point)
        else:
            runs.append([point])
    return runs


@dataclass
class Series:
    metric: str
    label: str
    color: int
    points: list[Point] = field(default_factory=list)


class DrawnWidget(Gtk.DrawingArea):
    def __init__(self, width: int, height: int) -> None:
        super().__init__(content_width=width, content_height=height)
        self.add_css_class("mono")
        self.set_draw_func(lambda _area, context, w, h: self.draw(context, w, h))

    def draw(self, context, width: int, height: int) -> None:
        raise NotImplementedError

    def ink(self, alpha: float = 1.0) -> tuple[float, float, float, float]:
        color = self.get_color()
        return color.red, color.green, color.blue, alpha

    def text(self, context, text: str, x: float, y: float, *, size: float = 9, alpha: float = 0.65,
             align: float = 0.0, bold: bool = False) -> tuple[int, int]:
        """Draw text with `align` 0 = left, 0.5 = centred, 1 = right of x. Returns its size."""
        layout = self.layout(text, size, bold)
        width, height = layout.get_pixel_size()
        context.set_source_rgba(*self.ink(alpha))
        context.move_to(x - width * align, y)
        PangoCairo.show_layout(context, layout)
        return width, height

    def layout(self, text: str, size: float, bold: bool = False) -> Pango.Layout:
        layout = self.create_pango_layout(text)
        font = self.get_pango_context().get_font_description().copy()
        font.set_size(int(size * Pango.SCALE))
        if bold:
            font.set_weight(Pango.Weight.BOLD)
        layout.set_font_description(font)
        return layout


def rounded_rectangle(context, x: float, y: float, width: float, height: float, radius: float) -> None:
    radius = min(radius, width / 2, height / 2)
    context.new_sub_path()
    context.arc(x + width - radius, y + radius, radius, -math.pi / 2, 0)
    context.arc(x + width - radius, y + height - radius, radius, 0, math.pi / 2)
    context.arc(x + radius, y + height - radius, radius, math.pi / 2, math.pi)
    context.arc(x + radius, y + radius, radius, math.pi, 1.5 * math.pi)
    context.close_path()


class LineChart(DrawnWidget):
    TOP, RIGHT, BOTTOM = 10, 12, 24

    def __init__(self, kind: str, formatter: Callable[[float], str], translate: Callable[[str], str]) -> None:
        super().__init__(320, 190)
        self.kind = kind
        self.format = formatter
        self._ = translate
        self.series: list[Series] = []
        self.start, self.end, self.max_gap, self.live = 0.0, 1.0, 10.0, True
        self._pointer: float | None = None
        self.set_hexpand(True)
        motion = Gtk.EventControllerMotion()
        motion.connect("motion", self._on_motion)
        motion.connect("leave", self._on_leave)
        self.add_controller(motion)
        self.on_select: Callable[[float], None] | None = None
        self._plot = (0.0, 1.0)
        click = Gtk.GestureClick()
        click.connect("released", self._on_click)
        self.add_controller(click)
        self.set_cursor(Gdk.Cursor.new_from_name("pointer"))

    def update(self, series: list[Series], start: float, end: float, max_gap: float, live: bool) -> None:
        self.series, self.start, self.end, self.max_gap, self.live = series, start, end, max_gap, live
        self.queue_draw()

    def _on_motion(self, _controller, x: float, _y: float) -> None:
        self._pointer = x
        self.queue_draw()

    def _on_click(self, _gesture, _count: int, x: float, _y: float) -> None:
        left, width = self._plot
        position = (x - left) / width
        if self.on_select and 0 <= position <= 1:
            self.on_select(self.start + (self.end - self.start) * position)

    def _on_leave(self, *_args) -> None:
        self._pointer = None
        self.queue_draw()

    def _time_label(self, stamp: float, precise: bool = False) -> str:
        span = self.end - self.start
        if self.live and not precise:
            seconds = round(self.end - stamp)
            return self._("now") if seconds < 1 else f"−{seconds // 60}:{seconds % 60:02d}"
        pattern = "%H:%M:%S" if self.live else "%H:%M" if span <= 90000 else "%a %-d %b %H:%M" if precise else "%-d %b"
        return time.strftime(pattern, time.localtime(stamp))

    def draw(self, context, width: int, height: int) -> None:
        points = [point for series in self.series for point in series.points]
        low, high = y_range(self.kind, points)
        ticks = [low + (high - low) * index / 4 for index in range(5)]
        labels = [self.format(tick) for tick in ticks]
        left = max(self.layout(label, 8).get_pixel_size()[0] for label in labels) + 10
        right, bottom = width - self.RIGHT, height - self.BOTTOM
        plot_width, plot_height = right - left, bottom - self.TOP
        if plot_width <= 20 or plot_height <= 20:
            return

        self._plot = (left, plot_width)

        def to_x(stamp: float) -> float:
            return left + plot_width * (stamp - self.start) / (self.end - self.start)

        def to_y(value: float) -> float:
            return bottom - plot_height * (min(high, max(low, value)) - low) / (high - low)

        context.set_line_width(1)
        for tick, label in zip(ticks, labels):
            y = round(to_y(tick)) + 0.5
            context.set_source_rgba(*self.ink(0.22 if tick == low else 0.09))
            context.move_to(left, y)
            context.line_to(right, y)
            context.stroke()
            self.text(context, label, left - 8, y - 7, size=8, align=1)
        count = 5 if plot_width > 420 else 3
        for index in range(count):
            position = index / (count - 1)
            stamp = self.start + (self.end - self.start) * position
            self.text(context, self._time_label(stamp), left + plot_width * position, bottom + 7, size=8, align=position)

        if not points:
            self.text(context, self._("Collecting data…"), left + plot_width / 2, self.TOP + plot_height / 2 - 10, size=10, align=0.5)
            return

        context.save()
        context.rectangle(left, self.TOP - 2, plot_width, plot_height + 3)
        context.clip()
        if self.live and len(self.series) == 1:
            draw_dots(context, [(point[0], point[1]) for point in points], self.start, self.end, low, high,
                      (left, self.TOP, plot_width, plot_height), KIND_GRADIENTS[self.kind])
        for series in self.series if not (self.live and len(self.series) == 1) else ():
            color = series_color(series.color)
            for run in split_on_gaps(series.points, self.max_gap):
                self._draw_run(context, run, color, to_x, to_y)
        context.restore()
        if self._pointer is not None and left <= self._pointer <= right:
            self._draw_hover(context, width, left, bottom, to_x, to_y)

    def _draw_run(self, context, run: list[Point], color, to_x, to_y) -> None:
        if not self.live and len(run) > 1:
            # Band between the lowest and highest value inside each averaged point.
            for index, (stamp, _avg, _low, top) in enumerate(run):
                (context.line_to if index else context.move_to)(to_x(stamp), to_y(top))
            for stamp, _avg, floor, _high in reversed(run):
                context.line_to(to_x(stamp), to_y(floor))
            context.close_path()
            context.set_source_rgba(*color, 0.16)
            context.fill()
        if len(run) == 1:
            context.arc(to_x(run[0][0]), to_y(run[0][1]), 2, 0, 2 * math.pi)
            context.set_source_rgb(*color)
            context.fill()
            return
        for index, point in enumerate(run):
            (context.line_to if index else context.move_to)(to_x(point[0]), to_y(point[1]))
        context.set_source_rgb(*color)
        context.set_line_width(2)
        context.set_line_join(1)
        context.set_line_cap(1)
        context.stroke()

    def _draw_hover(self, context, width: int, left: float, bottom: float, to_x, to_y) -> None:
        nearest: list[tuple[Series, Point]] = []
        for series in self.series:
            if series.points:
                point = min(series.points, key=lambda item: abs(to_x(item[0]) - self._pointer))
                if abs(to_x(point[0]) - self._pointer) < 24:
                    nearest.append((series, point))
        if not nearest:
            return
        stamp = nearest[0][1][0]
        x = to_x(stamp)
        context.set_source_rgba(*self.ink(0.35))
        context.set_line_width(1)
        context.move_to(round(x) + 0.5, self.TOP)
        context.line_to(round(x) + 0.5, bottom)
        context.stroke()
        for series, point in nearest:
            context.arc(x, to_y(point[1]), 4, 0, 2 * math.pi)
            context.set_source_rgb(*series_color(series.color))
            context.fill()

        rows = []
        for series, point in nearest:
            value = self.format(point[1])
            if not self.live and point[3] - point[2] > 0.5:
                value += f"  ({self.format(point[2])} – {self.format(point[3])})"
            rows.append((series, f"{series.label}: {value}"))
        sizes = [self.layout(text, 9).get_pixel_size()[0] + 16 for _series, text in rows]
        heading = self._time_label(stamp, precise=True)
        box_width = max([*sizes, self.layout(heading, 8).get_pixel_size()[0]]) + 20
        box_height = 24 + 18 * len(rows) + 6
        box_x = x + 12 if x + 12 + box_width < width else max(left, x - 12 - box_width)
        rounded_rectangle(context, box_x, self.TOP + 2, box_width, box_height, 8)
        context.set_source_rgba(*rgb(themes.blend(themes.current.background, themes.current.foreground, 0.05)), 0.97)
        context.fill_preserve()
        context.set_source_rgba(*self.ink(0.2))
        context.stroke()
        self.text(context, heading, box_x + 10, self.TOP + 8, size=8)
        for index, (series, text) in enumerate(rows):
            y = self.TOP + 26 + index * 18
            rounded_rectangle(context, box_x + 10, y + 4, 9, 9, 3)
            context.set_source_rgb(*series_color(series.color))
            context.fill()
            self.text(context, text, box_x + 26, y, size=9, alpha=0.95)


class DotGraph(DrawnWidget):
    """Scrolling history without axes, newest value at the right edge."""

    def __init__(self, colors: str, kind: str, height: int, inverted: bool = False, seconds_per_dot: float = 1.0) -> None:
        super().__init__(160, height)
        self.colors, self.kind, self.inverted, self.seconds_per_dot = colors, kind, inverted, seconds_per_dot
        self.points: list[tuple[float, float]] = []
        self.ceiling: float | None = None
        self.set_hexpand(True)

    def update(self, points: list[tuple[float, float]], ceiling: float | None = None) -> None:
        self.points, self.ceiling = points, ceiling
        self.queue_draw()

    def draw(self, context, width: int, height: int) -> None:
        rows = max(1, height // DOT)
        context.set_source_rgba(*self.ink(0.05))
        for column in range(0, width // DOT, 2):
            for row in range(0, rows, 2):
                context.rectangle(column * DOT, height - (row + 1) * DOT + 1, 1.5, 1.5)
        context.fill()
        if not self.points:
            return
        end = self.points[-1][0]
        start = end - (width // DOT) * self.seconds_per_dot
        visible = [point for point in self.points if point[0] >= start - 15]
        low, high = y_range(self.kind, [(stamp, value, value, value) for stamp, value in visible])
        draw_dots(context, visible, start, end, low, self.ceiling or high, (0, 0, width, height), self.colors, self.inverted)


def draw_blocks(context, x: float, y: float, width: float, height: float, fraction: float, colors: str, track) -> None:
    block, gap = 5, 2
    count = max(1, int((width + gap) // (block + gap)))
    filled = round(count * max(0.0, min(1.0, fraction)))
    if fraction > 0.005:
        filled = max(1, filled)
    for index in range(count):
        context.rectangle(x + index * (block + gap), y, block, height)
        if index < filled:
            context.set_source_rgb(*gradient(colors, index / max(1, count - 1)))
        else:
            context.set_source_rgba(*track)
        context.fill()


class BlockMeter(DrawnWidget):
    def __init__(self, colors: str, width: int = 90) -> None:
        super().__init__(width, 9)
        self.colors, self.fraction = colors, 0.0
        self.set_hexpand(True)
        self.set_valign(Gtk.Align.CENTER)

    def update(self, fraction: float) -> None:
        self.fraction = fraction
        self.queue_draw()

    def draw(self, context, width: int, height: int) -> None:
        draw_blocks(context, 0, 0, width, height, self.fraction, self.colors, self.ink(0.10))


class CoreGrid(DrawnWidget):
    """Every processor core as a number, a small meter and a percentage."""

    ROW = 18

    def __init__(self) -> None:
        super().__init__(250, self.ROW)
        self.values: list[float] = []

    def update(self, values: list[float]) -> None:
        if len(values) != len(self.values):
            self.set_content_height(self.ROW * -(-len(values) // self.columns(len(values))))
        self.values = values
        self.queue_draw()

    @staticmethod
    def columns(count: int) -> int:
        return 1 if count <= 4 else 2 if count <= 16 else 3 if count <= 36 else 4

    def draw(self, context, width: int, height: int) -> None:
        if not self.values:
            return
        columns = self.columns(len(self.values))
        rows = -(-len(self.values) // columns)
        cell = (width + 14) / columns
        name_width = self.layout("C00", 8).get_pixel_size()[0] + 6
        value_width = self.layout("100%", 8).get_pixel_size()[0] + 6
        for index, value in enumerate(self.values):
            x, y = (index // rows) * cell, (index % rows) * self.ROW
            right = x + cell - 14
            self.text(context, f"C{index}", x, y + 1, size=8)
            self.text(context, f"{value:.0f}%", right, y + 1, size=8, alpha=0.95, align=1)
            space = right - value_width - x - name_width
            if space > 8:
                draw_blocks(context, x + name_width, y + 5, space, 8, value / 100, "load", self.ink(0.10))
