"""Small building blocks shared by the pages."""
from __future__ import annotations

from gi.repository import Adw, Gtk, Pango

from .charts import BlockMeter

STATES = ("state-ok", "state-warning", "state-critical")


def box(vertical: bool = True, spacing: int = 12, **properties) -> Gtk.Box:
    orientation = Gtk.Orientation.VERTICAL if vertical else Gtk.Orientation.HORIZONTAL
    return Gtk.Box(orientation=orientation, spacing=spacing, **properties)


def label(text: str = "", *classes: str, **properties) -> Gtk.Label:
    widget = Gtk.Label(label=text, xalign=properties.pop("xalign", 0), **properties)
    for name in classes:
        widget.add_css_class(name)
    return widget


def describe(widget: Gtk.Widget, name: str, description: str | None = None) -> None:
    widget.update_property([Gtk.AccessibleProperty.LABEL], [name])
    if description is not None:
        widget.update_property([Gtk.AccessibleProperty.DESCRIPTION], [description])


def flow(minimum: int, maximum: int) -> Gtk.FlowBox:
    return Gtk.FlowBox(
        selection_mode=Gtk.SelectionMode.NONE, homogeneous=False, min_children_per_line=minimum,
        max_children_per_line=maximum, row_spacing=10, column_spacing=10, valign=Gtk.Align.START)


def add_to_flow(container: Gtk.FlowBox, child: Gtk.Widget) -> Gtk.FlowBoxChild:
    # Cards are not controls, so keep them out of the keyboard path.
    item = Gtk.FlowBoxChild(child=child, focusable=False)
    container.append(item)
    return item


def page(child: Gtk.Widget, width: int = 1700) -> Gtk.ScrolledWindow:
    clamp = Adw.Clamp(maximum_size=width, tightening_threshold=width - 200, child=child)
    for side in ("top", "bottom", "start", "end"):
        getattr(clamp, f"set_margin_{side}")(12)
    return Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER, vexpand=True, child=clamp)


class Frame(Gtk.Overlay):
    """A box with its title set into the border, like the panes of a terminal monitor."""

    def __init__(self, title: str, style: str, spacing: int = 8) -> None:
        super().__init__()
        self.body = box(spacing=spacing, margin_top=10)
        self.body.add_css_class("frame-box")
        self.body.add_css_class(style)
        self.set_child(self.body)
        self.title = label(title, "frame-title", style, halign=Gtk.Align.START, valign=Gtk.Align.START, margin_start=14)
        self.info = label("", "frame-info", halign=Gtk.Align.END, valign=Gtk.Align.START, margin_end=14, visible=False)
        self.add_overlay(self.title)
        self.add_overlay(self.info)
        describe(self, title)

    def set_info(self, text: str) -> None:
        self.info.set_text(text)
        self.info.set_visible(bool(text))

    def set_state(self, state: str) -> None:
        for widget in (self.body, self.title):
            for name in STATES:
                widget.remove_css_class(name)
            widget.add_css_class(state)


class MeterRow(Gtk.Box):
    """Name and value on one line with a block meter below."""

    def __init__(self, name: str, colors: str) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=3)
        self.name = name
        line = box(False, 8)
        line.append(label(name, "mono", "small", "dim", hexpand=True, ellipsize=Pango.EllipsizeMode.MIDDLE, width_chars=6))
        self.value = label("–", "mono", "small", xalign=1)
        line.append(self.value)
        self.append(line)
        self.meter = BlockMeter(colors)
        self.append(self.meter)

    def update(self, fraction: float, text: str) -> None:
        self.value.set_text(text)
        self.meter.update(fraction)
        describe(self, f"{self.name}: {text}")


def heat_fraction(value: float, limit: float | None = None) -> float:
    return (value - 20) / ((limit or 100.0) - 20)
