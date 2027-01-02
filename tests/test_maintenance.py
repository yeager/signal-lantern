import unittest

from signallantern.checks import HealthEngine
from signallantern.maintenance import (
    ATA, DRIVE, NVME, Maintenance, Updates, parse_apt, parse_disks, parse_dnf, parse_failed_units,
)


def drive(**extra):
    return {"Model": "Disk", "Size": 10**12, "RotationRate": 0, **extra}


class DiskTests(unittest.TestCase):
    def one(self, interfaces, details=None):
        return parse_disks({"/a": interfaces}, lambda _path, _interface: details)[0]

    def test_healthy_nvme(self):
        disk = self.one({DRIVE: drive(), NVME: {"SmartUpdated": 1, "SmartPowerOnHours": 900, "SmartCriticalWarning": []}},
                        {"percent_used": 7, "avail_spare": 100, "spare_thresh": 10, "total_data_written": 5 * 10**12})
        self.assertEqual((disk.kind, disk.state, disk.wear, disk.hours), ("nvme", "good", 7, 900))

    def test_nvme_heat_is_not_a_failing_disk_but_low_spare_is(self):
        hot = self.one({DRIVE: drive(), NVME: {"SmartUpdated": 1, "SmartCriticalWarning": ["temperature"]}}, {})
        self.assertEqual(hot.state, "good")
        spare = self.one({DRIVE: drive(), NVME: {"SmartUpdated": 1, "SmartCriticalWarning": []}}, {"avail_spare": 5, "spare_thresh": 10})
        self.assertEqual(spare.state, "failing")

    def test_ata_states(self):
        base = {"SmartSupported": True, "SmartEnabled": True, "SmartUpdated": 1, "SmartPowerOnSeconds": 7200, "SmartNumBadSectors": 0}
        wear = [(177, "wear-leveling-count", 0, 94, 94, 0, 0, 0, {})]
        good = self.one({DRIVE: drive(), ATA: base}, wear)
        self.assertEqual((good.kind, good.state, good.wear, good.hours), ("ssd", "good", 6, 2))
        self.assertEqual(self.one({DRIVE: drive(RotationRate=7200), ATA: {**base, "SmartNumBadSectors": 3}}).state, "worn")
        self.assertEqual(self.one({DRIVE: drive(), ATA: {**base, "SmartFailing": True}}).state, "failing")
        unknown = self.one({DRIVE: drive(), ATA: {**base, "SmartUpdated": 0, "SmartNumBadSectors": -1}})
        self.assertEqual(unknown.state, "unknown")

    def test_usb_sticks_are_skipped(self):
        self.assertEqual(parse_disks({"/a": {DRIVE: drive(Removable=True)}, "/b": {}}, lambda *_: None), [])

    def test_issues(self):
        disks = [self.one({DRIVE: drive(), ATA: {"SmartSupported": True, "SmartEnabled": True, "SmartUpdated": 1, "SmartFailing": True}})]
        maintenance = Maintenance({
            "disks": (lambda: disks, 60), "services": (lambda: parse_failed_units("x.service loaded failed failed My app", False), 60),
            "updates": (lambda: Updates(["a", "b"], ["a"]), 60)})
        keys = {issue.key: issue.severity.value for issue in HealthEngine(maintenance=maintenance).collect(force=True).issues}
        self.assertEqual(keys["disk_failing"], "critical")
        self.assertIn("services_failed", keys)
        self.assertIn("security_updates", keys)


class ParserTests(unittest.TestCase):
    def test_failed_units(self):
        units = parse_failed_units("● cups.service loaded failed failed CUPS Scheduler\nfoo.service loaded active running Foo\n", False)
        self.assertEqual([(unit.unit, unit.description) for unit in units], [("cups.service", "CUPS Scheduler")])

    def test_apt(self):
        text = ("Inst libc6 [2.39-1] (2.39-2 Ubuntu:24.04/noble-updates, Ubuntu:24.04/noble-security [amd64]) []\n"
                "Inst vim [1] (2 Ubuntu:24.04/noble-updates [amd64])\nInst new (1 Ubuntu:24.04/noble [amd64])\nConf vim (2)\n")
        updates = parse_apt(text)
        self.assertEqual((updates.packages, updates.security), (["libc6", "vim"], ["libc6"]))

    def test_dnf(self):
        text = "\nkernel.x86_64   6.9-1  updates\nvim-common.noarch 9-1 updates\nObsoleting Packages\nold.noarch 1 x\n"
        self.assertEqual(parse_dnf(text, "kernel.x86_64 6.9-1 updates\n"), Updates(["kernel", "vim-common"], ["kernel"]))

    def test_slow_checks_are_cached_and_updates_wait(self):
        calls = []
        maintenance = Maintenance({"disks": (lambda: calls.append("d"), 60), "updates": (lambda: calls.append("u"), 60)})
        self.assertNotIn("updates", maintenance.collect())
        self.assertIn("updates", maintenance.collect())
        maintenance.collect()
        self.assertEqual(calls, ["d", "u"])
        maintenance.collect(force=True)
        self.assertEqual(calls, ["d", "u", "d", "u"])

    def test_ping(self):
        reply = "5 packets transmitted, 4 received, 20% packet loss, time 1004ms\nrtt min/avg/max/mdev = 9.1/12.5/20.0/3.1 ms\n"
        self.assertEqual(HealthEngine.parse_ping(reply), (20.0, 12.5))
        self.assertEqual(HealthEngine.parse_ping("5 packets transmitted, 0 received, 100% packet loss, time 4ms"), (100.0, None))
        self.assertIsNone(HealthEngine.parse_ping("ping: connect: Network is unreachable"))


if __name__ == "__main__":
    unittest.main()
