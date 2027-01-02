"""User settings in a plain JSON file, and the login autostart entry."""
from __future__ import annotations

import json
import logging
import os
import shlex
import shutil
import time
from dataclasses import MISSING, asdict, dataclass, field, fields
from pathlib import Path

# A Flatpak build gets its own name, because Flathub requires the GitHub account in it.
# FLATPAK_ID alone is not enough: it is inherited when started from a terminal inside another Flatpak.
_FLATPAK_ID = os.environ.get("FLATPAK_ID") if os.path.exists("/.flatpak-info") else None
APP_ID = _FLATPAK_ID or "io.github.signallantern"
LOAD_LIMITS = {"cpu": 90.0, "memory": 90.0, "disk": 90.0}


def config_home() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")


@dataclass
class Settings:
    show_tray: bool = True
    close_to_tray: bool = True
    tray_values: bool = True
    tray_temperature: bool = False
    notifications: bool = True
    temperature_warnings: bool = True
    fahrenheit: bool = False
    history_days: int = 90
    tray_hint_shown: bool = False
    theme: str = "Lantern"
    remember_programs: bool = True
    security_updates: bool = True
    autostart: bool = False  # only used inside Flatpak, where the entry itself is out of sight
    # Warning limits by "cpu", "memory", "disk" or "temp:<sensor>". Missing means automatic.
    limits: dict[str, float] = field(default_factory=dict)
    # Muted issues and when to speak up again. 0 means never.
    muted: dict[str, float] = field(default_factory=dict)

    @classmethod
    def path(cls) -> Path:
        return config_home() / "signal-lantern" / "settings.json"

    @classmethod
    def load(cls) -> "Settings":
        settings = cls()
        try:
            stored = json.loads(cls.path().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return settings
        if isinstance(stored, dict):
            for item in fields(cls):
                value = stored.get(item.name)
                if item.default is not MISSING and type(value) is type(item.default):
                    setattr(settings, item.name, value)
                elif item.default is MISSING and isinstance(value, dict):
                    setattr(settings, item.name, {
                        key: float(number) for key, number in value.items()
                        if isinstance(number, (int, float)) and not isinstance(number, bool)})
        settings.history_days = max(7, min(365, settings.history_days))
        return settings

    def limit(self, name: str) -> float:
        return self.limits.get(name, LOAD_LIMITS[name])

    def sensor_limits(self) -> dict[str, float]:
        return {key.removeprefix("temp:"): value for key, value in self.limits.items() if key.startswith("temp:")}

    def is_muted(self, key: str, now: float | None = None) -> bool:
        until = self.muted.get(key)
        return until is not None and (until == 0 or until > (time.time() if now is None else now))

    def save(self) -> None:
        target = self.path()
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            temporary = target.with_suffix(".tmp")
            temporary.write_text(json.dumps(asdict(self), indent=2) + "\n", encoding="utf-8")
            temporary.replace(target)
        except OSError:
            logging.exception("Could not save settings")


def autostart_path() -> Path:
    return config_home() / "autostart" / f"{APP_ID}.desktop"


def launch_command() -> str:
    if shutil.which("signal-lantern"):
        return "signal-lantern"
    script = Path(__file__).resolve().parents[2] / "scripts" / "run.sh"
    return shlex.quote(str(script)) if script.exists() else "signal-lantern"


def autostart_enabled() -> bool:
    return autostart_path().exists()


def set_autostart(enabled: bool) -> None:
    target = autostart_path()
    if not enabled:
        target.unlink(missing_ok=True)
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        "[Desktop Entry]\nType=Application\nName=Signal Lantern\n"
        f"Exec={launch_command()} --background\nIcon={APP_ID}\n"
        "Terminal=false\nX-GNOME-Autostart-enabled=true\n",
        encoding="utf-8",
    )


def migrate_autostart() -> bool:
    """Entries written by 0.1.x open the window at login. Make them start minimized."""
    target = autostart_path()
    try:
        text = target.read_text(encoding="utf-8")
    except OSError:
        return False
    lines = text.splitlines()
    if "Exec=signal-lantern" not in lines:
        return False
    lines[lines.index("Exec=signal-lantern")] = "Exec=signal-lantern --background"
    try:
        target.write_text("\n".join(lines) + "\n", encoding="utf-8")
    except OSError:
        return False
    return True
