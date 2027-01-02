from __future__ import annotations

import json
import logging
import sys
import time
import traceback
from collections import deque
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable

from . import __version__, formatting, settings as settings_module, themes
from .checks import HealthEngine, N_
from .history import History
from .i18n import get_i18n
from .maintenance import Maintenance, in_flatpak
from .sensors import HardwareSampler, Reading

APP_ID = settings_module.APP_ID
POLL_SECONDS = 30
SAMPLE_SECONDS = 2
# Nobody is watching the graphs, so save some power.
SAMPLE_SECONDS_HIDDEN = 5
LIVE_SECONDS = 600
# At login the network needs a moment. Without the delay we would report it as down.
LOGIN_DELAY_SECONDS = 25
# How often to note which programs use the most while nobody is watching.
PROGRAM_SCAN_SECONDS = 30

try:
    import gi

    gi.require_version("Gtk", "4.0")
    gi.require_version("Adw", "1")
    gi.require_version("Gio", "2.0")
    gi.require_version("PangoCairo", "1.0")
    from gi.repository import Adw, Gdk, Gio, GLib, Gtk
except Exception:  # pragma: no cover
    gi = None
    Adw = Gdk = Gio = GLib = Gtk = None


if gi is not None:
    from .charts import SERIES_COLORS
    from .mini import MiniWindow
    from .models import Severity, Snapshot
    from .tray import MenuItem, TrayIcon
    from .window import SignalLanternWindow

    class SignalLanternApplication(Adw.Application):
        def __init__(self) -> None:
            super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.DEFAULT_FLAGS)
            self.i18n = get_i18n()
            self._ = self.i18n.gettext
            self.settings = settings_module.Settings.load()
            self.sampler = HardwareSampler()
            self.sampler.limits = self.settings.sensor_limits()
            self.history = History(retention_days=self.settings.history_days)
            self.engine = HealthEngine(self._hot_sensors, lambda: self.settings.limits, Maintenance())
            self._checks = ThreadPoolExecutor(max_workers=1, thread_name_prefix="health-check")
            # Sampling and the database share one thread, so neither needs locking.
            self._data = ThreadPoolExecutor(max_workers=1, thread_name_prefix="measurements")
            self._refresh_pending = False
            self._sample_pending = False
            self._last_sample = 0.0
            self._stopping = False
            self._started = False
            self._start_hidden = False
            self._activation_token: str | None = None
            self._last_program_scan = float("-inf")
            self._colors: Gtk.CssProvider | None = None
            # Latest response time and packet loss, repeated in every reading until the next check.
            self.quality: dict[str, float] = {}
            self.window: SignalLanternWindow | None = None
            self.mini: MiniWindow | None = None
            self.tray: TrayIcon | None = None
            self.snapshot: Snapshot | None = None
            self.reading: Reading | None = None
            self.live: dict[str, deque[tuple[float, float]]] = {}
            self.known_metrics: set[str] = set()
            self.notification_state: dict[str, str] = {}
            self.last_status_signature: tuple[str, tuple[str, ...]] | None = None
            self.last_change_summary: dict[str, list[str]] = {"new": [], "resolved": []}

            self.add_main_option("background", ord("b"), GLib.OptionFlags.NONE, GLib.OptionArg.NONE,
                                 self._("Start minimized, without opening the window"), None)
            self.add_main_option("version", 0, GLib.OptionFlags.NONE, GLib.OptionArg.NONE,
                                 self._("Show the version and exit"), None)
            for name, callback, keys in (
                ("check-now", lambda: self.refresh(force=True), ["<Primary>r"]),
                ("copy-diagnostics", self.copy_diagnostics, ["<Primary><Shift>c"]),
                ("show-window", self.show_window, []),
                ("hide-window", self.hide_window, []),
                ("close-window", self._close_windows, ["<Primary>w"]),
                ("mini-window", self.toggle_mini, ["<Primary>m"]),
                ("search", self._search_processes, ["<Primary>f"]),
                ("unmute-all", self.unmute_all, []),
                ("preferences", lambda: self._with_window(SignalLanternWindow.show_preferences), ["<Primary>comma"]),
                ("shortcuts", lambda: self._with_window(SignalLanternWindow.show_shortcuts), ["<Primary>question"]),
                ("about", lambda: self._with_window(SignalLanternWindow.show_about), []),
                ("export-history", self.export_history, []),
                ("quit", self.quit, ["<Primary>q"]),
            ):
                action = Gio.SimpleAction.new(name, None)
                action.connect("activate", lambda _action, _parameter, run=callback: run())
                self.add_action(action)
                if keys:
                    self.set_accels_for_action(f"app.{name}", keys)

            mute = Gio.SimpleAction.new("mute", GLib.VariantType.new("(sd)"))
            mute.connect("activate", lambda _action, parameter: self.mute(*parameter.unpack()))
            self.add_action(mute)

        # -- life cycle -------------------------------------------------

        def do_handle_local_options(self, options: GLib.VariantDict) -> int:
            if options.contains("version"):
                print(f"Signal Lantern {__version__}")
                return 0
            self._start_hidden = options.contains("background")
            try:
                self.register(None)
            except GLib.Error as error:
                print(error.message, file=sys.stderr)
                return 1
            # Already running: a background start must not pop up its window.
            if self._start_hidden and self.get_is_remote():
                return 0
            return -1

        def do_startup(self) -> None:
            Adw.Application.do_startup(self)
            provider = Gtk.CssProvider()
            provider.load_from_path(str(Path(__file__).with_name("style.css")))
            display = Gdk.Display.get_default()
            Gtk.StyleContext.add_provider_for_display(display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
            self._colors = Gtk.CssProvider()
            Gtk.StyleContext.add_provider_for_display(display, self._colors, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION + 1)
            self._apply_theme()
            Gtk.IconTheme.get_for_display(display).add_search_path(str(Path(__file__).with_name("icons")))
            source_icons = Path(__file__).resolve().parents[2] / "data"
            if (source_icons / "io.github.signallantern.svg").exists():
                Gtk.IconTheme.get_for_display(display).add_search_path(str(source_icons))
            settings_module.migrate_autostart()

        def _apply_theme(self) -> None:
            theme = themes.select(self.settings.theme)
            self.get_style_manager().set_color_scheme(
                Adw.ColorScheme.FORCE_DARK if theme.dark else Adw.ColorScheme.FORCE_LIGHT)
            legend = "".join(f".legend-dot.series-{index} {{ background: {color}; }}\n"
                             for index, color in enumerate(SERIES_COLORS[theme.dark]))
            self._colors.load_from_string(theme.css() + legend)

        def do_activate(self) -> None:
            first = not self._started
            hidden = first and self._start_hidden
            if first:
                self._started = True
                # Keep running without a window. We always quit explicitly.
                self.hold()
                if self.settings.show_tray:
                    self._start_tray()
                self._sample()
                GLib.timeout_add_seconds(SAMPLE_SECONDS, self._on_sample_timer)
                GLib.timeout_add_seconds(LOGIN_DELAY_SECONDS if hidden else 0, self._start_checks)
            if not hidden:
                self.show_window()

        def _start_checks(self) -> bool:
            self.refresh()
            GLib.timeout_add_seconds(POLL_SECONDS, self._on_check_timer)
            return False

        def do_shutdown(self) -> None:
            self._stopping = True
            if self.tray:
                self.tray.stop()
            self._checks.shutdown(wait=False, cancel_futures=True)
            try:
                self._data.submit(self.history.close)
            finally:
                self._data.shutdown(wait=True)
            Adw.Application.do_shutdown(self)

        def show_window(self) -> None:
            if self.window is None:
                self.window = SignalLanternWindow(self)
                if self.snapshot:
                    self.window.update_snapshot(self.snapshot, self.last_change_summary)
            if self._activation_token:
                self.window.set_startup_id(self._activation_token)
                self._activation_token = None
            if self.mini:
                self.mini.set_visible(False)
            self.window.present()
            self.window.refresh_page()

        def _close_windows(self) -> None:
            window = self.mini if self.mini and self.mini.get_visible() else self.window
            if window and window.get_visible():
                window.close()

        def _search_processes(self) -> None:
            self.show_window()
            self.window.stack.set_visible_child_name("overview")
            self.window.process_frame.start_search()

        def toggle_mini(self) -> None:
            if self.mini and self.mini.get_visible():
                self.show_window()
                return
            if self.mini is None:
                self.mini = MiniWindow(self)
            self._update_mini()
            self.mini.present()
            if self.window:
                self.window.set_visible(False)

        def _update_mini(self) -> None:
            if self.reading and self.mini:
                issues = self.snapshot.issues if self.snapshot else []
                state = "state-ok" if not issues else (
                    "state-critical" if issues[0].severity == Severity.CRITICAL else "state-warning")
                self.mini.update(self.reading, state)

        @property
        def any_window_visible(self) -> bool:
            return any(window is not None and window.get_visible() for window in (self.window, self.mini))

        def _with_window(self, show: Callable[[SignalLanternWindow], None]) -> None:
            self.show_window()
            show(self.window)

        def hide_window(self) -> None:
            if not self.any_window_visible or not self.tray_available:
                return
            for window in (self.window, self.mini):
                if window:
                    window.set_visible(False)
            if not self.settings.tray_hint_shown:
                self.settings.tray_hint_shown = True
                self.settings.save()
                hint = Gio.Notification.new(self._("Signal Lantern is still running"))
                hint.set_body(self._("You find it in the system tray. Choose Quit in its menu to close it completely."))
                hint.set_default_action("app.show-window")
                self.send_notification("tray-hint", hint)

        def on_window_close(self) -> bool:
            """Return True when the window was hidden instead of closed."""
            if self.settings.close_to_tray and self.tray_available:
                self.hide_window()
                return True
            self.quit()
            return False

        # -- measurements -----------------------------------------------

        def _run(self, work: Callable[[], Any], done: Callable[[Any], None] | None = None) -> None:
            """Run `work` on the measurement thread and `done` with its result on the main thread."""
            if self._stopping:
                return

            def finish(future: Future) -> bool:
                if self._stopping:
                    return False
                try:
                    result = future.result()
                except Exception:
                    logging.exception("Background work failed")
                    result = None
                if done:
                    done(result)
                return False

            self._data.submit(work).add_done_callback(lambda future: GLib.idle_add(finish, future))

        def _on_sample_timer(self) -> bool:
            if self.any_window_visible or time.monotonic() - self._last_sample >= SAMPLE_SECONDS_HIDDEN - 0.5:
                self._sample()
            return True

        def _sample(self) -> None:
            if self._sample_pending:
                return
            self._sample_pending = True
            self._last_sample = time.monotonic()

            visible = self.window is not None and self.window.get_visible()

            remember = self.settings.remember_programs
            # Listing every process costs the most, so do it rarely when nobody is looking.
            scan = visible or remember and time.monotonic() - self._last_program_scan >= PROGRAM_SCAN_SECONDS
            if scan:
                self._last_program_scan = time.monotonic()
            quality = self.quality

            def work() -> Reading:
                reading = self.sampler.sample(processes=scan)
                reading.values.update(quality)
                self.history.add(reading.timestamp, reading.values)
                if remember and reading.processes_measured:
                    programs: dict[str, tuple[float, float]] = {}
                    for process in reading.processes:
                        cpu, memory = programs.get(process.name, (0.0, 0.0))
                        programs[process.name] = cpu + process.cpu, memory + process.memory
                    self.history.add_programs(programs)
                return reading

            self._run(work, self._on_reading)

        def _on_reading(self, reading: Reading | None) -> None:
            self._sample_pending = False
            if reading is None:
                return
            self.reading = reading
            self.known_metrics |= reading.values.keys()
            for name, value in reading.values.items():
                if name.startswith("temp:"):
                    continue
                buffer = self.live.setdefault(name, deque())
                # The clock can jump backwards, for example when time is synced at boot.
                if buffer and buffer[-1][0] > reading.timestamp:
                    buffer.clear()
                buffer.append((reading.timestamp, value))
                while buffer[0][0] < reading.timestamp - LIVE_SECONDS:
                    buffer.popleft()
            if self.window and self.window.get_visible():
                self.window.update_reading(reading)
            if self.mini and self.mini.get_visible():
                self._update_mini()
            self._update_tray()

        def main_temperature(self, reading: Reading) -> tuple[str, str] | None:
            for metric, name in (("temp_cpu", N_("Processor")), ("temp_gpu", N_("Graphics")), ("temp_disk", N_("Disk"))):
                if metric in reading.values:
                    return metric, name
            return None

        def _hot_sensors(self) -> list[dict[str, Any]]:
            return self.sampler.hot_sensors() if self.settings.temperature_warnings else []

        def load_history(self, metrics: list[str], start: float, end: float, done: Callable[[Any], None]) -> None:
            def work():
                self.history.flush()
                return self.history.query(metrics, start, end)

            self._run(work, done)

        def load_moment(self, metrics: list[str], start: float, end: float, done: Callable[[Any], None]) -> None:
            def work():
                self.history.flush()
                _step, data = self.history.query(metrics, start, end, time.time())
                return data, self.history.programs(start, end), self.history.events_between(start, end)

            self._run(work, done)

        def run_check(self, work: Callable[[], Any], done: Callable[[Any], None]) -> None:
            """Run something slow on the health check thread."""
            def finish(future: Future) -> bool:
                if not self._stopping:
                    try:
                        done(future.result())
                    except Exception:
                        logging.exception("Background work failed")
                return False

            self._checks.submit(work).add_done_callback(lambda future: GLib.idle_add(finish, future))

        def load_events(self, done: Callable[[Any], None]) -> None:
            self._run(self.history.events, done)

        def clear_history(self) -> None:
            def done(_result) -> None:
                if self.window:
                    self.window.show_toast(self._("History deleted."))
                    self.window.refresh_page()

            self._run(self.history.clear, done)

        def export_history(self) -> None:
            self.show_window()
            dialog = Gtk.FileDialog(title=self._("Export history"),
                                    initial_name=f"signal-lantern-{time.strftime('%Y-%m-%d')}.csv")

            def chosen(_dialog, result) -> None:
                try:
                    target = dialog.save_finish(result).get_path()
                except GLib.Error:
                    return
                if target:
                    self._run(lambda: self.history.export_csv(target), exported)

            def exported(rows) -> None:
                self.window.show_toast(self._("The history could not be exported.") if rows is None else self._("History exported."))

            dialog.save(self.window, None, chosen)

        # -- settings ---------------------------------------------------

        def change_setting(self, name: str, value: Any) -> None:
            if getattr(self.settings, name) == value:
                return
            setattr(self.settings, name, value)
            self.settings.save()
            if name == "show_tray":
                self._start_tray() if value else self._stop_tray()
            elif name == "history_days":
                self._run(lambda: setattr(self.history, "retention_days", value))
            elif name == "theme":
                self._apply_theme()
            elif name == "remember_programs" and not value:
                self._run(self.history.clear_programs)
            self._update_tray()
            if self.window:
                self.window.refresh_page()

        def set_limit(self, name: str, value: float | None) -> None:
            if value is None:
                self.settings.limits.pop(name, None)
            else:
                self.settings.limits[name] = value
            self.settings.save()
            self.sampler.limits = self.settings.sensor_limits()
            self._sample()

        def mute(self, key: str, seconds: float) -> None:
            self.settings.muted[key] = time.time() + seconds if seconds else 0.0
            self._apply_mutes()

        def unmute_all(self) -> None:
            self.settings.muted.clear()
            self._apply_mutes()

        def _apply_mutes(self) -> None:
            self.settings.save()
            if not self.snapshot:
                return
            self.snapshot.issues += self.snapshot.muted
            self._hide_muted(self.snapshot)
            if self.window:
                self.window.update_snapshot(self.snapshot, {"new": [], "resolved": []})
            self._update_tray()
            self._notify(self.snapshot)

        def _hide_muted(self, snapshot: Snapshot) -> None:
            now = time.time()
            expired = [key for key, until in self.settings.muted.items() if until and until <= now]
            for key in expired:
                del self.settings.muted[key]
            if expired:
                self.settings.save()
            order = {Severity.CRITICAL: 0, Severity.WARNING: 1, Severity.HEALTHY: 2}
            issues = sorted(snapshot.issues, key=lambda issue: order[issue.severity])
            snapshot.muted = [issue for issue in issues if self.settings.is_muted(issue.key, now)]
            snapshot.issues = [issue for issue in issues if not self.settings.is_muted(issue.key, now)]
            snapshot.status_line = self.engine.status_line(snapshot.issues)

        def autostart_enabled(self) -> bool:
            return self.settings.autostart if in_flatpak() else settings_module.autostart_enabled()

        def _request_portal_autostart(self, enabled: bool) -> None:
            """Inside Flatpak the desktop portal writes the autostart entry for us."""
            options = {
                "reason": GLib.Variant("s", self._("Watch the computer's health from the system tray")),
                "autostart": GLib.Variant("b", enabled),
                "commandline": GLib.Variant("as", ["signal-lantern", "--background"]),
            }

            def done(connection, result) -> None:
                try:
                    connection.call_finish(result)
                except GLib.Error:
                    logging.exception("The background portal failed")
                    if self.window:
                        self.window.show_toast(self._("Autostart could not be changed."))
                    return
                self.settings.autostart = enabled
                self.settings.save()

            self.get_dbus_connection().call(
                "org.freedesktop.portal.Desktop", "/org/freedesktop/portal/desktop", "org.freedesktop.portal.Background",
                "RequestBackground", GLib.Variant("(sa{sv})", ("", options)), None, Gio.DBusCallFlags.NONE, -1, None, done)

        def set_autostart(self, enabled: bool) -> None:
            if in_flatpak():
                self._request_portal_autostart(enabled)
                return
            try:
                settings_module.set_autostart(enabled)
            except OSError:
                logging.exception("Could not change autostart")
                if self.window:
                    self.window.show_toast(self._("Autostart could not be changed."))

        # -- system tray ------------------------------------------------

        @property
        def tray_available(self) -> bool:
            return self.tray is not None and self.tray.available

        def _start_tray(self) -> None:
            connection = self.get_dbus_connection()
            if self.tray or connection is None:
                return
            self.tray = TrayIcon(connection, "Signal Lantern", self.toggle_window, self._on_tray_available, self._on_token)
            self._update_tray()
            self.tray.start()

        def _stop_tray(self) -> None:
            if self.tray:
                tray, self.tray = self.tray, None
                tray.stop()
                # Without an icon a hidden window would be out of reach.
                if self.window and not self.any_window_visible:
                    self.show_window()

        def _on_token(self, token: str) -> None:
            self._activation_token = token

        def _on_tray_available(self, available: bool) -> None:
            if self.window:
                self.window.set_tray_available(available)

        def toggle_window(self) -> None:
            if any(window and window.get_visible() and window.is_active() for window in (self.window, self.mini)):
                self.hide_window()
            else:
                self.show_window()

        def _update_tray(self) -> None:
            if not self.tray:
                return
            values = self.reading.values if self.reading else {}
            cpu, memory, disk = (values.get(name) for name in ("cpu", "memory", "disk"))
            parts = [("CPU", formatting.percent(cpu)), (self._("Memory"), formatting.percent(memory)),
                     (self._("Disk"), formatting.percent(disk))]
            source = self.main_temperature(self.reading) if self.reading else None
            heat = formatting.temperature(values[source[0]], self.settings.fahrenheit) if source else None
            label = ""
            if self.settings.tray_values:
                shown = parts + ([("", heat)] if heat and self.settings.tray_temperature else [])
                label = "  ".join(f"{name} {value}".strip() for name, value in shown)
            # The guide reserves room for the widest text, so the panel does not jump around.
            guide = "".join("8" if character.isdigit() else character for character in label).replace(" 8%", " 88%")
            lines = [f"{name}: {value}" for name, value in parts]
            if heat:
                lines.append(self._("Temperature") + f": {heat}")
            status = self._(self.snapshot.status_line) if self.snapshot else ""
            self.tray.set_values([cpu or 0, memory or 0, disk or 0], label, guide, "\n".join(filter(None, [status, *lines])))

            items = [MenuItem(1, status or self._("Checking your system…"), self.show_window), MenuItem(2, separator=True)]
            items += [MenuItem(10 + index, line, self.show_window) for index, line in enumerate(lines)]
            items += [
                MenuItem(20, separator=True),
                MenuItem(21, self._("Open Signal Lantern"), self.show_window),
                MenuItem(26, self._("Mini window"), self.toggle_mini),
                MenuItem(22, self._("Check again now"), lambda: self.refresh(force=True)),
                MenuItem(23, self._("Preferences"), lambda: self._with_window(SignalLanternWindow.show_preferences)),
                MenuItem(24, separator=True),
                MenuItem(25, self._("Quit"), self.quit),
            ]
            self.tray.set_menu(items)

        # -- health checks ----------------------------------------------

        def _on_check_timer(self) -> bool:
            self.refresh()
            return True

        def copy_diagnostics(self) -> None:
            if not self.snapshot or not self.window:
                return
            payload = {
                "version": __version__,
                "checked_at": self.snapshot.checked_at,
                "status_line": self.snapshot.status_line,
                "metrics": self.snapshot.metrics,
                "issues": [
                    {
                        "key": issue.key,
                        "severity": issue.severity.value,
                        "title": issue.title,
                        "details": issue.details,
                    }
                    for issue in self.snapshot.issues
                ],
                "muted": [issue.key for issue in self.snapshot.muted],
                "raw": self.snapshot.raw,
            }
            if self.reading:
                payload["temperatures"] = [
                    {"sensor": f"{sensor.chip} / {sensor.label}", "celsius": round(sensor.value, 1), "limit": sensor.critical}
                    for sensor in self.reading.temperatures
                ]
                payload["fans"] = [{"fan": f"{fan.chip} / {fan.label}", "rpm": fan.rpm} for fan in self.reading.fans]
            self.window.get_clipboard().set(json.dumps(payload, indent=2, ensure_ascii=False, default=vars))
            self.window.show_toast(self._("Diagnostics copied to the clipboard."))

        def refresh(self, force: bool = False) -> None:
            if self._refresh_pending or self._stopping:
                return
            self._refresh_pending = True
            future = self._checks.submit(self.engine.collect, force)
            future.add_done_callback(lambda result: GLib.idle_add(self._finish_refresh, result))

        def _finish_refresh(self, future: Future) -> bool:
            self._refresh_pending = False
            if self._stopping:
                return False
            try:
                snapshot = future.result()
            except Exception:
                logging.exception("Health check failed")
                if self.window:
                    self.window.show_toast(self._("The health check failed. Please try again."))
                return False
            dns = snapshot.raw["dns"]
            self.quality = {name: value for name, value in (
                ("latency", dns.get("public_latency_ms")), ("loss", dns.get("loss_now"))) if value is not None}
            if not self.settings.security_updates:
                snapshot.issues = [issue for issue in snapshot.issues if issue.key != "security_updates"]
            issues = [(issue.key, issue.title, issue.severity.value) for issue in snapshot.issues]
            self._hide_muted(snapshot)
            previous_snapshot = self.snapshot
            self.snapshot = snapshot
            self.last_change_summary = self._summarize_changes(previous_snapshot, snapshot)
            self._announce_status_change(snapshot)
            if "updates" not in snapshot.raw:
                GLib.timeout_add(500, lambda: self.refresh() or False)
            self._run(lambda: self.history.record_issues(issues))
            if self.window:
                self.window.update_snapshot(snapshot, self.last_change_summary)
            self._update_tray()
            self._notify(snapshot)
            return False

        def _announce_status_change(self, snapshot: Snapshot) -> None:
            status_signature = (
                snapshot.status_line,
                tuple(issue.key for issue in snapshot.issues),
            )
            if self.last_status_signature is None:
                self.last_status_signature = status_signature
                return
            if self.last_status_signature == status_signature:
                return
            if self.window and self.window.get_visible():
                parts = []
                if self.last_change_summary["new"]:
                    parts.append(self._("New issues") + f": {len(self.last_change_summary['new'])}")
                if self.last_change_summary["resolved"]:
                    parts.append(self._("Resolved issues") + f": {len(self.last_change_summary['resolved'])}")
                toast = self._(snapshot.status_line)
                if parts:
                    toast += " • " + ", ".join(parts)
                self.window.show_toast(toast)
            self.last_status_signature = status_signature

        def _summarize_changes(
            self,
            previous_snapshot: Snapshot | None,
            snapshot: Snapshot,
        ) -> dict[str, list[str]]:
            if previous_snapshot is None:
                return {"new": [], "resolved": []}
            previous = {issue.key: self._(issue.title) for issue in previous_snapshot.issues}
            current = {issue.key: self._(issue.title) for issue in snapshot.issues}
            return {
                "new": [current[key] for key in current.keys() - previous.keys()],
                "resolved": [previous[key] for key in previous.keys() - current.keys()],
            }

        def _notify(self, snapshot: Snapshot) -> None:
            active_keys = {issue.key for issue in snapshot.issues}
            for stale_key in list(self.notification_state):
                if stale_key not in active_keys:
                    del self.notification_state[stale_key]
                    self.withdraw_notification(stale_key)

            for issue in snapshot.issues:
                state = f"{issue.severity.value}:{issue.meaning}"
                if self.notification_state.get(issue.key) == state:
                    continue
                self.notification_state[issue.key] = state
                if not self.settings.notifications:
                    continue
                notification = Gio.Notification.new(f"Signal Lantern: {self._(issue.title)}")
                notification.set_body(self._(issue.notification_body or issue.meaning))
                notification.set_priority(
                    Gio.NotificationPriority.URGENT if issue.severity == Severity.CRITICAL else Gio.NotificationPriority.NORMAL
                )
                notification.set_default_action("app.show-window")
                self.send_notification(issue.key, notification)


def main() -> int:
    if gi is None:
        print(
            "Signal Lantern needs PyGObject, GTK 4, and libadwaita 1.5 or newer installed.\n"
            "Ubuntu/Debian: sudo apt install python3-gi python3-gi-cairo gir1.2-gtk-4.0 gir1.2-adw-1"
        )
        return 2

    try:
        return SignalLanternApplication().run(sys.argv)
    except Exception:  # pragma: no cover
        traceback.print_exc()
        return 1
