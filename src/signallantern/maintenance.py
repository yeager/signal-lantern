"""Slow-changing facts about the computer: disk health, failed services, pending updates.

Everything is read-only and works as an ordinary user. `None` always means
"could not be determined", which is not the same as "no problems".
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import time
from dataclasses import dataclass, field
from typing import Any, Callable

DRIVE = "org.freedesktop.UDisks2.Drive"
ATA = "org.freedesktop.UDisks2.Drive.Ata"
NVME = "org.freedesktop.UDisks2.NVMe.Controller"
# ATA attributes whose normalised value counts down from 100 as an SSD wears out.
WEAR_ATTRIBUTES = {177, 202, 231, 233}
WORN_PERCENT = 90
DISK_INTERVAL = 600
SERVICE_INTERVAL = 60
UPDATE_INTERVAL = 3600


@dataclass
class DiskHealth:
    name: str
    size: int
    kind: str  # "nvme", "ssd" or "hdd"
    state: str = "unknown"  # "good", "worn", "failing" or "unknown"
    wear: float | None = None
    bad_sectors: int | None = None
    spare: int | None = None
    hours: int | None = None
    written: int | None = None
    media_errors: int | None = None
    warnings: list[str] = field(default_factory=list)


@dataclass
class FailedService:
    unit: str
    description: str
    user: bool


@dataclass
class Updates:
    packages: list[str]
    security: list[str]


def in_flatpak() -> bool:
    return os.path.exists("/.flatpak-info")


def system_disk() -> str:
    """Where to measure free space. In a sandbox "/" is a small temporary file system."""
    return os.path.expanduser("~") if in_flatpak() else "/"


def run(command: list[str], timeout: float = 10, accepted: tuple[int, ...] = (0,)) -> str | None:
    if not shutil.which(command[0]):
        return None
    try:
        result = subprocess.run(command, capture_output=True, text=True, errors="replace", timeout=timeout,
                                env={**os.environ, "LC_ALL": "C.UTF-8"})
    except (OSError, subprocess.SubprocessError):
        return None
    return result.stdout if result.returncode in accepted else None


# -- disks ----------------------------------------------------------------

def parse_disks(objects: dict[str, dict[str, dict[str, Any]]],
                attributes: Callable[[str, str], Any]) -> list[DiskHealth]:
    """`objects` is UDisks' object tree, `attributes(path, interface)` fetches SMART details or None."""
    disks = []
    for path, interfaces in sorted(objects.items()):
        drive = interfaces.get(DRIVE)
        if not drive or drive.get("Removable") or drive.get("MediaRemovable") or not drive.get("Size"):
            continue
        ata, nvme = interfaces.get(ATA), interfaces.get(NVME)
        name = (drive.get("Model") or drive.get("Id") or path.rsplit("/", 1)[-1]).strip()
        kind = "nvme" if nvme is not None else "ssd" if drive.get("RotationRate") == 0 else "hdd"
        disk = DiskHealth(name=name, size=int(drive["Size"]), kind=kind)
        if nvme is not None:
            _read_nvme(disk, nvme, attributes(path, NVME) or {})
        elif ata is not None and ata.get("SmartSupported") and ata.get("SmartEnabled"):
            _read_ata(disk, ata, attributes(path, ATA) or [])
        disks.append(disk)
    return disks


def _read_nvme(disk: DiskHealth, properties: dict[str, Any], details: dict[str, Any]) -> None:
    if not properties.get("SmartUpdated"):
        return
    disk.hours = properties.get("SmartPowerOnHours")
    # Heat is handled by the temperature warnings, and passes by itself.
    disk.warnings = [name for name in properties.get("SmartCriticalWarning", []) if name != "temperature"]
    disk.wear = details.get("percent_used")
    disk.spare = details.get("avail_spare")
    disk.written = details.get("total_data_written")
    disk.media_errors = details.get("media_errors")
    low_spare = disk.spare is not None and disk.spare < details.get("spare_thresh", 0)
    if disk.warnings or low_spare:
        disk.state = "failing"
    elif (disk.wear or 0) >= WORN_PERCENT:
        disk.state = "worn"
    else:
        disk.state = "good"


def _read_ata(disk: DiskHealth, properties: dict[str, Any], details: list[tuple]) -> None:
    if not properties.get("SmartUpdated"):
        return
    seconds = properties.get("SmartPowerOnSeconds")
    disk.hours = seconds // 3600 if seconds else None
    bad = properties.get("SmartNumBadSectors", -1)
    disk.bad_sectors = bad if bad >= 0 else None
    if disk.kind == "ssd":
        for identifier, _name, _flags, value, *_rest in details:
            if identifier in WEAR_ATTRIBUTES and 0 < value <= 100:
                disk.wear = 100 - value
                break
    if properties.get("SmartFailing"):
        disk.state = "failing"
    elif (disk.bad_sectors or 0) > 0 or (disk.wear or 0) >= WORN_PERCENT:
        disk.state = "worn"
    else:
        disk.state = "good"


def read_disks() -> list[DiskHealth] | None:
    try:
        from gi.repository import Gio, GLib
    except ImportError:
        return None
    flags, timeout = Gio.DBusCallFlags.NONE, 5000
    try:
        bus = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
        objects = bus.call_sync(
            "org.freedesktop.UDisks2", "/org/freedesktop/UDisks2", "org.freedesktop.DBus.ObjectManager",
            "GetManagedObjects", None, None, flags, timeout, None).unpack()[0]
    except GLib.Error:
        return None
    # Never interrupt with a password question, and never spin up a sleeping disk.
    options = GLib.Variant("(a{sv})", ({
        "auth.no_user_interaction": GLib.Variant("b", True), "nowakeup": GLib.Variant("b", True)},))

    def attributes(path: str, interface: str) -> Any:
        if interface == NVME:
            try:
                bus.call_sync("org.freedesktop.UDisks2", path, interface, "SmartUpdate", options, None, flags, timeout, None)
            except GLib.Error:
                pass  # the daemon's latest reading is good enough
        try:
            return bus.call_sync("org.freedesktop.UDisks2", path, interface, "SmartGetAttributes",
                                 options, None, flags, timeout, None).unpack()[0]
        except GLib.Error:
            return None

    return parse_disks(objects, attributes)


# -- services -------------------------------------------------------------

def parse_failed_units(output: str, user: bool) -> list[FailedService]:
    services = []
    for line in output.splitlines():
        parts = line.replace("●", " ").split(None, 4)
        if len(parts) >= 4 and parts[2] == "failed":
            services.append(FailedService(parts[0], parts[4].strip() if len(parts) > 4 else parts[0], user))
    return services


def read_failed_services() -> list[FailedService] | None:
    found, known = [], False
    for user in (False, True):
        command = ["systemctl", *(["--user"] if user else []), "list-units", "--state=failed", "--plain", "--no-legend", "--no-pager"]
        output = run(command)
        if output is not None:
            known = True
            found += parse_failed_units(output, user)
    return found if known else None


def service_log(service: FailedService, lines: int = 40) -> str:
    scope = ["--user"] if service.user else []
    return (run(["journalctl", *scope, "-u", service.unit, "-n", str(lines), "--no-pager", "-q", "-o", "short-iso"]) or "").strip()


# -- updates --------------------------------------------------------------

def parse_apt(output: str) -> Updates:
    packages, security = [], []
    for match in re.finditer(r"^Inst (\S+) \[[^\]]+\] \((.*)$", output, re.MULTILINE):
        packages.append(match[1])
        if "-security" in match[2] or "Debian-Security" in match[2]:
            security.append(match[1])
    return Updates(packages, security)


def parse_dnf(packages: str, security: str) -> Updates:
    def names(text: str) -> list[str]:
        found = []
        for line in text.splitlines():
            if line.startswith("Obsoleting"):
                break
            parts = line.split()
            if len(parts) == 3 and "." in parts[0] and not line.startswith(" "):
                found.append(parts[0].rpartition(".")[0])
        return found

    return Updates(names(packages), names(security))


def read_updates() -> Updates | None:
    """Uses the package lists already on disk. Nothing is downloaded or installed."""
    if shutil.which("apt-get"):
        output = run(["apt-get", "-s", "-o", "Debug::NoLocking=true", "dist-upgrade"], 60)
        return parse_apt(output) if output is not None else None
    if shutil.which("dnf"):
        packages = run(["dnf", "-q", "-C", "check-update"], 60, (0, 100))
        security = run(["dnf", "-q", "-C", "check-update", "--security"], 60, (0, 100))
        return parse_dnf(packages, security or "") if packages is not None else None
    if shutil.which("pacman"):
        output = run(["pacman", "-Qu"], 30, (0, 1))
        return Updates([line.split()[0] for line in output.splitlines() if line.strip()], []) if output is not None else None
    return None


# -- caching --------------------------------------------------------------

class Maintenance:
    """Remembers slow answers between health checks. Use from the health check thread only."""

    def __init__(self, readers: dict[str, tuple[Callable[[], Any], float]] | None = None) -> None:
        sandboxed = in_flatpak()
        self._readers = readers if readers is not None else {
            "disks": (read_disks, DISK_INTERVAL),
            # A sandbox only sees its own services and packages.
            "services": ((lambda: None) if sandboxed else read_failed_services, SERVICE_INTERVAL),
            "updates": ((lambda: None) if sandboxed else read_updates, UPDATE_INTERVAL),
        }
        self._values: dict[str, tuple[float, Any]] = {}

    def collect(self, force: bool = False) -> dict[str, Any]:
        first = not self._values
        for name, (read, interval) in self._readers.items():
            if first and name == "updates" and not force:
                continue  # takes seconds, so let the first answer reach the window without it
            stamp = self._values.get(name, (None, None))[0]
            if force or stamp is None or time.monotonic() - stamp >= interval:
                self._values[name] = (time.monotonic(), read())
        return {name: value for name, (_stamp, value) in self._values.items()}
