"""Main window: overview, graphs, temperatures and incident log."""
from __future__ import annotations

import re
import shutil
import subprocess
import time
from typing import TYPE_CHECKING

from gi.repository import Adw, Gio, GLib, Gtk, Pango

from . import __version__, formatting, themes
from .charts import BlockMeter, CoreGrid, DotGraph, LineChart, Series
from .checks import N_
from .history import Event
from .models import Issue, Severity, Snapshot
from .processes import ProcessFrame
from .sensors import Reading, TemperatureSensor, host_summary
from .settings import APP_ID, LOAD_LIMITS
from .system_page import SystemPage
from .widgets import STATES, Frame, MeterRow, add_to_flow, box, describe, flow, heat_fraction, label, page

if TYPE_CHECKING:
    from .app import SignalLanternApplication

LIVE_SPAN = 300
RANGES = [
    ("live", N_("Live"), LIVE_SPAN),
    ("hour", N_("1 hour"), 3600),
    ("day", N_("24 hours"), 86400),
    ("week", N_("7 days"), 7 * 86400),
    ("month", N_("30 days"), 30 * 86400),
]
# (title, kind, [(metric, label)])
CHARTS = [
    (N_("Processor"), "percent", [("cpu", N_("CPU"))]),
    (N_("Memory"), "percent", [("memory", N_("Memory")), ("swap", N_("Swap"))]),
    (N_("Temperatures"), "temperature", [("temp_cpu", N_("CPU")), ("temp_gpu", N_("Graphics")), ("temp_disk", N_("Disk"))]),
    (N_("Network traffic"), "rate", [("net_down", N_("Download")), ("net_up", N_("Upload"))]),
    (N_("Disk activity"), "rate", [("disk_read", N_("Read")), ("disk_write", N_("Write"))]),
    (N_("Response time"), "ms", [("latency", N_("Internet"))]),
    (N_("Packet loss"), "loss", [("loss", N_("Internet"))]),
    (N_("Power use"), "power", [("power_cpu", N_("CPU")), ("power_gpu", N_("Graphics")), ("power_system", N_("Whole computer"))]),
    (N_("Graphics load"), "percent", [("gpu", N_("Graphics"))]),
    (N_("Disk space used"), "percent", [("disk", N_("Disk"))]),
    (N_("Battery"), "percent", [("battery", N_("Battery"))]),
]
CHART_STYLES = {
    "Processor": "cpu", "Memory": "memory", "Temperatures": "heat", "Network traffic": "net",
    "Disk activity": "disks", "Graphics load": "proc", "Disk space used": "disks", "Battery": "cpu",
    "Response time": "net", "Packet loss": "net", "Power use": "heat",
}
# Shown only on computers that have the hardware.
OPTIONAL_METRICS = {"gpu", "battery", "temp_cpu", "temp_gpu", "temp_disk", "swap", "latency", "loss", "power_cpu", "power_gpu", "power_system"}
CATEGORY_NAMES = {
    "cpu": N_("Processor"), "gpu": N_("Graphics"), "disk": N_("Disks"), "memory": N_("Memory"),
    "network": N_("Network"), "battery": N_("Battery"), "system": N_("Motherboard and other"),
}
CATEGORY_STYLES = {
    "cpu": "cpu", "gpu": "proc", "disk": "disks", "memory": "memory", "network": "net", "battery": "cpu", "system": "heat",
}
STATUS_ITEMS = [
    ("Network", N_("Network")), ("Wi-Fi", N_("Wi-Fi")), ("Gateway", N_("Gateway")),
    ("DNS", N_("DNS")), ("Audio", N_("Audio")), ("Power", N_("Power")),
]


class ChartCard(Frame):
    def __init__(self, window: "SignalLanternWindow", title: str, kind: str, metrics: list[tuple[str, str]]) -> None:
        super().__init__(window._(title), CHART_STYLES.get(title, "memory"))
        self.heading = window._(title)
        self.metrics = [(metric, window._(name), index) for index, (metric, name) in enumerate(metrics)]
        self.window = window
        self.kind = kind
        header = box(False, 16, halign=Gtk.Align.END)
        self.body.append(header)
        self.legend: dict[str, tuple[Gtk.Box, Gtk.Label]] = {}
        for metric, name, index in self.metrics:
            entry = box(False, 6, valign=Gtk.Align.CENTER)
            if len(self.metrics) > 1:
                dot = Gtk.Box(valign=Gtk.Align.CENTER)
                dot.add_css_class("legend-dot")
                dot.add_css_class(f"series-{index}")
                entry.append(dot)
                entry.append(label(name, "mono", "small", "dim"))
            value = label("–", "mono", "small")
            entry.append(value)
            header.append(entry)
            self.legend[metric] = (entry, value)
        self.chart = LineChart(kind, lambda value: window.format_value(kind, value), window._)
        self.chart.on_select = window.show_moment
        self.body.append(self.chart)

    def available(self, known: set[str]) -> list[tuple[str, str, int]]:
        return [item for item in self.metrics if item[0] in known or item[0] not in OPTIONAL_METRICS]

    def update_values(self, values: dict[str, float]) -> None:
        spoken = []
        known = {item[0] for item in self.available(self.window.app.known_metrics)}
        for metric, name, _index in self.metrics:
            entry, value = self.legend[metric]
            entry.set_visible(metric in known)
            text = self.window.format_value(self.kind, values[metric]) if metric in values else "–"
            value.set_text(text)
            if metric in known:
                spoken.append(f"{name} {text}")
        describe(self.chart, self.heading, ", ".join(spoken))

    def show_live(self) -> None:
        end = time.time()
        buffers = self.window.app.live
        series = [
            Series(metric, name, index, [(stamp, value, value, value) for stamp, value in buffers.get(metric, ())
                                         if stamp >= end - LIVE_SPAN - 5])
            for metric, name, index in self.available(self.window.app.known_metrics)
        ]
        self.chart.update(series, end - LIVE_SPAN, end, 15, True)

    def show_history(self, data: dict[str, list], start: float, end: float, step: int) -> None:
        series = [Series(metric, name, index, data.get(metric, []))
                  for metric, name, index in self.available(self.window.app.known_metrics)]
        self.chart.update(series, start, end, step * 2.5, False)


class IssueCard(Frame):
    def __init__(self, window: "SignalLanternWindow", issue: Issue) -> None:
        _ = window._
        state = "state-critical" if issue.severity == Severity.CRITICAL else "state-warning"
        super().__init__(_(issue.title), state, 10)
        self.window = window
        severity = window.severity_label(issue.severity)
        describe(self, f"{severity}: {_(issue.title)}", _(issue.meaning))

        header = box(False, 12)
        header.append(label(_(issue.meaning), wrap=True, hexpand=True))
        header.append(label(severity, "chip", state, valign=Gtk.Align.START))
        self.body.append(header)

        tips = box(spacing=3)
        tips.append(label(_("What you can try"), "heading"))
        for suggestion in issue.suggestions:
            tips.append(label(f"›  {_(suggestion)}", wrap=True))
        self.body.append(tips)

        actions = box(False, 8)
        if issue.action:
            primary = Gtk.Button(label=window.action_label(issue.action))
            primary.add_css_class("suggested-action")
            primary.connect("clicked", lambda *_args: window.launch_action(issue.action))
            actions.append(primary)
        copy = Gtk.Button(label=_("Copy diagnostics"), tooltip_text=_("Copy full diagnostic report to clipboard"))
        copy.set_action_name("app.copy-diagnostics")
        actions.append(copy)
        mute = Gio.Menu()
        for title, seconds in ((_("For 1 hour"), 3600), (_("For 1 day"), 86400), (_("For 1 week"), 7 * 86400), (_("Until I turn it on again"), 0)):
            item = Gio.MenuItem.new(title, None)
            item.set_action_and_target_value("app.mute", GLib.Variant("(sd)", (issue.key, seconds)))
            mute.append_item(item)
        actions.append(Gtk.MenuButton(label=_("Mute"), menu_model=mute,
                                      tooltip_text=_("Hide this warning. It is still written to the event log.")))
        self.body.append(actions)

        expander = Gtk.Expander(label=_("Show technical details"))
        self.body.append(expander)
        self.details = label("", "mono", "small", wrap=True, selectable=True, margin_top=6)
        expander.set_child(self.details)

    def update(self, issue: Issue, checked_at: str) -> None:
        lines = [f"{key}: {value}" for key, value in issue.details.items()]
        self.details.set_text("\n".join([*lines, self.window._("Seen") + f": {checked_at}"]))


class SensorRow(Gtk.Box):
    def __init__(self, window: "SignalLanternWindow", sensor: TemperatureSensor) -> None:
        super().__init__(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        self.append(label(sensor.label, "mono", width_chars=12, max_width_chars=18, ellipsize=Pango.EllipsizeMode.END))
        self.append(label(sensor.chip, "mono", "small", "dim", hexpand=True, ellipsize=Pango.EllipsizeMode.END, width_chars=4))
        self.range = label("", "mono", "small", "dim", xalign=1, width_chars=11)
        self.meter = BlockMeter("temperature", 120)
        self.meter.set_hexpand(False)
        self.value = label("", "mono", xalign=1, width_chars=7)
        self.limit = Gtk.Button(tooltip_text=window._("Choose when to warn"), valign=Gtk.Align.CENTER)
        self.limit.add_css_class("flat")
        self.limit.add_css_class("limit")
        self.limit.connect("clicked", lambda *_: window.edit_limit(sensor.key))
        for widget in (self.meter, self.value, self.range, self.limit):
            self.append(widget)

    def update(self, sensor: TemperatureSensor, fahrenheit: bool) -> None:
        text = formatting.temperature(sensor.value, fahrenheit)
        self.value.set_text(text)
        low = formatting.convert_temperature(sensor.minimum, fahrenheit)
        high = formatting.convert_temperature(sensor.maximum, fahrenheit)
        self.range.set_text(f"{low:.0f}° – {high:.0f}°")
        self.meter.update(heat_fraction(sensor.value, sensor.critical))
        self.limit.set_label(f"! {formatting.temperature(sensor.warning, fahrenheit)}" if sensor.warning is not None else "! –")
        describe(self, f"{sensor.chip}, {sensor.label}: {text}")


class SignalLanternWindow(Adw.ApplicationWindow):
    def __init__(self, app: "SignalLanternApplication") -> None:
        super().__init__(application=app, title="Signal Lantern", default_width=1240, default_height=900)
        self.app = app
        self._ = app._
        self.set_size_request(480, 360)
        self.set_icon_name(APP_ID)
        self.range_name = "live"
        self.history_request = 0
        self.disk_rows: dict[str, MeterRow] = {}
        self.heat_rows: dict[str, MeterRow] = {}
        self.issue_cards: dict[str, IssueCard] = {}
        self.issue_signature: tuple | None = None
        self.sensor_rows: dict[str, SensorRow] = {}
        self.fan_rows: dict[str, Gtk.Label] = {}
        self.sensor_layout: tuple | None = None

        self.toast_overlay = Adw.ToastOverlay()
        self.set_content(self.toast_overlay)
        toolbar = Adw.ToolbarView()
        self.toast_overlay.set_child(toolbar)

        self.stack = Adw.ViewStack()
        self.stack.add_titled_with_icon(self._overview_page(), "overview", self._("Overview"), "signal-lantern-overview-symbolic")
        self.stack.add_titled_with_icon(self._graphs_page(), "graphs", self._("Graphs"), "signal-lantern-graphs-symbolic")
        self.stack.add_titled_with_icon(self._sensors_page(), "sensors", self._("Temperatures"), "signal-lantern-heat-symbolic")
        self.system_page = SystemPage(self)
        self.stack.add_titled_with_icon(page(self.system_page, 1100), "system", self._("System"), "signal-lantern-system-symbolic")
        self.stack.add_titled_with_icon(self._events_page(), "events", self._("Events"), "signal-lantern-events-symbolic")
        self.stack.connect("notify::visible-child-name", lambda *_: self.refresh_page())
        toolbar.set_content(self.stack)

        header = Adw.HeaderBar()
        switcher = Adw.ViewSwitcher(stack=self.stack, policy=Adw.ViewSwitcherPolicy.WIDE)
        header.set_title_widget(switcher)
        check = Gtk.Button(icon_name="view-refresh-symbolic", tooltip_text=self._("Run all health checks immediately"))
        check.set_action_name("app.check-now")
        describe(check, self._("Check again now"))
        header.pack_start(check)
        menu = Gio.Menu()
        main = Gio.Menu()
        main.append(self._("Minimize to system tray"), "app.hide-window")
        main.append(self._("Mini window"), "app.mini-window")
        main.append(self._("Copy diagnostics"), "app.copy-diagnostics")
        main.append(self._("Export history…"), "app.export-history")
        menu.append_section(None, main)
        other = Gio.Menu()
        other.append(self._("Preferences"), "app.preferences")
        other.append(self._("Keyboard shortcuts"), "app.shortcuts")
        other.append(self._("About Signal Lantern"), "app.about")
        other.append(self._("Quit"), "app.quit")
        menu.append_section(None, other)
        header.pack_end(Gtk.MenuButton(icon_name="open-menu-symbolic", menu_model=menu, primary=True,
                                       tooltip_text=self._("Main menu")))
        self.hide_button = Gtk.Button(icon_name="signal-lantern-tray-symbolic", tooltip_text=self._("Minimize to system tray"))
        self.hide_button.set_action_name("app.hide-window")
        describe(self.hide_button, self._("Minimize to system tray"))
        header.pack_end(self.hide_button)
        toolbar.add_top_bar(header)

        bottom = Adw.ViewSwitcherBar(stack=self.stack)
        toolbar.add_bottom_bar(bottom)
        narrow = Adw.Breakpoint.new(Adw.BreakpointCondition.parse("max-width: 820sp"))

        def set_narrow(active: bool) -> None:
            header.set_title_widget(None if active else switcher)
            self.narrow = active
            self._place_issues()

        narrow.connect("apply", lambda *_: set_narrow(True))
        narrow.connect("unapply", lambda *_: set_narrow(False))
        narrow.add_setter(bottom, "reveal", True)
        narrow.add_setter(self.charts, "max-children-per-line", 1)
        narrow.add_setter(self.panes, "max-children-per-line", 1)
        for split in (self.cpu_split, self.lower):
            narrow.add_setter(split, "orientation", Gtk.Orientation.VERTICAL)
        self.add_breakpoint(narrow)

        for number, name in enumerate(("overview", "graphs", "sensors", "system", "events")):
            shortcut = Gtk.Shortcut.new(
                Gtk.ShortcutTrigger.parse_string(f"<Primary>{number + 1}"),
                Gtk.CallbackAction.new(lambda _widget, _args, target: self._show_page(target), name))
            controller = Gtk.ShortcutController(scope=Gtk.ShortcutScope.MANAGED)
            controller.add_shortcut(shortcut)
            self.add_controller(controller)
        self.connect("close-request", lambda *_: self.app.on_window_close())
        self.set_tray_available(app.tray_available)

    def _show_page(self, name: str) -> bool:
        self.stack.set_visible_child_name(name)
        return True

    # -- pages ----------------------------------------------------------

    def _overview_page(self) -> Gtk.Widget:
        content = box(spacing=10)
        content.append(self._status_frame())
        self.issue_list = Gtk.Grid(column_spacing=10, row_spacing=10, column_homogeneous=True, visible=False)
        self.narrow = False
        describe(self.issue_list, self._("Active issues"),
                 self._("Problem cards with plain-language explanations and suggested fixes."))
        content.append(self.issue_list)
        self.muted_line = box(False, 10, visible=False, halign=Gtk.Align.CENTER)
        self.muted_label = label("", "small", "dim")
        unmute = Gtk.Button(label=self._("Show again"))
        unmute.add_css_class("flat")
        unmute.set_action_name("app.unmute-all")
        self.muted_line.append(self.muted_label)
        self.muted_line.append(unmute)
        content.append(self.muted_line)
        content.append(self._cpu_frame())

        self.lower = box(False, 10)
        content.append(self.lower)
        self.panes = flow(1, 2)
        self.panes.set_hexpand(True)
        for frame in (self._memory_frame(), self._disks_frame(), self._net_frame(), self._heat_frame()):
            add_to_flow(self.panes, frame)
        self.lower.append(self.panes)
        self.process_frame = ProcessFrame(self)
        self.lower.append(self.process_frame)
        return page(content)

    def _status_frame(self) -> Frame:
        self.status = Frame(self._("status"), "state-ok")
        line = box(False, 14)
        self.status_mark = label("…", "state-mark", "state-ok", valign=Gtk.Align.CENTER, width_chars=2, xalign=0.5)
        line.append(self.status_mark)
        words = box(spacing=2, hexpand=True, valign=Gtk.Align.CENTER)
        self.summary_title = label(self._("Checking your system…"), "title-4", wrap=True)
        self.summary_subtitle = label(self._("The first check takes a few seconds."), "dim", wrap=True)
        self.changes_label = label("", "small", wrap=True, visible=False)
        for widget in (self.summary_title, self.summary_subtitle, self.changes_label):
            words.append(widget)
        line.append(words)
        self.status.body.append(line)

        items = flow(2, 6)
        self.status_values: dict[str, tuple[Gtk.FlowBoxChild, Gtk.Label]] = {}
        for key, name in STATUS_ITEMS:
            item = box(False, 8)
            item.append(label(self._(name), "mono", "small", "dim"))
            value = label("–", "mono", "small")
            item.append(value)
            self.status_values[key] = (add_to_flow(items, item), value)
        self.status.body.append(items)
        return self.status

    def _cpu_frame(self) -> Frame:
        self.cpu_frame = Frame(self._("cpu"), "cpu")
        self.cpu_split = box(False, 18)
        self.cpu_graph = DotGraph("load", "percent", 176, seconds_per_dot=2.0)
        self.cpu_split.append(self.cpu_graph)
        side = box(spacing=8, valign=Gtk.Align.CENTER, hexpand=False)
        side.set_size_request(400, -1)
        self.cpu_meter = MeterRow(self.app.sampler.cpu_model or self._("Processor"), "load")
        self.cpu_heat = MeterRow(self._("Temperature"), "temperature")
        self.core_grid = CoreGrid()
        describe(self.core_grid, self._("Load on each processor core"))
        self.cpu_load = label("", "mono", "small", "dim")
        for widget in (self.cpu_meter, self.cpu_heat, self.core_grid, self.cpu_load):
            side.append(widget)
        self.cpu_split.append(side)
        self.cpu_frame.body.append(self.cpu_split)
        return self.cpu_frame

    def _memory_frame(self) -> Frame:
        self.memory_frame = Frame(self._("mem"), "memory")
        self.memory_graph = DotGraph("used", "percent", 52)
        self.memory_frame.body.append(self.memory_graph)
        self.memory_rows = {
            "used": MeterRow(self._("Used"), "used"),
            "available": MeterRow(self._("Available"), "available"),
            "cached": MeterRow(self._("Cached"), "cached"),
            "swap": MeterRow(self._("Swap"), "swap"),
        }
        for row in self.memory_rows.values():
            self.memory_frame.body.append(row)
        return self.memory_frame

    def _disks_frame(self) -> Frame:
        self.disks_frame = Frame(self._("disks"), "disks")
        self.disk_list = box(spacing=8)
        self.disks_frame.body.append(self.disk_list)
        self.disk_graph = DotGraph("available", "rate", 36)
        self.disks_frame.body.append(Gtk.Box(vexpand=True))
        self.disks_frame.body.append(self.disk_graph)
        self.disk_rates = label("", "mono", "small", "dim")
        self.disks_frame.body.append(self.disk_rates)
        return self.disks_frame

    def _net_frame(self) -> Frame:
        self.net_frame = Frame(self._("net"), "net", 4)
        self.net_down_label = label("", "mono", "small")
        self.net_up_label = label("", "mono", "small")
        self.net_down = DotGraph("down", "rate", 64)
        self.net_up = DotGraph("up", "rate", 64, inverted=True)
        for widget in (self.net_down_label, self.net_down, self.net_up, self.net_up_label):
            self.net_frame.body.append(widget)
        return self.net_frame

    def _heat_frame(self) -> Frame:
        self.heat_frame = Frame(self._("temp"), "heat")
        self.heat_list = box(spacing=8)
        self.heat_frame.body.append(self.heat_list)
        self.heat_empty = label(self._("No sensor found"), "dim", visible=False)
        self.heat_frame.body.append(self.heat_empty)
        return self.heat_frame

    def _graphs_page(self) -> Gtk.Widget:
        content = box(spacing=10)
        ranges = box(False, 0, halign=Gtk.Align.CENTER)
        ranges.add_css_class("linked")
        describe(ranges, self._("Time range"))
        group = None
        for name, title, _span in RANGES:
            button = Gtk.ToggleButton(label=self._(title), group=group, active=name == "live")
            group = group or button
            button.connect("toggled", self._on_range, name)
            ranges.append(button)
        content.append(ranges)

        self.charts = flow(1, 2)
        content.append(self.charts)
        self.chart_cards: list[tuple[ChartCard, Gtk.FlowBoxChild]] = []
        for title, kind, metrics in CHARTS:
            card = ChartCard(self, title, kind, metrics)
            self.chart_cards.append((card, add_to_flow(self.charts, card)))
        self.range_note = label(self._("Shaded areas show the lowest and highest values. Gaps mean the app was not running. Click a graph to see what happened then."),
                                "small", "dim", xalign=0.5, wrap=True, visible=False)
        content.append(self.range_note)
        return page(content)

    def _sensors_page(self) -> Gtk.Widget:
        self.sensor_stack = Gtk.Stack()
        self.sensor_stack.add_named(Adw.StatusPage(
            icon_name="signal-lantern-heat-symbolic",
            title=self._("No temperature sensors found"),
            description=self._("Virtual machines usually have none. On a real computer, install lm-sensors and run sensors-detect to find more."),
        ), "empty")
        content = box(spacing=10)
        self.sensor_chart = ChartCard(self, *CHARTS[2])
        content.append(self.sensor_chart)
        self.sensor_groups = box(spacing=10)
        content.append(self.sensor_groups)
        content.append(label(self._("The small figures show the lowest and highest value since the app started."),
                             "small", "dim", wrap=True))
        self.sensor_stack.add_named(page(content, 1100), "sensors")
        return self.sensor_stack

    def _events_page(self) -> Gtk.Widget:
        self.event_stack = Gtk.Stack()
        self.event_stack.add_named(Adw.StatusPage(
            icon_name="signal-lantern-ok-symbolic", title=self._("No events yet"),
            description=self._("Problems that come and go are listed here, so you can see what happened while you were away."),
        ), "empty")
        self.event_group_holder = Adw.Bin(valign=Gtk.Align.START)
        self.event_stack.add_named(page(self.event_group_holder, 1100), "events")
        return self.event_stack

    # -- updates --------------------------------------------------------

    def format_value(self, kind: str, value: float) -> str:
        if kind == "percent":
            return formatting.percent(value)
        if kind == "temperature":
            return formatting.temperature(value, self.app.settings.fahrenheit)
        if kind == "ms":
            return f"{value:.0f} ms"
        if kind == "power":
            return f"{formatting.number(value, 1 if value < 10 else 0)} W"
        if kind == "loss":
            return formatting.number(value, 1 if 0 < value < 10 else 0) + "%"
        return formatting.rate(value)

    def set_tray_available(self, available: bool) -> None:
        self.hide_button.set_visible(available)

    def show_toast(self, message: str) -> None:
        self.toast_overlay.add_toast(Adw.Toast.new(message))

    def refresh_page(self) -> None:
        """Bring the visible page up to date, for example after the window was hidden."""
        if self.app.reading:
            self.update_reading(self.app.reading)
        name = self.stack.get_visible_child_name()
        if name == "graphs" and self.range_name != "live":
            self.load_history()
        elif name == "events":
            self.app.load_events(self.show_events)

    def update_reading(self, reading: Reading) -> None:
        name = self.stack.get_visible_child_name()
        if name == "overview":
            self._update_overview(reading)
        elif name == "graphs":
            self._update_graphs(reading)
        elif name == "sensors":
            self._update_sensors(reading)
        elif name == "system":
            self.system_page.update_reading(reading)

    def _update_overview(self, reading: Reading) -> None:
        values, live = reading.values, self.app.live
        fahrenheit = self.app.settings.fahrenheit

        def points(metric: str) -> list[tuple[float, float]]:
            return list(live.get(metric, ()))

        info = [host_summary()]
        if reading.uptime is not None:
            info.append(self._("up {time}").format(time=formatting.duration(reading.uptime, self._duration_units())))
        self.status.set_info(" · ".join(info))

        cpu = values.get("cpu", 0.0)
        self.cpu_graph.update(points("cpu"))
        describe(self.cpu_graph, self._("Processor") + f": {formatting.percent(cpu)}")
        self.cpu_meter.update(cpu / 100, formatting.percent(cpu))
        self.cpu_heat.set_visible("temp_cpu" in values)
        if "temp_cpu" in values:
            self.cpu_heat.update(heat_fraction(values["temp_cpu"]), formatting.temperature(values["temp_cpu"], fahrenheit))
        self.core_grid.update(reading.cores)
        self.cpu_frame.set_info(f"{formatting.number(reading.cpu_mhz / 1000, 1)} GHz" if reading.cpu_mhz else "")
        if reading.load_average:
            self.cpu_load.set_text(self._("Load average") + ": " + "  ".join(
                formatting.number(value, 2) for value in reading.load_average))

        total = reading.memory_total or 1
        self.memory_graph.update(points("memory"))
        self.memory_frame.set_info(formatting.gibibytes(total))
        for name, amount, whole in (
            ("used", reading.memory_used, total), ("available", total - reading.memory_used, total),
            ("cached", reading.memory_cached, total), ("swap", reading.swap_used, reading.swap_total),
        ):
            row = self.memory_rows[name]
            row.set_visible(whole > 0)
            if whole:
                row.update(amount / whole, f"{formatting.gibibytes(amount)}  {100 * amount / whole:3.0f}%")

        self._update_rows(self.disk_rows, self.disk_list, [
            (disk.mount, disk.mount, "load", disk.percent / 100,
             self._("{free} free").format(free=formatting.size(disk.free)) + f"  {disk.percent:3.0f}%")
            for disk in reading.disks[:6]])
        activity = [(stamp, read + write) for (stamp, read), (_stamp, write) in
                    zip(live.get("disk_read", ()), live.get("disk_write", ()))]
        self.disk_graph.update(activity)
        self.disk_rates.set_text("   ".join((
            self._("Read") + " " + formatting.rate(values.get("disk_read")),
            self._("Write") + " " + formatting.rate(values.get("disk_write")))))

        down, up = points("net_down"), points("net_up")
        self.net_down.update(down)
        self.net_up.update(up)
        for widget, arrow, name, metric, series in (
            (self.net_down_label, "▼", self._("Download"), "net_down", down), (self.net_up_label, "▲", self._("Upload"), "net_up", up),
        ):
            peak = max((value for _stamp, value in series), default=0.0)
            widget.set_text(f"{arrow} {name} {formatting.rate(values.get(metric))}   "
                            + self._("peak {rate}").format(rate=formatting.rate(peak)))

        sensors = [sensor for sensor in reading.temperatures if not sensor.is_core][:7]
        self._update_rows(self.heat_rows, self.heat_list, [
            (sensor.key, f"{self._(CATEGORY_NAMES[sensor.category])} {sensor.label}", "temperature",
             heat_fraction(sensor.value, sensor.critical), formatting.temperature(sensor.value, fahrenheit)) for sensor in sensors])
        self.heat_empty.set_visible(not sensors)
        fans = [fan.rpm for fan in reading.fans if fan.rpm]
        self.heat_frame.set_info(f"{max(fans)} " + self._("rpm") if fans else "")
        self.process_frame.update(reading.processes)

    def _update_rows(self, rows: dict[str, MeterRow], parent: Gtk.Box, items: list[tuple[str, str, str, float, str]]) -> None:
        if list(rows) != [item[0] for item in items]:
            for row in rows.values():
                parent.remove(row)
            rows.clear()
            for key, name, colors, _fraction, _text in items:
                rows[key] = MeterRow(name, colors)
                parent.append(rows[key])
        for key, _name, _colors, fraction, text in items:
            rows[key].update(fraction, text)

    def _duration_units(self) -> tuple[str, str, str]:
        # Translators: short units for days, hours and minutes, separated by commas
        return tuple(self._("d,h,min").split(","))

    def _update_graphs(self, reading: Reading) -> None:
        live = self.range_name == "live"
        for card, item in self.chart_cards:
            item.set_visible(bool(card.available(self.app.known_metrics)))
            card.update_values(reading.values)
            if live:
                card.show_live()

    def _on_range(self, button: Gtk.ToggleButton, name: str) -> None:
        if not button.get_active():
            return
        self.range_name = name
        self.range_note.set_visible(name != "live")
        self.refresh_page()

    def load_history(self) -> None:
        span = next(seconds for name, _title, seconds in RANGES if name == self.range_name)
        end = time.time()
        self.history_request += 1
        request = self.history_request
        metrics = [metric for _title, _kind, group in CHARTS for metric, _label in group]

        def show(result) -> None:
            # A slow answer must not overwrite a range chosen later.
            if result is None or request != self.history_request or self.range_name == "live":
                return
            step, data = result
            for card, _item in self.chart_cards:
                card.show_history(data, end - span, end, step)

        self.app.load_history(metrics, end - span, end, show)

    def _update_sensors(self, reading: Reading) -> None:
        self.sensor_stack.set_visible_child_name("sensors" if reading.temperatures or reading.fans else "empty")
        layout = (tuple(sensor.key for sensor in reading.temperatures), tuple(fan.key for fan in reading.fans))
        if layout != self.sensor_layout:
            self.sensor_layout = layout
            self._rebuild_sensors(reading)
        for sensor in reading.temperatures:
            self.sensor_rows[sensor.key].update(sensor, self.app.settings.fahrenheit)
        for fan in reading.fans:
            self.fan_rows[fan.key].set_text(f"{fan.rpm} " + self._("rpm"))
        self.sensor_chart.set_visible(bool(self.sensor_chart.available(self.app.known_metrics)))
        self.sensor_chart.update_values(reading.values)
        self.sensor_chart.show_live()

    def _rebuild_sensors(self, reading: Reading) -> None:
        while child := self.sensor_groups.get_first_child():
            self.sensor_groups.remove(child)
        self.sensor_rows.clear()
        self.fan_rows.clear()
        groups: dict[str, Frame] = {}
        for sensor in reading.temperatures:
            if sensor.category not in groups:
                groups[sensor.category] = Frame(self._(CATEGORY_NAMES[sensor.category]), CATEGORY_STYLES[sensor.category])
                self.sensor_groups.append(groups[sensor.category])
            row = self.sensor_rows[sensor.key] = SensorRow(self, sensor)
            groups[sensor.category].body.append(row)
        if reading.fans:
            frame = Frame(self._("Fans"), "net")
            self.sensor_groups.append(frame)
            for fan in reading.fans:
                row = box(False, 12)
                row.append(label(fan.label, "mono", width_chars=12))
                row.append(label(fan.chip, "mono", "small", "dim", hexpand=True))
                self.fan_rows[fan.key] = label("", "mono", xalign=1)
                row.append(self.fan_rows[fan.key])
                frame.body.append(row)

    def show_events(self, events: list[Event] | None) -> None:
        if not events:
            self.event_stack.set_visible_child_name("empty")
            return
        frame = Frame(self._("Event log"), "proc", 6)
        frame.set_info(self._("Newest first"))
        now = time.time()
        for event in events:
            ongoing = event.ended is None
            critical = event.severity == "critical"
            state = "state-critical" if critical else "state-warning"
            start = time.strftime("%-d %b %H:%M", time.localtime(event.started))
            length = formatting.duration((event.ended or now) - event.started, self._duration_units())
            row = box(False, 14)
            row.append(label(start, "mono", "small", "dim", width_chars=13))
            row.append(label(self._("Critical") if critical else self._("Warning"), "chip", state, valign=Gtk.Align.CENTER,
                             width_chars=9, xalign=0.5))
            row.append(label(self._(event.title), hexpand=True, wrap=True))
            row.append(label(length, "mono", "small", "dim", xalign=1))
            row.append(label(self._("Ongoing") if ongoing else self._("Resolved"), "mono", "small", width_chars=8, xalign=1))
            frame.body.append(row)
        self.event_group_holder.set_child(frame)
        self.event_stack.set_visible_child_name("events")

    def update_snapshot(self, snapshot: Snapshot, changes: dict[str, list[str]]) -> None:
        issues = snapshot.issues
        if not issues:
            state, mark, title = "state-ok", "✓", self._("Everything looks fine")
            subtitle = self._("Signal Lantern will let you know if it spots a network or system problem.")
        else:
            critical = issues[0].severity == Severity.CRITICAL
            state, mark = ("state-critical", "✕") if critical else ("state-warning", "!")
            title = self._("Critical issue detected") if critical else self._("Needs attention")
            subtitle = self._(issues[0].title) if len(issues) == 1 else self._(snapshot.status_line)
        self.status.set_state(state)
        for name in STATES:
            self.status_mark.remove_css_class(name)
        self.status_mark.add_css_class(state)
        self.status_mark.set_text(mark)
        self.summary_title.set_text(title)
        checked = self._("Last checked") + f": {snapshot.checked_at}"
        self.summary_subtitle.set_text(f"{subtitle} {checked}." if subtitle.endswith(".") else f"{subtitle}. {checked}.")
        count = (self.app.i18n.ngettext("{count} active issue", "{count} active issues", len(issues)).format(count=len(issues))
                 if issues else self._("No active issues"))
        describe(self.status, f"{title}. {count}.", f"{subtitle} {checked}")

        lines = []
        if changes["new"]:
            lines.append(self._("New issues") + ": " + ", ".join(changes["new"][:4]))
        if changes["resolved"]:
            lines.append(self._("Resolved issues") + ": " + ", ".join(changes["resolved"][:4]))
        self.changes_label.set_text("\n".join(lines))
        self.changes_label.set_visible(bool(lines))

        # Rebuild only on real changes, so open details and keyboard focus survive each check.
        signature = tuple((issue.key, issue.severity, issue.meaning) for issue in issues)
        if signature != self.issue_signature:
            self.issue_signature = signature
            self.issue_cards = {issue.key: IssueCard(self, issue) for issue in issues}
            self._place_issues()
        for issue in issues:
            self.issue_cards[issue.key].update(issue, snapshot.checked_at)
        self.issue_list.set_visible(bool(issues))

        muted = [self._(issue.title) for issue in snapshot.muted]
        self.muted_line.set_visible(bool(muted))
        self.muted_label.set_text(self._("Muted") + ": " + ", ".join(muted))
        self.system_page.update_snapshot(snapshot)

        for key, (item, value) in self.status_values.items():
            item.set_visible(key in snapshot.metrics)
            value.set_text(self.translate_metric(snapshot.metrics.get(key, "Unknown")))
        if self.stack.get_visible_child_name() == "events":
            self.app.load_events(self.show_events)

    def _place_issues(self) -> None:
        """One card uses the full width, several share it."""
        while child := self.issue_list.get_first_child():
            self.issue_list.remove(child)
        columns = 1 if self.narrow or len(self.issue_cards) < 2 else 2
        for index, card in enumerate(self.issue_cards.values()):
            self.issue_list.attach(card, index % columns, index // columns, 1, 1)

    def translate_metric(self, text: str) -> str:
        """Translate the word in values such as "Weak (40%)" and "80% charging"."""
        if match := re.fullmatch(r"(\d+%) (\w+)", text):
            return f"{match[1]} {self._(match[2])}"
        if match := re.fullmatch(r"(\w+) (\(.+\))", text):
            return f"{self._(match[1])} {match[2]}"
        return self._(text)

    # -- helpers --------------------------------------------------------

    def severity_label(self, severity: Severity) -> str:
        return {
            Severity.HEALTHY: self._("Healthy"),
            Severity.WARNING: self._("Warning"),
            Severity.CRITICAL: self._("Critical"),
        }[severity]

    def action_label(self, action: str) -> str:
        return {
            "network-settings": self._("Open Network Settings"),
            "system-monitor": self._("Open System Monitor"),
            "disk-usage": self._("Open Disk Usage Analyzer"),
            "software-updates": self._("Open the software updater"),
        }[action]

    def launch_action(self, action: str) -> None:
        commands = {
            "network-settings": [["gnome-control-center", "network"], ["systemsettings", "kcm_networkmanagement"], ["nm-connection-editor"]],
            "system-monitor": [["gnome-system-monitor"], ["plasma-systemmonitor"], ["resources"], ["mate-system-monitor"]],
            "disk-usage": [["baobab"], ["filelight"]],
            "software-updates": [["update-manager"], ["gnome-software", "--mode=updates"], ["plasma-discover", "--mode", "update"], ["pamac-manager", "--updates"]],
        }
        for command in commands.get(action, []):
            if shutil.which(command[0]):
                subprocess.Popen(command, start_new_session=True)
                return
        self.show_toast(self._("No suitable desktop helper was found for this action."))

    def show_moment(self, stamp: float) -> None:
        """Answer "what was going on here?" for a clicked point in a graph."""
        live = self.range_name == "live" or self.stack.get_visible_child_name() != "graphs"
        span = 60 if live else next(seconds for name, _title, seconds in RANGES if name == self.range_name) / 300
        start, end = stamp - max(60, span) / 2, stamp + max(60, span) / 2
        metrics = [metric for _title, _kind, group in CHARTS for metric, _label in group]

        def show(result) -> None:
            if result is None:
                return
            data, programs, events = result
            dialog = Adw.Dialog(title=time.strftime("%a %-d %b %H:%M", time.localtime(stamp)), content_width=560)
            content = box(spacing=10, margin_start=14, margin_end=14, margin_bottom=14)

            frame = Frame(self._("Programs using the most"), "proc", 4)
            if programs:
                for name, cpu, memory in programs:
                    row = box(False, 10)
                    row.append(label(name, "mono", "small", hexpand=True, ellipsize=Pango.EllipsizeMode.END))
                    meter = BlockMeter("load", 80)
                    meter.set_hexpand(False)
                    meter.update(cpu / 100)
                    row.append(meter)
                    row.append(label(formatting.number(cpu, 1) + "%", "mono", "small", xalign=1, width_chars=6))
                    row.append(label(formatting.size(memory), "mono", "small", xalign=1, width_chars=9))
                    frame.body.append(row)
            elif not self.app.settings.remember_programs:
                frame.body.append(label(self._("Remembering programs is turned off in Preferences."), "dim", wrap=True))
            else:
                frame.body.append(label(self._("No program data for this time. It is saved once a minute and kept for 8 days."), "dim", wrap=True))
            content.append(frame)

            values = Frame(self._("Measurements"), "cpu", 4)
            for title, kind, group in CHARTS:
                known = [(name, data[metric]) for metric, name in group if data.get(metric)]
                if not known:
                    continue
                row = box(False, 10)
                row.append(label(self._(title), "mono", "small", "dim", hexpand=True))
                texts = []
                for name, points in known:
                    average = sum(point[1] for point in points) / len(points)
                    prefix = self._(name) + " " if len(group) > 1 else ""
                    texts.append(prefix + self.format_value(kind, average))
                row.append(label("   ".join(texts), "mono", "small", xalign=1))
                values.body.append(row)
            if data and any(data.values()):
                content.append(values)
            if events:
                log = Frame(self._("Problems at the time"), "state-warning", 4)
                for event in events:
                    log.body.append(label(self._(event.title), wrap=True))
                content.append(log)

            view = Adw.ToolbarView(content=Gtk.ScrolledWindow(
                child=content, propagate_natural_height=True, hscrollbar_policy=Gtk.PolicyType.NEVER, max_content_height=640))
            view.add_top_bar(Adw.HeaderBar())
            dialog.set_child(view)
            dialog.present(self)

        self.app.load_moment(metrics, start, end, show)

    def edit_limit(self, key: str) -> None:
        reading = self.app.reading
        sensor = next((item for item in reading.temperatures if item.key == key), None) if reading else None
        if sensor is None:
            return
        fahrenheit = self.app.settings.fahrenheit
        name = f"temp:{key}"
        custom = self.app.settings.limits.get(name)
        dialog = Adw.AlertDialog(
            heading=self._("When should {sensor} warn?").format(sensor=sensor.label),
            body=self._("The warning comes when the temperature has stayed above the limit for half a minute."))
        start = custom if custom is not None else sensor.warning if sensor.warning is not None else 80.0
        spin = Adw.SpinRow.new_with_range(*((68, 260, 1) if fahrenheit else (20, 125, 1)))
        spin.set_title("°F" if fahrenheit else "°C")
        spin.set_value(formatting.convert_temperature(start, fahrenheit))
        group = Adw.PreferencesGroup()
        group.add(spin)
        dialog.set_extra_child(group)
        dialog.add_response("cancel", self._("Cancel"))
        dialog.add_response("auto", self._("Automatic"))
        dialog.add_response("save", self._("Save"))
        dialog.set_response_appearance("save", Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response("save")
        dialog.set_close_response("cancel")

        def respond(_dialog, response: str) -> None:
            if response == "save":
                value = spin.get_value()
                self.app.set_limit(name, (value - 32) * 5 / 9 if fahrenheit else value)
            elif response == "auto":
                self.app.set_limit(name, None)

        dialog.connect("response", respond)
        dialog.present(self)

    def show_shortcuts(self) -> None:
        dialog = Adw.Dialog(title=self._("Keyboard shortcuts"), content_width=420)
        group = Adw.PreferencesGroup()
        for side in ("top", "bottom", "start", "end"):
            getattr(group, f"set_margin_{side}")(18)
        for keys, text in (
            ("<Primary>r", self._("Check again now")),
            ("<Primary><Shift>c", self._("Copy diagnostics")),
            ("<Primary>1", self._("Overview")),
            ("<Primary>2", self._("Graphs")),
            ("<Primary>3", self._("Temperatures")),
            ("<Primary>4", self._("System")),
            ("<Primary>5", self._("Events")),
            ("<Primary>m", self._("Mini window")),
            ("<Primary>f", self._("Search processes")),
            ("t", self._("Show processes as a tree")),
            ("Delete", self._("End the selected process")),
            ("<Primary>w", self._("Close window")),
            ("<Primary>comma", self._("Preferences")),
            ("<Primary>q", self._("Quit")),
        ):
            row = Adw.ActionRow(title=text)
            row.add_suffix(Gtk.ShortcutLabel(accelerator=keys, valign=Gtk.Align.CENTER))
            group.add(row)
        view = Adw.ToolbarView(content=group)
        view.add_top_bar(Adw.HeaderBar())
        dialog.set_child(view)
        dialog.present(self)

    def show_about(self) -> None:
        Adw.AboutDialog(
            application_name="Signal Lantern", application_icon=APP_ID, version=__version__,
            comments=self._("Explains common network and system problems in plain language"),
            website="https://github.com/yeager/signal-lantern",
            issue_url="https://github.com/yeager/signal-lantern/issues",
            developer_name="Daniel Nylander", license_type=Gtk.License.MIT_X11,
        ).present(self)

    def show_preferences(self) -> None:
        app, settings = self.app, self.app.settings
        dialog = Adw.PreferencesDialog(title=self._("Preferences"))
        view = Adw.PreferencesPage()
        dialog.add(view)

        def group(title: str, description: str = "") -> Adw.PreferencesGroup:
            widget = Adw.PreferencesGroup(title=title, description=description)
            view.add(widget)
            return widget

        def switch(parent: Adw.PreferencesGroup, title: str, subtitle: str, active: bool, changed) -> Adw.SwitchRow:
            row = Adw.SwitchRow(title=title, subtitle=subtitle, active=active)
            row.connect("notify::active", lambda widget, _spec: changed(widget.get_active()))
            parent.add(row)
            return row

        def setting(name: str):
            return lambda value: app.change_setting(name, value)

        look = group(self._("Appearance"))
        names = list(themes.available_themes())
        theme = Adw.ComboRow(title=self._("Theme"), subtitle=self._("Themes for btop are found automatically"),
                             model=Gtk.StringList.new(names), enable_search=len(names) > 12,
                             expression=Gtk.PropertyExpression.new(Gtk.StringObject, None, "string"))
        theme.set_selected(names.index(settings.theme) if settings.theme in names else 0)
        theme.connect("notify::selected", lambda row, _spec: app.change_setting("theme", names[row.get_selected()]))
        look.add(theme)

        startup = group(self._("Startup"))
        switch(startup, self._("Start automatically after login"), self._("Starts minimized, without opening the window"),
               app.autostart_enabled(), app.set_autostart)

        tray = group(self._("System tray"), "" if app.tray_available or not settings.show_tray else self._(
            "No system tray was found. In GNOME you need the AppIndicator extension."))
        show = switch(tray, self._("Show icon in the system tray"), self._("Small bars for CPU, memory and disk"),
                      settings.show_tray, setting("show_tray"))
        dependants = [
            switch(tray, self._("Show values next to the icon"), self._("Works in GNOME and Ubuntu. Other desktops show them in the tooltip."),
                   settings.tray_values, setting("tray_values")),
            switch(tray, self._("Include temperature"), "", settings.tray_temperature, setting("tray_temperature")),
            switch(tray, self._("Keep running when the window is closed"), self._("The window is minimized to the system tray"),
                   settings.close_to_tray, setting("close_to_tray")),
        ]
        for row in dependants:
            show.bind_property("active", row, "sensitive", 2)

        alerts = group(self._("Notifications"))
        switch(alerts, self._("Notify me about problems"), "", settings.notifications, setting("notifications"))
        switch(alerts, self._("Warn about high temperatures"), self._("When a component stays near its limit for half a minute"),
               settings.temperature_warnings, setting("temperature_warnings"))
        switch(alerts, self._("Warn about waiting security updates"), "", settings.security_updates, setting("security_updates"))

        if settings.muted:
            muted = Adw.ActionRow(title=self._("Muted warnings"), subtitle=str(len(settings.muted)))
            show_again = Gtk.Button(label=self._("Show again"), valign=Gtk.Align.CENTER)
            show_again.connect("clicked", lambda *_args: (app.unmute_all(), muted.set_visible(False)))
            muted.add_suffix(show_again)
            alerts.add(muted)

        limits = group(self._("Warning limits"), self._("Temperature limits are set on the Temperatures page."))
        for name, title in (("cpu", self._("Processor load, percent")), ("memory", self._("Memory used, percent")),
                            ("disk", self._("Disk space used, percent"))):
            spin = Adw.SpinRow.new_with_range(20, 100, 1)
            spin.set_title(title)
            spin.set_value(settings.limit(name))
            spin.connect("notify::value", lambda row, _spec, key=name: app.set_limit(
                key, None if row.get_value() == LOAD_LIMITS[key] else row.get_value()))
            limits.add(spin)

        data = group(self._("Measurements"), self._("History is stored only on this computer."))
        switch(data, self._("Remember which programs use the most"),
               self._("Lets you click a graph and see the cause. Only program names are saved."),
               settings.remember_programs, setting("remember_programs"))
        unit = Adw.ComboRow(title=self._("Temperature unit"), model=Gtk.StringList.new(["Celsius", "Fahrenheit"]),
                            selected=1 if settings.fahrenheit else 0)
        unit.connect("notify::selected", lambda row, _spec: app.change_setting("fahrenheit", row.get_selected() == 1))
        data.add(unit)
        days = Adw.SpinRow.new_with_range(7, 365, 1)
        days.set_title(self._("Days of history to keep"))
        days.set_value(settings.history_days)
        days.connect("notify::value", lambda row, _spec: app.change_setting("history_days", int(row.get_value())))
        data.add(days)
        clear = Adw.ActionRow(title=self._("Delete all history"), subtitle=self._("Graphs and the event log"))
        button = Gtk.Button(label=self._("Delete…"), valign=Gtk.Align.CENTER)
        button.add_css_class("destructive-action")
        button.connect("clicked", lambda *_: self._confirm_clear(dialog))
        clear.add_suffix(button)
        data.add(clear)
        dialog.present(self)

    def _confirm_clear(self, parent: Gtk.Widget) -> None:
        dialog = Adw.AlertDialog(heading=self._("Delete all history?"),
                                 body=self._("Saved measurements and the event log are removed. This cannot be undone."))
        dialog.add_response("cancel", self._("Cancel"))
        dialog.add_response("delete", self._("Delete"))
        dialog.set_response_appearance("delete", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_default_response("cancel")
        dialog.set_close_response("cancel")
        dialog.connect("response", lambda _dialog, response: self.app.clear_history() if response == "delete" else None)
        dialog.present(parent)
