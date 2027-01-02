import csv
import tempfile
import unittest
from pathlib import Path

from signallantern.history import History

START = 1_800_000_000 // 900 * 900


class HistoryTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "sub" / "history.db"
        self.history = History(self.path)
        self.addCleanup(lambda: self.history.close())

    def fill(self, minutes, start=START):
        for minute in range(minutes):
            for second, value in ((0, 10.0), (30, 30.0)):
                self.history.add(start + minute * 60 + second, {"cpu": value})
        self.history.flush()

    def test_minute_average_and_extremes(self):
        self.fill(3)
        step, data = self.history.query(["cpu", "missing"], START, START + 3600)
        self.assertEqual(step, 60)
        self.assertEqual(data["cpu"][0], (START + 30, 20.0, 10.0, 30.0))
        self.assertEqual(len(data["cpu"]), 3)
        self.assertEqual(data["missing"], [])

    def test_month_view_includes_unsummarised_minutes_once(self):
        self.fill(40)
        end = START + 40 * 60
        step, data = self.history.query(["cpu"], end - 30 * 86400, end)
        self.assertEqual(step % 900, 0)
        self.assertEqual({point[1] for point in data["cpu"]}, {20.0})
        rows = self.history._db.execute("SELECT COUNT(*) FROM coarse").fetchone()[0]
        self.assertEqual(rows, 2)

    def test_programs_at_a_moment(self):
        self.history.add(START, {"cpu": 50.0})
        self.history.add_programs({"godot": (40.0, 2e9), "idle": (0.0, 5e9)})
        self.history.add_programs({"godot": (20.0, 2e9)})
        self.history.add(START + 60, {"cpu": 5.0})
        self.history.add_programs({"firefox": (10.0, 1e9)})
        self.history.flush()
        self.assertEqual(self.history.programs(START, START + 59)[0], ("godot", 30.0, 2e9))
        both = dict((name, cpu) for name, cpu, _memory in self.history.programs(START, START + 119))
        self.assertEqual((both["godot"], both["firefox"]), (15.0, 5.0))
        self.history.clear_programs()
        self.assertEqual(self.history.programs(START, START + 119), [])

    def test_events_at_a_moment(self):
        self.history.record_issues([("dns", "DNS is failing", "warning")], 1000)
        self.history.record_issues([], 1100)
        self.assertEqual(len(self.history.events_between(1050, 1060)), 1)
        self.assertEqual(self.history.events_between(1200, 1300), [])

    def test_old_moment_uses_coarse_data(self):
        self.fill(40)
        _step, data = self.history.query(["cpu"], START + 60, START + 120, now=START + 20 * 86400)
        self.assertEqual(len(data["cpu"]), 1)

    def test_old_data_is_removed(self):
        self.fill(20)
        self.history.retention_days = 7
        self.fill(1, START + 40 * 86400)
        for table in ("fine", "coarse"):
            oldest = self.history._db.execute(f"SELECT MIN(ts) FROM {table}").fetchone()[0]
            self.assertTrue(oldest is None or oldest >= START + 30 * 86400)

    def test_incident_lifecycle(self):
        self.history.record_issues([("dns", "DNS is failing", "warning")], 1000)
        self.history.record_issues([("dns", "DNS is failing", "critical")], 1030)
        self.history.record_issues([("dns", "DNS is failing", "warning")], 1060)
        event = self.history.events()[0]
        self.assertEqual((event.severity, event.started, event.ended), ("critical", 1000, None))
        self.history.record_issues([], 1090)
        self.assertEqual(self.history.events()[0].ended, 1090)

    def test_incident_from_earlier_session_is_closed(self):
        self.history.record_issues([("dns", "DNS is failing", "warning")], 1000)
        self.history.close()
        self.history = History(self.path)
        self.assertEqual(self.history.events()[0].ended, 1000)

    def test_damaged_file_is_set_aside(self):
        self.path.parent.mkdir()
        self.path.write_bytes(b"this is not a database" * 100)
        with self.assertLogs(level="WARNING"):
            self.fill(1)
        self.assertEqual(len(self.history.query(["cpu"], START, START + 60)[1]["cpu"]), 1)
        self.assertEqual(len(list(self.path.parent.glob("*.damaged-*"))), 1)

    def test_unwritable_location_does_not_crash(self):
        blocker = self.path.parent.parent / "file"
        blocker.write_text("")
        history = History(blocker / "history.db")
        with self.assertLogs(level="ERROR"):
            history.add(START, {"cpu": 1.0})
            history.flush()
        self.assertEqual(history.events(), [])

    def test_export_and_clear(self):
        self.fill(40)
        target = self.path.parent / "out.csv"
        self.assertEqual(self.history.export_csv(target), 40)
        with open(target, newline="", encoding="utf-8") as handle:
            self.assertEqual(next(csv.DictReader(handle))["average"], "20.0")
        self.history.clear()
        self.assertEqual(self.history.query(["cpu"], START, START + 3600)[1]["cpu"], [])
        self.fill(1)
        self.assertEqual(len(self.history.query(["cpu"], START, START + 3600)[1]["cpu"]), 1)


if __name__ == "__main__":
    unittest.main()
