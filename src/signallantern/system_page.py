"""The System page: disk health, failed services, waiting updates, battery and power."""
from __future__ import annotations

from typing import TYPE_CHECKING

from gi.repository import Adw, Gtk, Pango

from . import formatting
from .checks import N_
from .maintenance import DiskHealth, FailedService, service_log
from .models import Snapshot
from .sensors import Reading
from .widgets import Frame, MeterRow, box, label

if TYPE_CHECKING:
    from .window import SignalLanternWindow

DISK_STATES = {
    "good": (N_("Good"), "state-ok"), "worn": (N_("Worn"), "state-warning"),
    "failing": (N_("Failing"), "state-critical"), "unknown": (N_("Unknown"), "dim"),
}


def clear(container: Gtk.Box) -> None:
    while child := container.get_first_child():
        container.remove(child)


class SystemPage(Gtk.Box):
    def __init__(self, window: "SignalLanternWindow") -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        self.window = window
        self._ = window._
        self.shown: dict[str, object] = {}
        self.frames: dict[str, Frame] = {}
        for name, title, style in (
            ("disks", self._("Disk health"), "disks"), ("services", self._("Background services"), "proc"),
            ("updates", self._("Updates"), "net"), ("power", self._("Battery and power"), "memory"),
        ):
            self.frames[name] = Frame(title, style, 10)
            self.append(self.frames[name])
            self.message(name, self._("Checking…"))
        clear(self.frames["power"].body)
        self.power_rows: dict[str, MeterRow] = {}
        self.power_note = label("", "small", "dim", wrap=True)
        self.frames["power"].body.append(self.power_note)

    def message(self, name: str, text: str) -> None:
        clear(self.frames[name].body)
        self.frames[name].body.append(label(text, "dim", wrap=True))

    def update_snapshot(self, snapshot: Snapshot) -> None:
        for name, show in (("disks", self._show_disks), ("services", self._show_services), ("updates", self._show_updates)):
            if name not in snapshot.raw:
                continue
            value = snapshot.raw[name]
            # Rebuild only on changes, so an open list stays open.
            if name not in self.shown or self.shown[name] != value:
                self.shown[name] = value
                show(value)

    def _show_disks(self, disks: list[DiskHealth] | None) -> None:
        if not disks:
            self.message("disks", self._("No disk reports its health. This is normal in a virtual machine. On a real computer, check that udisks2 is installed."))
            return
        body = self.frames["disks"].body
        clear(body)
        for disk in disks:
            entry = box(spacing=4)
            line = box(False, 10)
            line.append(label(disk.name, hexpand=True, ellipsize=Pango.EllipsizeMode.END))
            line.append(label(f"{formatting.size(disk.size)} {disk.kind.upper().replace('NVME', 'NVMe')}", "mono", "small", "dim"))
            text, style = DISK_STATES[disk.state]
            line.append(label(self._(text), "mono", "small", "status-word", style, width_chars=8, xalign=1))
            entry.append(line)
            if disk.wear is not None:
                meter = MeterRow(self._("Life used"), "load")
                meter.update(disk.wear / 100, formatting.percent(disk.wear))
                entry.append(meter)
            facts = []
            if disk.hours is not None:
                facts.append(self._("in use for {time}").format(time=formatting.duration(disk.hours * 3600, self.window._duration_units())))
            if disk.written:
                facts.append(self._("{amount} written").format(amount=formatting.size(disk.written)))
            if disk.spare is not None:
                facts.append(self._("{percent} spare area left").format(percent=formatting.percent(disk.spare)))
            if disk.bad_sectors is not None:
                facts.append(self._("{count} bad sectors").format(count=disk.bad_sectors))
            if disk.media_errors:
                facts.append(self._("{count} read errors").format(count=disk.media_errors))
            if disk.state == "unknown":
                facts.append(self._("does not report its health"))
            entry.append(label(" · ".join(facts), "mono", "small", "dim", wrap=True))
            body.append(entry)

    def _show_services(self, services: list[FailedService] | None) -> None:
        if services is None:
            self.message("services", self._("Background services cannot be checked on this system."))
            return
        if not services:
            self.message("services", self._("All background services are running as they should."))
            return
        body = self.frames["services"].body
        clear(body)
        for service in services:
            line = box(False, 10)
            words = box(spacing=2, hexpand=True)
            words.append(label(service.description, wrap=True))
            words.append(label(service.unit, "mono", "small", "dim", ellipsize=Pango.EllipsizeMode.MIDDLE))
            line.append(words)
            button = Gtk.Button(label=self._("Show log"), valign=Gtk.Align.CENTER)
            button.connect("clicked", lambda _button, chosen=service: self._show_log(chosen))
            line.append(button)
            body.append(line)

    def _show_log(self, service: FailedService) -> None:
        def show(text: str | None) -> None:
            dialog = Adw.Dialog(title=service.unit, content_width=760, content_height=480)
            view = Gtk.TextView(editable=False, monospace=True, wrap_mode=Gtk.WrapMode.WORD_CHAR)
            view.add_css_class("log")
            view.get_buffer().set_text(text or self._("The log is empty, or you do not have permission to read it."))
            layout = Adw.ToolbarView(content=Gtk.ScrolledWindow(child=view, vexpand=True))
            layout.add_top_bar(Adw.HeaderBar())
            dialog.set_child(layout)
            dialog.present(self.window)

        self.window.app.run_check(lambda: service_log(service), show)

    def _show_updates(self, updates) -> None:
        if updates is None:
            self.message("updates", self._("Updates cannot be checked on this system."))
            return
        if not updates.packages:
            self.message("updates", self._("Everything is up to date."))
            return
        body = self.frames["updates"].body
        clear(body)
        ngettext = self.window.app.i18n.ngettext
        total, security = len(updates.packages), len(updates.security)
        line = box(False, 10)
        text = ngettext("{count} update is waiting", "{count} updates are waiting", total).format(count=total)
        if security:
            text += ", " + ngettext("{count} of them fixes a security hole", "{count} of them fix security holes", security).format(count=security)
        line.append(label(text + ".", hexpand=True, wrap=True))
        button = Gtk.Button(label=self._("Open the software updater"), valign=Gtk.Align.CENTER)
        button.connect("clicked", lambda *_args: self.window.launch_action("software-updates"))
        line.append(button)
        body.append(line)
        expander = Gtk.Expander(label=self._("Show packages"))
        protected = set(updates.security)
        ordered = updates.security + [name for name in updates.packages if name not in protected]
        expander.set_child(label("  ".join(f"{name}!" if name in protected else name for name in ordered),
                                 "mono", "small", wrap=True, selectable=True, margin_top=6))
        body.append(expander)

    def update_reading(self, reading: Reading) -> None:
        wanted: list[tuple[str, str, str, float, str]] = []
        for metric, name, scale in (("power_system", self._("Whole computer"), 60), ("power_cpu", self._("Processor"), 150),
                                    ("power_gpu", self._("Graphics"), 300)):
            if metric in reading.values:
                watts = reading.values[metric]
                wanted.append((metric, name, "available", watts / scale, self.window.format_value("power", watts)))
        battery = reading.battery
        if battery and battery.wear is not None:
            wanted.append(("wear", self._("Battery capacity lost"), "load", battery.wear / 100, formatting.percent(battery.wear)))
        self.window._update_rows(self.power_rows, self.frames["power"].body, wanted)
        notes = []
        if battery and battery.cycles:
            notes.append(self._("The battery has been charged {count} times.").format(count=battery.cycles))
        if "power_cpu" not in reading.values:
            notes.append(self._("Linux only lets administrators read the processor's power use. The README explains how to allow it."))
        self.power_note.set_text(" ".join(notes))
        self.power_note.set_visible(bool(notes))
