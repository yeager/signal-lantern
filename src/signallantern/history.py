"""Measurement history and incident log in a small local SQLite database.

One-minute averages are kept for about a week and 15-minute averages for as long
as the user wants. Use an instance from one thread only.
"""
from __future__ import annotations

import csv
import logging
import os
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path

MINUTE = 60
QUARTER = 900
FINE_RETENTION = 8 * 86400
DEFAULT_RETENTION_DAYS = 90
TARGET_POINTS = 300
# After a restart within this time an incident is treated as the same one.
RESUME_WINDOW = 600
# How many programs to remember for each minute, by processor and by memory use.
TOP_PROGRAMS = 6

SCHEMA = """
CREATE TABLE IF NOT EXISTS metrics (id INTEGER PRIMARY KEY, name TEXT UNIQUE NOT NULL);
CREATE TABLE IF NOT EXISTS fine (
    metric INTEGER NOT NULL, ts INTEGER NOT NULL, avg REAL NOT NULL, min REAL NOT NULL, max REAL NOT NULL,
    PRIMARY KEY (metric, ts)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS coarse (
    metric INTEGER NOT NULL, ts INTEGER NOT NULL, avg REAL NOT NULL, min REAL NOT NULL, max REAL NOT NULL,
    PRIMARY KEY (metric, ts)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS programs (
    ts INTEGER NOT NULL, name TEXT NOT NULL, cpu REAL NOT NULL, memory REAL NOT NULL,
    PRIMARY KEY (ts, name)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY, key TEXT NOT NULL, title TEXT NOT NULL, severity TEXT NOT NULL,
    started REAL NOT NULL, last_seen REAL NOT NULL, ended REAL);
CREATE INDEX IF NOT EXISTS events_started ON events (started);
"""


@dataclass
class Event:
    key: str
    title: str
    severity: str
    started: float
    ended: float | None


def default_path() -> Path:
    base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local/share")
    return Path(base) / "signal-lantern" / "history.db"


class History:
    def __init__(self, path: Path | str | None = None, retention_days: int = DEFAULT_RETENTION_DAYS) -> None:
        self.path = Path(path) if path else default_path()
        self.retention_days = retention_days
        self._db: sqlite3.Connection | None = None
        self._failed = False
        self._ids: dict[str, int] = {}
        self._minute: int | None = None
        self._pending: dict[str, list[float]] = {}
        self._programs: dict[str, list[float]] = {}
        self._scans = 0
        self._last_maintenance = 0

    def _open(self) -> sqlite3.Connection | None:
        if self._db or self._failed:
            return self._db
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            try:
                self._db = self._connect()
            except sqlite3.DatabaseError as error:
                if isinstance(error, sqlite3.OperationalError):
                    raise
                # Damaged file: set it aside instead of deleting it, and start fresh.
                logging.warning("History database is damaged, starting a new one: %s", error)
                self.path.replace(self.path.with_suffix(f".damaged-{int(time.time())}"))
                self._db = self._connect()
            self._resume_events(time.time())
        except (OSError, sqlite3.Error):
            logging.exception("History is unavailable")
            self._failed = True
            self._db = None
        return self._db

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path, timeout=5)
        try:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA synchronous=NORMAL")
            db.executescript(SCHEMA)
        except sqlite3.Error:
            db.close()
            raise
        return db

    def _metric_id(self, db: sqlite3.Connection, name: str) -> int:
        if name not in self._ids:
            db.execute("INSERT OR IGNORE INTO metrics (name) VALUES (?)", (name,))
            self._ids[name] = db.execute("SELECT id FROM metrics WHERE name = ?", (name,)).fetchone()[0]
        return self._ids[name]

    # -- measurements ---------------------------------------------------

    def add(self, timestamp: float, values: dict[str, float]) -> None:
        minute = int(timestamp) // MINUTE * MINUTE
        if self._minute is not None and minute != self._minute:
            self.flush()
        self._minute = minute
        for name, value in values.items():
            self._pending.setdefault(name, []).append(value)

    def add_programs(self, programs: dict[str, tuple[float, float]]) -> None:
        """Add one scan of {program: (processor percent, memory bytes)} to the current minute."""
        self._scans += 1
        for name, (cpu, memory) in programs.items():
            totals = self._programs.setdefault(name, [0.0, 0.0])
            totals[0] += cpu
            totals[1] += memory

    def _top_programs(self) -> list[tuple[str, float, float]]:
        rows = [(name, cpu / self._scans, memory / self._scans) for name, (cpu, memory) in self._programs.items()]
        chosen = sorted(rows, key=lambda row: -row[1])[:TOP_PROGRAMS] + sorted(rows, key=lambda row: -row[2])[:TOP_PROGRAMS]
        return list(dict.fromkeys(chosen))

    def flush(self) -> None:
        pending, minute = self._pending, self._minute
        programs = self._top_programs() if self._scans else []
        self._pending, self._programs, self._scans = {}, {}, 0
        db = self._open()
        if db is None or minute is None or not pending:
            return
        try:
            with db:
                db.executemany(
                    "INSERT OR REPLACE INTO fine VALUES (?, ?, ?, ?, ?)",
                    [(self._metric_id(db, name), minute, sum(v) / len(v), min(v), max(v)) for name, v in pending.items()],
                )
                db.executemany("INSERT OR REPLACE INTO programs VALUES (?, ?, ?, ?)",
                               [(minute, *program) for program in programs])
            if minute // QUARTER != self._last_maintenance:
                self._last_maintenance = minute // QUARTER
                self._maintain(db, minute)
        except sqlite3.Error:
            self._ids.clear()
            logging.exception("Could not store history")

    def _coarse_end(self, db: sqlite3.Connection) -> int:
        last = db.execute("SELECT MAX(ts) FROM coarse").fetchone()[0]
        return 0 if last is None else last + QUARTER

    def _maintain(self, db: sqlite3.Connection, now: int) -> None:
        with db:
            db.execute(
                "INSERT OR REPLACE INTO coarse "
                "SELECT metric, ts / 900 * 900, AVG(avg), MIN(min), MAX(max) FROM fine "
                "WHERE ts >= ? AND ts < ? GROUP BY metric, ts / 900",
                (self._coarse_end(db), now // QUARTER * QUARTER),
            )
            db.execute("DELETE FROM fine WHERE ts < ?", (now - FINE_RETENTION,))
            db.execute("DELETE FROM programs WHERE ts < ?", (now - FINE_RETENTION,))
            oldest = now - self.retention_days * 86400
            db.execute("DELETE FROM coarse WHERE ts < ?", (oldest,))
            db.execute("DELETE FROM events WHERE ended IS NOT NULL AND ended < ?", (oldest,))

    def query(self, names: list[str], since: float, until: float, now: float | None = None) -> tuple[int, dict[str, list[tuple[float, float, float, float]]]]:
        """Return (seconds per point, {metric: [(timestamp, average, minimum, maximum)]})."""
        span = until - since
        # Minutes are only kept for a week, so older periods need the coarse table.
        base = MINUTE if (until if now is None else now) - since <= FINE_RETENTION - 86400 else QUARTER
        since = since // base * base
        step = max(base, int(-(-span / TARGET_POINTS // base)) * base)
        result: dict[str, list[tuple[float, float, float, float]]] = {name: [] for name in names}
        db = self._open()
        if db is None:
            return step, result
        try:
            ids = {row[0]: row[1] for row in db.execute("SELECT id, name FROM metrics") if row[1] in result}
            marks = ",".join("?" * len(ids))
            if base == MINUTE:
                source = f"SELECT * FROM fine WHERE metric IN ({marks}) AND ts >= ? AND ts <= ?"
                args = [*ids, since, until]
            else:
                # The newest quarter has not been summarised yet, so add it from the fine table.
                split = self._coarse_end(db)
                source = (f"SELECT * FROM coarse WHERE metric IN ({marks}) AND ts >= ? AND ts <= ? UNION ALL "
                          f"SELECT * FROM fine WHERE metric IN ({marks}) AND ts >= ? AND ts <= ?")
                args = [*ids, since, until, *ids, max(split, since), until]
            rows = db.execute(
                f"SELECT metric, ts / {step} * {step} AS bucket, AVG(avg), MIN(min), MAX(max) "
                f"FROM ({source}) GROUP BY metric, bucket ORDER BY bucket", args)
            for metric, bucket, average, low, high in rows:
                result[ids[metric]].append((bucket + step / 2, average, low, high))
        except sqlite3.Error:
            logging.exception("Could not read history")
        return step, result

    def programs(self, since: float, until: float, limit: int = 8) -> list[tuple[str, float, float]]:
        """(program, processor percent, memory bytes) during a period, busiest first."""
        db = self._open()
        if db is None:
            return []
        since = since // MINUTE * MINUTE
        try:
            minutes = db.execute("SELECT COUNT(DISTINCT ts) FROM programs WHERE ts >= ? AND ts <= ?", (since, until)).fetchone()[0]
            if not minutes:
                return []
            # A program outside the top in some minute counts as idle then, so short bursts are not exaggerated.
            return db.execute(
                "SELECT name, SUM(cpu) / ?, MAX(memory) FROM programs WHERE ts >= ? AND ts <= ? "
                "GROUP BY name ORDER BY 2 DESC LIMIT ?", (minutes, since, until, limit)).fetchall()
        except sqlite3.Error:
            return []

    def clear_programs(self) -> None:
        self._programs, self._scans = {}, 0
        db = self._open()
        if db:
            with db:
                db.execute("DELETE FROM programs")

    def export_csv(self, target: Path | str) -> int:
        self.flush()
        db = self._open()
        if db is None:
            raise OSError("history is unavailable")
        rows = 0
        with open(target, "w", newline="", encoding="utf-8") as handle:
            writer = csv.writer(handle)
            writer.writerow(["time", "metric", "average", "minimum", "maximum"])
            oldest_fine = db.execute("SELECT MIN(ts) FROM fine").fetchone()[0]
            if oldest_fine is None:
                oldest_fine = 1 << 62
            for ts, name, average, low, high in db.execute(
                "SELECT ts, name, avg, min, max FROM ("
                "SELECT * FROM coarse WHERE ts + 900 <= ? UNION ALL SELECT * FROM fine"
                ") JOIN metrics ON metrics.id = metric ORDER BY ts, name", (oldest_fine,)):
                stamp = time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(ts))
                writer.writerow([stamp, name, round(average, 3), round(low, 3), round(high, 3)])
                rows += 1
        return rows

    def clear(self) -> None:
        self._pending, self._programs, self._scans = {}, {}, 0
        db = self._open()
        if db is None:
            return
        with db:
            for table in ("fine", "coarse", "events", "metrics", "programs"):
                db.execute(f"DELETE FROM {table}")
        self._ids.clear()
        db.execute("VACUUM")

    # -- incidents ------------------------------------------------------

    def _resume_events(self, now: float) -> None:
        with self._db as db:
            db.execute("UPDATE events SET ended = last_seen WHERE ended IS NULL AND last_seen < ?", (now - RESUME_WINDOW,))

    def record_issues(self, issues: list[tuple[str, str, str]], now: float | None = None) -> None:
        """Sync the log with the active issues, given as (key, title, severity)."""
        now = time.time() if now is None else now
        db = self._open()
        if db is None:
            return
        try:
            with db:
                active = {row[1]: row for row in db.execute("SELECT id, key, severity FROM events WHERE ended IS NULL")}
                for key, title, severity in issues:
                    row = active.pop(key, None)
                    if row is None:
                        db.execute(
                            "INSERT INTO events (key, title, severity, started, last_seen) VALUES (?, ?, ?, ?, ?)",
                            (key, title, severity, now, now))
                    else:
                        worst = "critical" if "critical" in (severity, row[2]) else severity
                        db.execute("UPDATE events SET last_seen = ?, severity = ? WHERE id = ?", (now, worst, row[0]))
                for row in active.values():
                    db.execute("UPDATE events SET ended = ? WHERE id = ?", (now, row[0]))
        except sqlite3.Error:
            logging.exception("Could not store the incident log")

    def events_between(self, since: float, until: float) -> list[Event]:
        db = self._open()
        if db is None:
            return []
        try:
            return [Event(*row) for row in db.execute(
                "SELECT key, title, severity, started, ended FROM events "
                "WHERE started <= ? AND COALESCE(ended, last_seen + 60) >= ? ORDER BY started", (until, since))]
        except sqlite3.Error:
            return []

    def events(self, limit: int = 200) -> list[Event]:
        db = self._open()
        if db is None:
            return []
        try:
            return [Event(*row) for row in db.execute(
                "SELECT key, title, severity, started, ended FROM events "
                "ORDER BY ended IS NOT NULL, started DESC, id DESC LIMIT ?", (limit,))]
        except sqlite3.Error:
            return []

    def close(self) -> None:
        self.flush()
        if self._db:
            self._db.close()
            self._db = None
