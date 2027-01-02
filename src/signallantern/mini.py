"""A small window with only the most important meters."""
from __future__ import annotations

from typing import TYPE_CHECKING

from gi.repository import Adw, Gtk

from . import formatting
from .charts import DotGraph
from .sensors import Reading
from .widgets import Frame, MeterRow, box, describe, heat_fraction, label

if TYPE_CHECKING:
    from .app import SignalLanternApplication


class MiniWindow(Adw.ApplicationWindow):
    def __init__(self, app: "SignalLanternApplication") -> None:
        super().__init__(application=app, title="Signal Lantern", default_width=270, resizable=False)
        self.app = app
        _ = app._
        self.add_css_class("mini")
        frame = Frame("signal lantern", "state-ok", 6)
        self.frame = frame
        for side in ("top", "bottom", "start", "end"):
            getattr(frame, f"set_margin_{side}")(8)
        buttons = box(False, 2, halign=Gtk.Align.END, valign=Gtk.Align.START, margin_end=10)
        buttons.add_css_class("frame-title")
        for icon, text, action in (("view-fullscreen-symbolic", _("Open the full window"), "app.show-window"),
                                   ("window-close-symbolic", _("Close window"), "app.close-window")):
            button = Gtk.Button(icon_name=icon, tooltip_text=text)
            button.add_css_class("flat")
            button.add_css_class("tiny")
            button.set_action_name(action)
            describe(button, text)
            buttons.append(button)
        frame.add_overlay(buttons)
        self.graph = DotGraph("load", "percent", 40)
        frame.body.append(self.graph)
        self.rows = {
            "cpu": MeterRow(_("Processor"), "load"), "memory": MeterRow(_("Memory"), "used"),
            "disk": MeterRow(_("Disk"), "load"), "temp": MeterRow(_("Temperature"), "temperature"),
        }
        for row in self.rows.values():
            frame.body.append(row)
        self.net = label("", "mono", "small", "dim", xalign=0.5)
        frame.body.append(self.net)
        # There is no title bar, so the whole window can be dragged.
        self.set_content(Gtk.WindowHandle(child=frame))
        self.connect("close-request", lambda *_args: app.on_window_close())

    def update(self, reading: Reading, state: str) -> None:
        self.frame.set_state(state)
        values = reading.values
        self.graph.update(list(self.app.live.get("cpu", ())))
        for name in ("cpu", "memory", "disk"):
            self.rows[name].update(values.get(name, 0) / 100, formatting.percent(values.get(name)))
        source = self.app.main_temperature(reading)
        self.rows["temp"].set_visible(source is not None)
        if source:
            value = values[source[0]]
            self.rows["temp"].update(heat_fraction(value), formatting.temperature(value, self.app.settings.fahrenheit))
        self.net.set_text(f"▼ {formatting.rate(values.get('net_down'))}   ▲ {formatting.rate(values.get('net_up'))}")
