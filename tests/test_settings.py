import os
import tempfile
import unittest
from unittest.mock import patch

from signallantern import formatting, settings
from signallantern.settings import Settings


class SettingsTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        patcher = patch.dict(os.environ, {"XDG_CONFIG_HOME": folder.name})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_round_trip_and_bad_values(self):
        stored = Settings(close_to_tray=False, history_days=30)
        stored.save()
        self.assertEqual(Settings.load(), stored)
        Settings.path().write_text('{"close_to_tray": "no", "history_days": 99999, "future": 1}')
        loaded = Settings.load()
        self.assertTrue(loaded.close_to_tray)
        self.assertEqual(loaded.history_days, 365)
        Settings.path().write_text("{broken")
        self.assertEqual(Settings.load(), Settings())

    def test_limits_and_muting(self):
        chosen = Settings(limits={"cpu": 70.0, "temp:a:b": 60.0}, muted={"x": 0.0, "y": 100.0})
        chosen.save()
        loaded = Settings.load()
        self.assertEqual(loaded, chosen)
        self.assertEqual((loaded.limit("cpu"), loaded.limit("disk")), (70.0, 90.0))
        self.assertEqual(loaded.sensor_limits(), {"a:b": 60.0})
        self.assertTrue(loaded.is_muted("x"))
        self.assertTrue(loaded.is_muted("y", now=99))
        self.assertFalse(loaded.is_muted("y", now=101))
        self.assertIsNot(Settings().limits, Settings().limits)

    def test_autostart_is_minimized(self):
        settings.set_autostart(True)
        self.assertIn(" --background\n", settings.autostart_path().read_text())
        settings.set_autostart(False)
        self.assertFalse(settings.autostart_enabled())
        settings.set_autostart(False)

    def test_old_autostart_entry_is_migrated_once(self):
        path = settings.autostart_path()
        path.parent.mkdir(parents=True)
        path.write_text("[Desktop Entry]\nExec=signal-lantern\nTerminal=false\n")
        self.assertTrue(settings.migrate_autostart())
        self.assertIn("Exec=signal-lantern --background\n", path.read_text())
        self.assertFalse(settings.migrate_autostart())

    def test_formatting(self):
        self.assertEqual(formatting.temperature(100, True), "212 °F")
        self.assertEqual(formatting.temperature(None), "–")
        self.assertEqual(formatting.rate(999_600), "1.0 MB/s")
        self.assertEqual(formatting.duration(90061), "1 d 1 h")


if __name__ == "__main__":
    unittest.main()
