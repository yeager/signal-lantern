import socket
import subprocess
import unittest
from unittest.mock import patch

from signallantern.checks import HealthEngine
from signallantern.i18n import get_i18n


class HealthEngineTests(unittest.TestCase):
    def setUp(self):
        self.engine = HealthEngine()

    def test_networkmanager_states_are_not_substring_matched(self):
        for state, expected in [("disconnected", False), ("connected", True),
                                ("connected (site only)", True), ("connecting", False)]:
            with self.subTest(state=state):
                def command(args, timeout=3):
                    return state if "STATE" in args else None
                with patch.object(self.engine, "_default_route", return_value=(None, None)), patch.object(self.engine, "_command", side_effect=command):
                    self.assertEqual(self.engine._network_state()["connected"], expected)

    def test_pactl_failure_does_not_crash(self):
        with patch("signallantern.checks.shutil.which", side_effect=lambda n: "/usr/bin/pactl" if n == "pactl" else None), \
             patch.object(self.engine, "_command", return_value=None):
            audio = self.engine._audio_state()
        self.assertFalse(audio["server_running"])
        self.assertIsNone(audio["default_sink"])
        self.assertIsNone(audio["default_source"])

    def test_wpctl_reads_default_devices_and_mute(self):
        def command(args, timeout=3):
            if args[1] == "status":
                return "Audio"
            if args[-1] == "@DEFAULT_AUDIO_SINK@":
                return "Volume: 0.75 [MUTED]"
            if args[-1] == "@DEFAULT_AUDIO_SOURCE@":
                return "Volume: 0.50"
        with patch("signallantern.checks.shutil.which", side_effect=lambda n: "/usr/bin/wpctl" if n == "wpctl" else None), \
             patch.object(self.engine, "_command", side_effect=command):
            audio = self.engine._audio_state()
        self.assertTrue(audio["has_sinks"])
        self.assertTrue(audio["has_sources"])
        self.assertTrue(audio["output_muted"])
        self.assertFalse(audio["input_muted"])
        self.assertEqual(audio["output_volume_percent"], 75)
        self.assertEqual(audio["input_volume_percent"], 50)

    def test_dns_timeout_does_not_modify_global_socket_timeout(self):
        previous = socket.getdefaulttimeout()
        with patch("signallantern.checks.subprocess.run", side_effect=subprocess.TimeoutExpired("resolver", 2.5)):
            result = self.engine._dns_state()
        self.assertFalse(result["success"])
        self.assertEqual(socket.getdefaulttimeout(), previous)

    def test_failed_command_is_not_treated_as_success(self):
        result = subprocess.CompletedProcess(["false"], 1, stdout="error", stderr="")
        with patch("signallantern.checks.shutil.which", return_value="/usr/bin/false"), \
             patch("signallantern.checks.subprocess.run", return_value=result):
            self.assertIsNone(self.engine._command(["false"]))

    def test_swedish_diagnostic_is_in_catalog(self):
        translator = get_i18n("sv")
        self.assertNotEqual(translator.gettext("No network connection"), "No network connection")


if __name__ == "__main__":
    unittest.main()
