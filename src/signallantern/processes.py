"""The process list: sorting, search, tree view and ending processes."""
from __future__ import annotations

import os
import signal
from typing import TYPE_CHECKING

from gi.repository import Adw, Gdk, Gtk, Pango

from . import formatting
from .charts import BlockMeter
from .process_tree import arrange_tree, matches
from .sensors import ProcessInfo
from .widgets import Frame, box, describe, label

if TYPE_CHECKING:
    from .window import SignalLanternWindow

FLAT_ROWS = 60
FULL_ROWS = 300


class ProcessRow(Gtk.ListBoxRow):
    def __init__(self) -> None:
        super().__init__(visible=False)
        self.process: ProcessInfo | None = None
        line = box(False, 10)
        self.pid = label("", "mono", "small", "dim", xalign=1, width_chars=7)
        self.name = label("", "mono", "small", hexpand=True, ellipsize=Pango.EllipsizeMode.END, width_chars=8)
        self.user = label("", "mono", "small", "dim", width_chars=8, max_width_chars=8, ellipsize=Pango.EllipsizeMode.END)
        self.memory = label("", "mono", "small", xalign=1, width_chars=8)
        self.meter = BlockMeter("load", 34)
        self.meter.set_hexpand(False)
        self.cpu = label("", "mono", "small", xalign=1, width_chars=6)
        for widget in (self.pid, self.name, self.user, self.memory, self.meter, self.cpu):
            line.append(widget)
        self.set_child(line)

    def update(self, process: ProcessInfo, branch: str) -> None:
        self.process = process
        self.pid.set_text(str(process.pid))
        self.name.set_text(f"{branch} {process.name}" if branch else process.name)
        self.user.set_text(process.user)
        self.memory.set_text(formatting.size(process.memory))
        self.meter.update(process.cpu / 100)
        cpu = formatting.number(process.cpu, 1) + "%"
        self.cpu.set_text(cpu)
        describe(self, f"{process.name}, CPU {cpu}, {formatting.size(process.memory)}")


class ProcessFrame(Frame):
    def __init__(self, window: "SignalLanternWindow") -> None:
        _ = window._
        super().__init__(_("proc"), "proc")
        self.window = window
        self.processes: list[ProcessInfo] = []
        self.sort = "cpu"
        self.collapsed: set[int] = set()
        self.set_hexpand(True)

        tools = box(False, 8)
        self.search = Gtk.SearchEntry(placeholder_text=_("Search"), hexpand=True)
        self.search.add_css_class("search")
        describe(self.search, _("Search processes"))
        self.search.connect("search-changed", lambda *_args: self.refresh())
        self.search.connect("stop-search", self._on_stop_search)
        self.search.connect("activate", lambda *_args: self.focus_list())
        tools.append(self.search)
        self.tree = Gtk.ToggleButton(label=_("Tree"), tooltip_text=_("Show which process started which"))
        self.tree.connect("toggled", lambda *_args: self.refresh())
        tree_box = box(False, 0)
        tree_box.add_css_class("sort")
        tree_box.append(self.tree)
        tools.append(tree_box)
        sort = box(False, 0)
        sort.add_css_class("linked")
        sort.add_css_class("sort")
        describe(sort, _("Sort processes by"))
        group = None
        for name, title in (("cpu", "CPU"), ("memory", _("Memory"))):
            button = Gtk.ToggleButton(label=title, group=group, active=name == "cpu")
            group = group or button
            button.connect("toggled", self._on_sort, name)
            sort.append(button)
        tools.append(sort)
        self.body.append(tools)

        names = box(False, 10, margin_start=6, margin_end=6)
        for text, width, align, expand in (("PID", 7, 1, False), (_("Program"), 8, 0, True), (_("User"), 8, 0, False),
                                           (_("Memory"), 8, 1, False), ("CPU", 12, 1, False)):
            names.append(label(text, "mono", "small", "dim", width_chars=width, xalign=align, hexpand=expand))
        self.body.append(names)

        self.rows: list[ProcessRow] = []
        self.list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        self.list.add_css_class("processes")
        describe(self.list, _("Processes using the most resources"))
        self.list.connect("row-activated", lambda _list, row: self.ask_to_end(row.process))
        keys = Gtk.EventControllerKey()
        keys.connect("key-pressed", self._on_key)
        self.list.add_controller(keys)
        self.body.append(Gtk.ScrolledWindow(
            child=self.list, hscrollbar_policy=Gtk.PolicyType.NEVER, min_content_height=420, vexpand=True))
        self.nothing = label(_("No matching process"), "dim", visible=False, xalign=0.5)
        self.body.append(self.nothing)

    # -- content --------------------------------------------------------

    def update(self, processes: list[ProcessInfo]) -> None:
        if processes:
            self.processes = processes
            self.refresh()

    def _order(self, process: ProcessInfo) -> tuple:
        if self.sort == "memory":
            return -process.memory, -process.cpu, process.pid
        return -process.cpu, -process.memory, process.pid

    def refresh(self) -> None:
        text = self.search.get_text().strip()
        if text:
            found = sorted((process for process in self.processes if matches(process, text)), key=self._order)
            shown = [(process, "") for process in found[:FULL_ROWS]]
        elif self.tree.get_active():
            shown = arrange_tree(self.processes, self._order, self.collapsed)[:FULL_ROWS]
        else:
            shown = [(process, "") for process in sorted(self.processes, key=self._order)[:FLAT_ROWS]]

        focused = self.list.get_focus_child()
        followed = focused.process.pid if isinstance(focused, ProcessRow) and focused.process else None
        while len(self.rows) < len(shown):
            row = ProcessRow()
            self.rows.append(row)
            self.list.append(row)
        for index, row in enumerate(self.rows):
            row.set_visible(index < len(shown))
            if index < len(shown):
                row.update(*shown[index])
        # Keyboard focus follows the process, not the position, so Delete never hits a neighbour.
        if followed is not None and focused.process.pid != followed:
            target = next((self.rows[index] for index, (process, _branch) in enumerate(shown) if process.pid == followed), None)
            if target:
                target.grab_focus()
            else:
                self.search.grab_focus()
        self.nothing.set_visible(bool(text) and not shown)
        self.set_info(f"{len(shown)}/{len(self.processes)}" if text else str(len(self.processes)))

    # -- keyboard -------------------------------------------------------

    def start_search(self) -> None:
        self.search.grab_focus()

    def focus_list(self) -> None:
        if self.rows and self.rows[0].get_visible():
            self.rows[0].grab_focus()

    def _on_stop_search(self, *_args) -> None:
        self.search.set_text("")
        self.focus_list()

    def _on_sort(self, button: Gtk.ToggleButton, name: str) -> None:
        if button.get_active():
            self.sort = name
            self.refresh()

    def _on_key(self, _controller, key: int, _code: int, state: Gdk.ModifierType) -> bool:
        if state & (Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.ALT_MASK):
            return False
        row = self.list.get_focus_child()
        process = row.process if isinstance(row, ProcessRow) else None
        name = Gdk.keyval_name(key)
        if name in {"Delete", "k"} and process:
            self.ask_to_end(process)
        elif name == "t":
            self.tree.set_active(not self.tree.get_active())
        elif name == "slash":
            self.start_search()
        elif name in {"Left", "Right"} and process and self.tree.get_active():
            (self.collapsed.add if name == "Left" else self.collapsed.discard)(process.pid)
            self.refresh()
        else:
            return False
        return True

    # -- ending processes -----------------------------------------------

    def ask_to_end(self, process: ProcessInfo | None) -> None:
        if process is None:
            return
        _ = self.window._
        # The list keeps changing underneath, so the dialog holds on to the process that was chosen.
        dialog = Adw.AlertDialog(
            heading=_("End {name}?").format(name=process.name),
            body=_("Process {pid}, started by {user}. Unsaved work in the program may be lost. Force it only if it does not respond.").format(
                pid=process.pid, user=process.user))
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("force", _("Force"))
        dialog.add_response("end", _("End process"))
        dialog.set_response_appearance("end", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_default_response("cancel")
        dialog.set_close_response("cancel")
        signals = {"end": signal.SIGTERM, "force": signal.SIGKILL}
        dialog.connect("response", lambda _dialog, response: self._end(process, signals[response]) if response in signals else None)
        dialog.present(self.window)

    def _end(self, process: ProcessInfo, number: signal.Signals) -> None:
        window, _ = self.window, self.window._
        # Process numbers are reused, so make sure it is still the same program.
        if window.app.sampler.process_started(process.pid) != process.started:
            window.show_toast(_("The process has already ended."))
            return
        try:
            os.kill(process.pid, number)
        except ProcessLookupError:
            window.show_toast(_("The process has already ended."))
        except PermissionError:
            window.show_toast(_("You do not have permission to end {name}.").format(name=process.name))
        else:
            window.show_toast(_("{name} was asked to quit.").format(name=process.name))
