import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import fake_sysfs
from signallantern.checks import HealthEngine
from signallantern.sensors import HardwareSampler, limits_for, parse_nvidia


class SensorTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        fake_sysfs.build(self.root)
        self.sampler = HardwareSampler(sys_root=self.root)
        patcher = patch("signallantern.sensors.shutil.which", return_value=None)
        patcher.start()
        self.addCleanup(patcher.stop)

    def chip(self, name):
        return self.root / "class/hwmon" / name

    def test_reads_and_sorts_real_sensors(self):
        reading = self.sampler.sample(1000)
        labels = [(sensor.category, sensor.label) for sensor in reading.temperatures]
        self.assertEqual(labels[0], ("cpu", "Tctl"))
        self.assertIn(("network", "temp1"), labels)
        self.assertEqual(reading.values["temp_cpu"], 58.2)
        self.assertEqual(reading.values["temp_gpu"], 52)
        self.assertEqual(reading.values["temp_disk"], 41.8)
        self.assertEqual(reading.values["gpu"], 23)

    def test_unconnected_inputs_are_ignored(self):
        labels = {sensor.label for sensor in self.sampler.sample(1000).temperatures}
        self.assertNotIn("CPUTIN", labels)
        self.assertNotIn("AUXTIN0", labels)

    def test_bogus_nvme_limit_is_not_used(self):
        self.assertEqual(limits_for("disk", 65261.0, None), (70.0, 80.0))
        self.assertEqual(limits_for("disk", 82.0, 85.0), (82.0, 83.0))
        self.assertEqual(limits_for("system", 80.0, 90.0), (None, None))

    def test_empty_fan_headers_are_hidden(self):
        fans = {fan.label: fan.rpm for fan in self.sampler.sample(1000).fans}
        self.assertEqual(fans["CPU Fan"], 1180)
        self.assertEqual(fans["fan3"], 742)
        self.assertEqual(len(fans), 3)  # plus the idle graphics fan

    def test_sleeping_gpu_is_not_woken(self):
        power = self.root / "devices/0000:0a:00.0/power"
        power.mkdir()
        (power / "runtime_status").write_text("suspended")
        self.assertNotIn("temp_gpu", self.sampler.sample(1000).values)

    def test_keys_survive_renumbered_hwmon(self):
        before = {sensor.key for sensor in self.sampler.sample(1000).temperatures}
        self.chip("hwmon0").rename(self.chip("hwmon7"))
        self.assertEqual(before, {sensor.key for sensor in self.sampler.sample(1002).temperatures})

    def test_rates_count_hardware_only(self):
        self.sampler.sample(1000)
        for name in ("eth0", "virbr0"):
            (self.root / f"class/net/{name}/statistics/rx_bytes").write_text("21000")
        (self.root / "block/nvme0n1/stat").write_text("0 0 300 0 0 0 200 0 0 0 0")
        values = self.sampler.sample(1002).values
        self.assertEqual(values["net_down"], 10000)
        self.assertEqual(values["disk_read"], 200 * 512 / 2)
        self.assertEqual(values["disk_write"], 0)

    def test_counter_reset_gives_no_negative_rate(self):
        self.sampler.sample(1000)
        (self.root / "class/net/eth0/statistics/rx_bytes").write_text("5")
        self.assertNotIn("net_down", self.sampler.sample(1002).values)

    def test_heat_must_last_before_it_is_reported(self):
        source = self.chip("hwmon1") / "temp1_input"
        source.write_text("95000")
        for now in range(1000, 1029, 2):
            self.sampler.sample(now)
        self.assertEqual(self.sampler.hot_sensors(), [])
        source.write_text("99000")
        self.sampler.sample(1030)
        source.write_text("91000")  # slightly below the limit, but inside the margin
        self.sampler.sample(1032)
        hot = self.sampler.hot_sensors()
        self.assertEqual(len(hot), 1)
        self.assertTrue(hot[0]["critical"])
        source.write_text("60000")
        self.sampler.sample(1034)
        self.assertEqual(self.sampler.hot_sensors(), [])

    def test_hot_sensor_becomes_an_issue(self):
        hot = [{"name": "k10temp · Tctl", "value": 96.0, "warning": 92.0, "critical": False}]
        engine = HealthEngine(lambda: hot)
        issues = {issue.key: issue for issue in engine.collect().issues}
        self.assertEqual(issues["high_temperature"].severity.value, "warning")

    def test_process_names_with_parentheses(self):
        proc = self.root / "proc"
        folder = proc / "42"
        folder.mkdir(parents=True)

        def write(ticks, total):
            (folder / "stat").write_text("42 (odd) name (x)) S " + " ".join(["1"] * 10) + f" {ticks} 0 0 0 20 0 1 0 777 1000 50 0")
            (proc / "stat").write_text(f"cpu {total} 0 0 0 0 0 0 0\n")

        sampler = HardwareSampler(sys_root=self.root, proc_root=proc)
        write(0, 100)
        sampler.sample(1000, processes=True)
        write(50, 300)
        process = sampler.sample(1002, processes=True).processes[0]
        self.assertEqual((process.name, process.started, process.cpu), ("odd) name (x)", 777, 25.0))
        self.assertEqual(sampler.process_started(42), 777)
        self.assertIsNone(sampler.process_started(43))

    def test_own_limit_replaces_automatic_one(self):
        key = next(sensor.key for sensor in self.sampler.sample(1000).temperatures if sensor.label == "SYSTIN")
        self.sampler.limits = {key: 30.0}
        for now in range(1002, 1036, 2):
            self.sampler.sample(now)
        self.assertEqual([(hot["warning"], hot["critical"]) for hot in self.sampler.hot_sensors()], [(30.0, False)])

    def test_battery_and_power(self):
        battery = self.root / "class/power_supply/BAT0"
        battery.mkdir(parents=True)
        for name, value in (("capacity", 50), ("charge_full", 4000), ("charge_full_design", 5000), ("cycle_count", 210),
                            ("current_now", 1_500_000), ("voltage_now", 12_000_000), ("status", "Discharging")):
            (battery / name).write_text(str(value))
        package = self.root / "class/powercap/intel-rapl:0"
        package.mkdir(parents=True)
        (package / "max_energy_range_uj").write_text("100000000")
        (package / "energy_uj").write_text("90000000")
        reading = self.sampler.sample(1000)
        self.assertEqual((round(reading.battery.wear), reading.battery.cycles), (20, 210))
        self.assertEqual(reading.values["power_system"], 18)
        self.assertNotIn("power_cpu", reading.values)
        (package / "energy_uj").write_text("10000000")  # wrapped around
        (battery / "status").write_text("Charging")
        values = self.sampler.sample(1002).values
        self.assertEqual(values["power_cpu"], 10)
        self.assertNotIn("power_system", values)

    def test_nvidia_output(self):
        sensors, load, power = parse_nvidia("0, NVIDIA GeForce RTX 3060, 47, 12, 31.5\n1, Tesla, [N/A], [N/A], [N/A]\n")
        self.assertEqual([(sensor.chip, sensor.value) for sensor in sensors], [("NVIDIA GeForce RTX 3060", 47.0)])
        self.assertEqual((load, power), (12, 31.5))


if __name__ == "__main__":
    unittest.main()
