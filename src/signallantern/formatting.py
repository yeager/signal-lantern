"""Locale-aware number formatting shared by the window, charts and tray."""
from __future__ import annotations

import locale


def number(value: float, decimals: int = 0) -> str:
    return locale.format_string(f"%.{decimals}f", value)


def percent(value: float | None) -> str:
    return "–" if value is None else f"{value:.0f}%"


def convert_temperature(celsius: float, fahrenheit: bool) -> float:
    return celsius * 9 / 5 + 32 if fahrenheit else celsius


def temperature(celsius: float | None, fahrenheit: bool = False) -> str:
    if celsius is None:
        return "–"
    return f"{convert_temperature(celsius, fahrenheit):.0f} °{'F' if fahrenheit else 'C'}"


def size(value: float | None, suffix: str = "") -> str:
    if value is None:
        return "–"
    for unit in ("B", "kB", "MB", "GB", "TB"):
        if value < 999.5 or unit == "TB":
            break
        value /= 1000
    return f"{number(value, 1 if value < 99.95 and unit not in ('B', 'kB') else 0)} {unit}{suffix}"


def gibibytes(value: float) -> str:
    amount = value / 1024 ** 3
    return f"{number(amount, 1 if amount < 99.95 else 0)} GiB"


def rate(value: float | None) -> str:
    return size(value, "/s")


def duration(seconds: float, units: tuple[str, str, str] = ("d", "h", "min")) -> str:
    minutes = int(seconds // 60)
    days, rest = divmod(minutes, 1440)
    hours, minutes = divmod(rest, 60)
    day, hour, minute = units
    if days:
        return f"{days} {day} {hours} {hour}"
    if hours:
        return f"{hours} {hour} {minutes} {minute}"
    return f"{minutes} {minute}" if minutes else f"< 1 {minute}"
