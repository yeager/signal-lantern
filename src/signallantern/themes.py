"""Colour themes: a few built in, plus any theme file written for btop."""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, replace
from pathlib import Path

Gradient = tuple[str, str, str]


@dataclass(frozen=True)
class Theme:
    name: str
    background: str = "#0d1017"
    foreground: str = "#cfd6e4"
    dim: str = "#98a2b5"
    selected: str = "#2b2130"
    accent: str = "#1f8a63"
    cpu: str = "#3f7d63"
    memory: str = "#7d7540"
    disks: str = "#7a5b3b"
    net: str = "#57589a"
    heat: str = "#7a4673"
    proc: str = "#84494f"
    cpu_title: str = "#6ee7a8"
    memory_title: str = "#f2d760"
    disks_title: str = "#f5b56b"
    net_title: str = "#a5a8ff"
    heat_title: str = "#f29be0"
    proc_title: str = "#ff9c9c"
    load: Gradient = ("#34d399", "#facc15", "#ef4444")
    temperature: Gradient = ("#38bdf8", "#a78bfa", "#fb4d6d")
    used: Gradient = ("#b4475a", "#e5636f", "#ff8f8f")
    available: Gradient = ("#a8790e", "#dba514", "#fde047")
    cached: Gradient = ("#157a96", "#2bb0cf", "#7de8fb")
    swap: Gradient = ("#4d9a4d", "#73c26d", "#b4f0a7")
    down: Gradient = ("#5154b8", "#7d80f0", "#c3c8ff")
    up: Gradient = ("#99439a", "#d966c4", "#fbc4ee")

    @property
    def dark(self) -> bool:
        return luminance(self.background) < 0.35

    def css(self) -> str:
        raised = blend(self.background, self.foreground, 0.06)
        dark = self.dark
        colors = {
            "window_bg_color": self.background, "window_fg_color": self.foreground,
            "view_bg_color": self.background, "view_fg_color": self.foreground,
            "headerbar_bg_color": self.background, "headerbar_fg_color": self.foreground,
            "headerbar_backdrop_color": self.background,
            "card_bg_color": raised, "card_fg_color": self.foreground,
            "popover_bg_color": raised, "popover_fg_color": self.foreground,
            "dialog_bg_color": blend(self.background, self.foreground, 0.03), "dialog_fg_color": self.foreground,
            "accent_bg_color": self.accent, "accent_fg_color": "#ffffff" if luminance(self.accent) < 0.4 else "#101010",
            "accent_color": readable(self.accent, self.background),
            "lantern_dim": self.dim, "lantern_selected": self.selected,
            "lantern_ok": readable("#2f9d6c", self.background), "lantern_warning": "#fbbf24" if dark else "#8a5a00",
            "lantern_critical": "#ff8080" if dark else "#b3261e",
            "lantern_warning_bg": "#4a3408" if dark else "#ffe3a3", "lantern_critical_bg": "#571d20" if dark else "#ffd0cc",
        }
        for name in ("cpu", "memory", "disks", "net", "heat", "proc"):
            colors[f"lantern_{name}"] = getattr(self, name)
            colors[f"lantern_{name}_title"] = readable(getattr(self, f"{name}_title"), self.background)
        return "".join(f"@define-color {name} {value};\n" for name, value in colors.items())


BUILTIN = (
    Theme("Lantern"),
    Theme("Lantern Light", background="#f7f8fa", foreground="#20242c", dim="#5b6474", selected="#dfe6f2", accent="#1a7f5a",
          cpu="#7cb79c", memory="#c4b66a", disks="#cfa476", net="#a3a5dc", heat="#cf9cc8", proc="#dba0a4",
          cpu_title="#146c49", memory_title="#6d5b00", disks_title="#8a4b00", net_title="#4346b0", heat_title="#8d2f7e", proc_title="#a62f38",
          load=("#1f9d6b", "#d39a00", "#d63a3a"), temperature=("#1c86c7", "#7c5ce0", "#d92f55"),
          used=("#d98893", "#cc5565", "#b0283b"), available=("#dfb04a", "#c48d0c", "#8f6400"),
          cached=("#6cb9cf", "#2492b0", "#0d6781"), swap=("#8fc78a", "#559c4f", "#2f7429"),
          down=("#9a9ce6", "#686bd6", "#4144ac"), up=("#dc9bd3", "#c25bb4", "#953588")),
    Theme("Nord", background="#2e3440", foreground="#d8dee9", dim="#a3adbf", selected="#4c566a", accent="#5e81ac",
          cpu="#5b7f86", memory="#8a7f5e", disks="#8c6b5d", net="#5f7ba3", heat="#846d8b", proc="#8d5a62",
          cpu_title="#8fbcbb", memory_title="#ebcb8b", disks_title="#d08770", net_title="#81a1c1", heat_title="#b48ead", proc_title="#e09aa2",
          load=("#a3be8c", "#ebcb8b", "#bf616a"), temperature=("#81a1c1", "#b48ead", "#d5717c"),
          used=("#8c4f58", "#bf616a", "#e09aa2"), available=("#a08a5c", "#ebcb8b", "#f5e0b3"),
          cached=("#5a7f90", "#88c0d0", "#c4e3eb"), swap=("#74886a", "#a3be8c", "#cfe0c2"),
          down=("#5e81ac", "#81a1c1", "#b9cde0"), up=("#80657b", "#b48ead", "#dcc3d7")),
    Theme("Gruvbox", background="#1d2021", foreground="#ebdbb2", dim="#a89984", selected="#3c3836", accent="#98971a",
          cpu="#6b7a2c", memory="#91702b", disks="#96562a", net="#4d7478", heat="#85596d", proc="#98423a",
          cpu_title="#b8bb26", memory_title="#fabd2f", disks_title="#fe8019", net_title="#83a598", heat_title="#d3869b", proc_title="#fb6a5a",
          load=("#98971a", "#fabd2f", "#fb4934"), temperature=("#458588", "#d3869b", "#fb4934"),
          used=("#8f1d17", "#cc241d", "#fb4934"), available=("#8f6814", "#d79921", "#fabd2f"),
          cached=("#2f6062", "#458588", "#83a598"), swap=("#5f5f10", "#98971a", "#b8bb26"),
          down=("#2f6062", "#458588", "#83a598"), up=("#74405a", "#b16286", "#d3869b")),
    Theme("Dracula", background="#282a36", foreground="#f8f8f2", dim="#a9b2d6", selected="#44475a", accent="#7d5fc2",
          cpu="#7d6ba3", memory="#3f9a5c", disks="#a87e53", net="#a34c52", heat="#a3588a", proc="#5d95a3",
          cpu_title="#bd93f9", memory_title="#50fa7b", disks_title="#ffb86c", net_title="#ff7b7b", heat_title="#ff79c6", proc_title="#8be9fd",
          load=("#50fa7b", "#f1fa8c", "#ff5555"), temperature=("#bd93f9", "#ff79c6", "#ff5555"),
          used=("#2fa84d", "#50fa7b", "#a8fdbd"), available=("#b8803f", "#ffb86c", "#ffd9ae"),
          cached=("#4fa5b8", "#8be9fd", "#c9f5fe"), swap=("#b04f87", "#ff79c6", "#ffb8e1"),
          down=("#7c5cb0", "#bd93f9", "#dfcbfd"), up=("#a8457f", "#ff79c6", "#ffb8e1")),
)


def rgb(color: str) -> tuple[float, float, float]:
    return tuple(int(color[index:index + 2], 16) / 255 for index in (1, 3, 5))


def luminance(color: str) -> float:
    linear = [part / 12.92 if part <= 0.04045 else ((part + 0.055) / 1.055) ** 2.4 for part in rgb(color)]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def blend(first: str, second: str, amount: float) -> str:
    return "#" + "".join(f"{round((a + (b - a) * amount) * 255):02x}" for a, b in zip(rgb(first), rgb(second)))


def contrast(first: str, second: str) -> float:
    high, low = sorted((luminance(first), luminance(second)), reverse=True)
    return (high + 0.05) / (low + 0.05)


def readable(color: str, background: str, target: float = 4.5) -> str:
    """Move a colour towards white or black until text in it can be read."""
    end = "#ffffff" if luminance(background) < 0.35 else "#000000"
    for step in range(21):
        candidate = blend(color, end, step / 20)
        if contrast(candidate, background) >= target:
            return candidate
    return end


def parse_color(text: str) -> str | None:
    text = text.strip()
    if re.fullmatch(r"#[0-9a-fA-F]{6}", text):
        return text.lower()
    if re.fullmatch(r"#[0-9a-fA-F]{2}", text):
        return "#" + text[1:].lower() * 3
    parts = text.split()
    if len(parts) == 3 and all(part.isdigit() and int(part) < 256 for part in parts):
        return "#" + "".join(f"{int(part):02x}" for part in parts)
    return None


def parse_btop(text: str, name: str) -> Theme | None:
    """Translate a btop theme. Anything missing falls back to the closest built-in theme."""
    found = {}
    for key, value in re.findall(r"^\s*theme\[(\w+)\]\s*=\s*[\"']?([^\"'\n]*)[\"']?", text, re.MULTILINE):
        if color := parse_color(value):
            found[key] = color
    if not found:
        return None
    light = luminance(found["main_bg"]) >= 0.35 if "main_bg" in found else False
    base = BUILTIN[1] if light else BUILTIN[0]
    background = found.get("main_bg", base.background)
    foreground = readable(found.get("main_fg", base.foreground), background)
    changes: dict[str, object] = {
        "name": name, "background": background, "foreground": foreground,
        "dim": readable(found.get("graph_text", found.get("inactive_fg", base.dim)), background),
    }
    for field, key in (("selected", "selected_bg"), ("accent", "hi_fg"), ("cpu", "cpu_box"), ("memory", "mem_box"),
                       ("disks", "mem_box"), ("net", "net_box"), ("heat", "div_line"), ("proc", "proc_box")):
        if key in found:
            changes[field] = found[key]
    # btop has one title colour for all boxes.
    if "title" in found:
        for field in ("cpu", "memory", "disks", "net", "heat", "proc"):
            changes[f"{field}_title"] = found["title"]
    for field, key in (("load", "cpu"), ("temperature", "temp"), ("used", "used"), ("available", "available"),
                       ("cached", "cached"), ("swap", "free"), ("down", "download"), ("up", "upload")):
        if start := found.get(f"{key}_start"):
            end = found.get(f"{key}_end", start)
            changes[field] = (start, found.get(f"{key}_mid", blend(start, end, 0.5)), end)
    # Text must stay readable on the selected row, whatever colour the theme uses there.
    selected = changes.get("selected", base.selected)
    for step in range(1, 11):
        if contrast(foreground, selected) >= 4.5:
            break
        selected = blend(changes.get("selected", base.selected), background, step / 10)
    changes["selected"] = selected
    return replace(base, **changes)


def theme_folders() -> list[Path]:
    config = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return [config / "signal-lantern/themes", config / "btop/themes", Path("/usr/share/btop/themes"),
            Path("/usr/local/share/btop/themes")]


def available_themes() -> dict[str, Theme]:
    """All themes by name. Files in the user's own folders win over files installed by the system."""
    themes = {theme.name: theme for theme in BUILTIN}
    for folder in theme_folders():
        try:
            files = sorted(folder.glob("*.theme"))
        except OSError:
            continue
        for path in files:
            name = path.stem.replace("_", " ").replace("-", " ").title() + " (btop)"
            if name in themes:
                continue
            try:
                theme = parse_btop(path.read_text(encoding="utf-8", errors="replace"), name)
            except OSError:
                continue
            if theme:
                themes[name] = theme
    return themes


current = BUILTIN[0]


def select(name: str) -> Theme:
    global current
    current = available_themes().get(name, BUILTIN[0])
    return current
