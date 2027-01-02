"""Searching and arranging processes, separate from the window so it can be tested alone."""
from __future__ import annotations

from typing import Callable

from .sensors import ProcessInfo


def matches(process: ProcessInfo, text: str) -> bool:
    text = text.casefold()
    return text in process.name.casefold() or text in process.user.casefold() or process.pid == (int(text) if text.isdecimal() else -1)


def arrange_tree(processes: list[ProcessInfo], order: Callable[[ProcessInfo], tuple],
                 collapsed: set[int]) -> list[tuple[ProcessInfo, str]]:
    """Return processes parent first, each with the line art that goes before its name."""
    known = {process.pid for process in processes}
    children: dict[int, list[ProcessInfo]] = {}
    for process in sorted(processes, key=order):
        parent = process.parent if process.parent in known and process.parent != process.pid else 0
        children.setdefault(parent, []).append(process)
    rows: list[tuple[ProcessInfo, str]] = []
    # An explicit stack, because process trees can be deeper than Python likes to recurse.
    stack = [(process, "", index == 0, 0) for index, process in enumerate(reversed(children.get(0, [])))]
    seen: set[int] = set()
    while stack:
        process, indent, last, depth = stack.pop()
        if process.pid in seen:
            continue
        seen.add(process.pid)
        below = children.get(process.pid, [])
        folded = process.pid in collapsed and bool(below)
        branch = "" if depth == 0 else indent + ("└─" if last else "├─")
        rows.append((process, branch + ("[+]" if folded else "")))
        if not folded:
            deeper = "" if depth == 0 else indent + ("  " if last else "│ ")
            stack += [(child, deeper, index == 0, depth + 1) for index, child in enumerate(reversed(below))]
    return rows
