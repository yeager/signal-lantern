"""System tray icon using StatusNotifierItem and com.canonical.dbusmenu.

GTK 4 has no tray API, so this speaks the D-Bus protocol directly. It works in
KDE Plasma, Xfce, Cinnamon, Budgie, and in GNOME with the AppIndicator
extension (installed by default on Ubuntu).
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Callable

import cairo
from gi.repository import Gio, GLib

ITEM_PATH = "/StatusNotifierItem"
MENU_PATH = "/StatusNotifierItem/Menu"
WATCHER = "org.kde.StatusNotifierWatcher"
ITEM_IFACE = "org.kde.StatusNotifierItem"
MENU_IFACE = "com.canonical.dbusmenu"
ICON_SIZES = (22, 32, 48)

ITEM_XML = """
<node><interface name="org.kde.StatusNotifierItem">
  <property name="Category" type="s" access="read"/>
  <property name="Id" type="s" access="read"/>
  <property name="Title" type="s" access="read"/>
  <property name="Status" type="s" access="read"/>
  <property name="WindowId" type="i" access="read"/>
  <property name="IconName" type="s" access="read"/>
  <property name="IconThemePath" type="s" access="read"/>
  <property name="IconPixmap" type="a(iiay)" access="read"/>
  <property name="OverlayIconName" type="s" access="read"/>
  <property name="OverlayIconPixmap" type="a(iiay)" access="read"/>
  <property name="AttentionIconName" type="s" access="read"/>
  <property name="AttentionIconPixmap" type="a(iiay)" access="read"/>
  <property name="AttentionMovieName" type="s" access="read"/>
  <property name="ToolTip" type="(sa(iiay)ss)" access="read"/>
  <property name="ItemIsMenu" type="b" access="read"/>
  <property name="Menu" type="o" access="read"/>
  <property name="XAyatanaLabel" type="s" access="read"/>
  <property name="XAyatanaLabelGuide" type="s" access="read"/>
  <method name="Activate"><arg type="i" direction="in"/><arg type="i" direction="in"/></method>
  <method name="SecondaryActivate"><arg type="i" direction="in"/><arg type="i" direction="in"/></method>
  <method name="ContextMenu"><arg type="i" direction="in"/><arg type="i" direction="in"/></method>
  <method name="Scroll"><arg type="i" direction="in"/><arg type="s" direction="in"/></method>
  <method name="ProvideXdgActivationToken"><arg type="s" direction="in"/></method>
  <signal name="NewIcon"/><signal name="NewTitle"/><signal name="NewToolTip"/>
  <signal name="NewStatus"><arg type="s"/></signal>
  <signal name="XAyatanaNewLabel"><arg type="s"/><arg type="s"/></signal>
</interface></node>"""

MENU_XML = """
<node><interface name="com.canonical.dbusmenu">
  <property name="Version" type="u" access="read"/>
  <property name="TextDirection" type="s" access="read"/>
  <property name="Status" type="s" access="read"/>
  <property name="IconThemePath" type="as" access="read"/>
  <method name="GetLayout">
    <arg type="i" direction="in"/><arg type="i" direction="in"/><arg type="as" direction="in"/>
    <arg type="u" direction="out"/><arg type="(ia{sv}av)" direction="out"/></method>
  <method name="GetGroupProperties">
    <arg type="ai" direction="in"/><arg type="as" direction="in"/><arg type="a(ia{sv})" direction="out"/></method>
  <method name="GetProperty">
    <arg type="i" direction="in"/><arg type="s" direction="in"/><arg type="v" direction="out"/></method>
  <method name="Event">
    <arg type="i" direction="in"/><arg type="s" direction="in"/><arg type="v" direction="in"/><arg type="u" direction="in"/></method>
  <method name="EventGroup"><arg type="a(isvu)" direction="in"/><arg type="ai" direction="out"/></method>
  <method name="AboutToShow"><arg type="i" direction="in"/><arg type="b" direction="out"/></method>
  <method name="AboutToShowGroup">
    <arg type="ai" direction="in"/><arg type="ai" direction="out"/><arg type="ai" direction="out"/></method>
  <signal name="ItemsPropertiesUpdated"><arg type="a(ia{sv})"/><arg type="a(ias)"/></signal>
  <signal name="LayoutUpdated"><arg type="u"/><arg type="i"/></signal>
</interface></node>"""


@dataclass
class MenuItem:
    id: int
    label: str = ""
    action: Callable[[], None] | None = None
    separator: bool = False

    def properties(self) -> dict[str, GLib.Variant]:
        if self.separator:
            return {"type": GLib.Variant("s", "separator"), "visible": GLib.Variant("b", True)}
        return {
            # A single underscore would be read as a keyboard mnemonic.
            "label": GLib.Variant("s", self.label.replace("_", "__")),
            "enabled": GLib.Variant("b", True),
            "visible": GLib.Variant("b", True),
        }


def level_color(value: float) -> tuple[float, float, float]:
    if value >= 95:
        return 0.93, 0.27, 0.27
    if value >= 85:
        return 0.98, 0.70, 0.08
    return 0.20, 0.72, 0.60


def draw_meter_icon(size: int, values: list[float]) -> bytes:
    """Three small bars (CPU, memory, disk) as the ARGB32 bytes the protocol wants."""
    surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, size, size)
    context = cairo.Context(surface)
    gap = max(1, round(size / 11))
    width = (size - gap * (len(values) + 1)) // len(values)
    left = (size - width * len(values) - gap * (len(values) - 1)) / 2
    top, height = gap, size - 2 * gap
    for index, value in enumerate(values):
        x = left + index * (width + gap)
        # Mid grey track: visible on both dark and light panels.
        context.rectangle(x, top, width, height)
        context.set_source_rgba(0.55, 0.55, 0.58, 0.55)
        context.fill()
        filled = max(1, round(height * max(0.0, min(100.0, value)) / 100.0))
        context.rectangle(x, top + height - filled, width, filled)
        context.set_source_rgb(*level_color(value))
        context.fill()
    surface.flush()
    return to_network_argb(surface.get_data(), surface.get_stride(), size)


def to_network_argb(data, stride: int, size: int) -> bytes:
    """Cairo gives premultiplied native-endian pixels; the tray expects straight big-endian ARGB."""
    source = memoryview(data).cast("B").cast("I")
    output = bytearray()
    for row in range(size):
        for pixel in source[row * stride // 4: row * stride // 4 + size]:
            alpha = pixel >> 24
            channels = ((pixel >> 16) & 255, (pixel >> 8) & 255, pixel & 255)
            if 0 < alpha < 255:
                channels = tuple(min(255, channel * 255 // alpha) for channel in channels)
            output += bytes((alpha, *channels))
    return bytes(output)


class TrayIcon:
    def __init__(
        self,
        connection: Gio.DBusConnection,
        title: str,
        on_activate: Callable[[], None],
        on_available: Callable[[bool], None],
        on_token: Callable[[str], None] | None = None,
    ) -> None:
        self.connection = connection
        self.title = title
        self.available = False
        self._on_activate = on_activate
        self._on_available = on_available
        self._on_token = on_token
        self._label = ""
        self._guide = ""
        self._tooltip = ""
        self._icon_key: tuple[int, ...] | None = None
        self._pixmaps: list[tuple[int, int, bytes]] = []
        self._items: list[MenuItem] = []
        self._revision = 1
        self._registrations: list[int] = []
        self._watch = 0
        self.set_values([0.0, 0.0, 0.0], "", "", "")

    def start(self) -> None:
        for path, xml, call, get in (
            (ITEM_PATH, ITEM_XML, self._item_call, self._item_get),
            (MENU_PATH, MENU_XML, self._menu_call, self._menu_get),
        ):
            interface = Gio.DBusNodeInfo.new_for_xml(xml).interfaces[0]
            self._registrations.append(self.connection.register_object(path, interface, call, get, None))
        # The panel may start after us at login, or restart later, so keep watching for it.
        self._watch = Gio.bus_watch_name_on_connection(
            self.connection, WATCHER, Gio.BusNameWatcherFlags.NONE, self._watcher_appeared, self._watcher_vanished)

    def stop(self) -> None:
        if self._watch:
            Gio.bus_unwatch_name(self._watch)
            self._watch = 0
        for registration in self._registrations:
            self.connection.unregister_object(registration)
        self._registrations.clear()
        self._set_available(False)

    # -- content --------------------------------------------------------

    def set_values(self, meters: list[float], label: str, guide: str, tooltip: str) -> None:
        # Redraw only when a bar would visibly move.
        key = tuple(round(value / 4) for value in meters)
        levels = tuple(hash(level_color(value)) for value in meters)
        if (key, levels) != self._icon_key:
            self._icon_key = (key, levels)
            self._pixmaps = [(size, size, draw_meter_icon(size, meters)) for size in ICON_SIZES]
            self._emit(ITEM_PATH, ITEM_IFACE, "NewIcon", None)
        if (label, guide) != (self._label, self._guide):
            self._label, self._guide = label, guide
            self._emit(ITEM_PATH, ITEM_IFACE, "XAyatanaNewLabel", GLib.Variant("(ss)", (label, guide)))
        if tooltip != self._tooltip:
            self._tooltip = tooltip
            self._emit(ITEM_PATH, ITEM_IFACE, "NewToolTip", None)

    def set_menu(self, items: list[MenuItem]) -> None:
        previous, self._items = self._items, items
        if [item.id for item in previous] != [item.id for item in items]:
            self._revision += 1
            self._emit(MENU_PATH, MENU_IFACE, "LayoutUpdated", GLib.Variant("(ui)", (self._revision, 0)))
            return
        changed = [(new.id, {"label": new.properties()["label"]})
                   for old, new in zip(previous, items) if old.label != new.label]
        if changed:
            self._emit(MENU_PATH, MENU_IFACE, "ItemsPropertiesUpdated", GLib.Variant("(a(ia{sv})a(ias))", (changed, [])))

    def _emit(self, path: str, interface: str, signal: str, parameters: GLib.Variant | None) -> None:
        if not self._registrations:
            return
        try:
            self.connection.emit_signal(None, path, interface, signal, parameters)
        except GLib.Error:
            logging.debug("Could not emit %s", signal, exc_info=True)

    # -- registration ---------------------------------------------------

    def _watcher_appeared(self, connection: Gio.DBusConnection, _name: str, owner: str) -> None:
        connection.call(
            owner, "/StatusNotifierWatcher", WATCHER, "RegisterStatusNotifierItem",
            GLib.Variant("(s)", (connection.get_unique_name(),)), None,
            Gio.DBusCallFlags.NONE, -1, None, self._registered)

    def _registered(self, connection: Gio.DBusConnection, result: Gio.AsyncResult) -> None:
        try:
            connection.call_finish(result)
        except GLib.Error as error:
            logging.warning("The system tray refused the icon: %s", error.message)
            return
        if self._watch:
            self._set_available(True)

    def _watcher_vanished(self, _connection: Gio.DBusConnection, _name: str) -> None:
        self._set_available(False)

    def _set_available(self, available: bool) -> None:
        if available != self.available:
            self.available = available
            self._on_available(available)

    # -- org.kde.StatusNotifierItem -------------------------------------

    def _item_get(self, _connection, _sender, _path, _interface, name: str) -> GLib.Variant | None:
        if name == "IconPixmap":
            return GLib.Variant("a(iiay)", self._pixmaps)
        if name == "ToolTip":
            return GLib.Variant("(sa(iiay)ss)", ("", [], self.title, self._tooltip))
        if name in {"OverlayIconPixmap", "AttentionIconPixmap"}:
            return GLib.Variant("a(iiay)", [])
        if name == "WindowId":
            return GLib.Variant("i", 0)
        if name == "ItemIsMenu":
            return GLib.Variant("b", False)
        if name == "Menu":
            return GLib.Variant("o", MENU_PATH)
        return GLib.Variant("s", {
            "Category": "Hardware",
            "Id": "signal-lantern",
            "Title": self.title,
            "Status": "Active",
            "XAyatanaLabel": self._label,
            "XAyatanaLabelGuide": self._guide,
        }.get(name, ""))

    def _item_call(self, _connection, _sender, _path, _interface, method: str, parameters, invocation) -> None:
        if method == "ProvideXdgActivationToken" and self._on_token:
            self._on_token(parameters.unpack()[0])
        invocation.return_value(None)
        if method in {"Activate", "SecondaryActivate"}:
            self._on_activate()

    # -- com.canonical.dbusmenu -----------------------------------------

    def _menu_get(self, _connection, _sender, _path, _interface, name: str) -> GLib.Variant:
        return {
            "Version": GLib.Variant("u", 3),
            "TextDirection": GLib.Variant("s", "ltr"),
            "Status": GLib.Variant("s", "normal"),
            "IconThemePath": GLib.Variant("as", []),
        }[name]

    def _item_by_id(self, item_id: int) -> MenuItem | None:
        return next((item for item in self._items if item.id == item_id), None)

    def _node(self, item: MenuItem) -> GLib.Variant:
        return GLib.Variant("(ia{sv}av)", (item.id, item.properties(), []))

    def _activate_item(self, item_id: int, event: str) -> bool:
        item = self._item_by_id(item_id)
        if item and event == "clicked" and item.action:
            GLib.idle_add(lambda: item.action() and False)
        return item is not None

    def _menu_call(self, _connection, _sender, _path, _interface, method: str, parameters, invocation) -> None:
        arguments = parameters.unpack()
        if method == "GetLayout":
            parent, depth, _names = arguments
            if parent == 0:
                children = [self._node(item) for item in self._items] if depth != 0 else []
                layout = (0, {"children-display": GLib.Variant("s", "submenu")}, children)
            else:
                item = self._item_by_id(parent)
                layout = (parent, item.properties() if item else {}, [])
            invocation.return_value(GLib.Variant("(u(ia{sv}av))", (self._revision, layout)))
        elif method == "GetGroupProperties":
            wanted = arguments[0]
            found = [(item.id, item.properties()) for item in self._items if not wanted or item.id in wanted]
            invocation.return_value(GLib.Variant("(a(ia{sv}))", (found,)))
        elif method == "GetProperty":
            item = self._item_by_id(arguments[0])
            value = item.properties().get(arguments[1]) if item else None
            invocation.return_value(GLib.Variant("(v)", (value or GLib.Variant("s", ""),)))
        elif method == "Event":
            invocation.return_value(None)
            self._activate_item(arguments[0], arguments[1])
        elif method == "EventGroup":
            missing = [event[0] for event in arguments[0] if not self._activate_item(event[0], event[1])]
            invocation.return_value(GLib.Variant("(ai)", (missing,)))
        elif method == "AboutToShow":
            invocation.return_value(GLib.Variant("(b)", (False,)))
        else:
            invocation.return_value(GLib.Variant("(aiai)", ([], [])))
