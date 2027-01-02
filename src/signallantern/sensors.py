"""Fast, read-only hardware sampling from /proc and /sys.

Nothing in here needs root or third-party packages. Every probe is best effort:
a missing or misbehaving sensor is skipped, never fatal.
"""
from __future__ import annotations

import os
import pwd
import re
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from .maintenance import system_disk

CATEGORIES = ("cpu", "gpu", "disk", "memory", "network", "battery", "system")

CPU_CHIPS = {"coretemp", "k10temp", "k8temp", "zenpower", "cpu_thermal", "fam15h_power", "via_cputemp"}
GPU_CHIPS = {"amdgpu", "radeon", "nouveau", "i915", "xe", "nvidia"}
DISK_CHIPS = {"nvme", "drivetemp"}
MEMORY_CHIPS = {"spd5118", "jc42"}
NETWORK_PREFIXES = ("iwlwifi", "ath", "mt7", "mt79", "rtw", "r8169", "brcm")
# Seconds a sensor must stay above its limit before it counts as a problem.
HOT_SUSTAIN_SECONDS = 30.0
HOT_HYSTERESIS = 3.0
# Polling SATA disks often can keep them from spinning down.
SLOW_CHIPS = {"drivetemp": 60.0}
NVIDIA_INTERVAL = 10.0
# (warning, critical) in Celsius when the hardware does not report a usable limit.
DEFAULT_LIMITS = {
    "cpu": (92.0, 98.0),
    "gpu": (90.0, 100.0),
    "disk": (70.0, 80.0),
    "memory": (80.0, 90.0),
}


@dataclass
class TemperatureSensor:
    key: str
    category: str
    chip: str
    label: str
    value: float
    warning: float | None = None
    critical: float | None = None
    minimum: float = 0.0
    maximum: float = 0.0

    @property
    def is_core(self) -> bool:
        return self.category == "cpu" and self.label.startswith("Core ")

    @property
    def level(self) -> str:
        if self.critical is not None and self.value >= self.critical:
            return "critical"
        if self.warning is not None and self.value >= self.warning:
            return "warning"
        return "normal"


@dataclass
class FanSensor:
    key: str
    chip: str
    label: str
    rpm: int


@dataclass
class DiskUsage:
    mount: str
    total: int
    used: int
    free: int

    @property
    def percent(self) -> float:
        return 100.0 * self.used / self.total if self.total else 0.0


@dataclass
class ProcessInfo:
    pid: int
    name: str
    user: str
    cpu: float
    memory: int
    started: int
    parent: int = 0


@dataclass
class BatteryHealth:
    """`wear` is how much of the original capacity is gone, in percent."""
    wear: float | None
    cycles: int | None


@dataclass
class Reading:
    timestamp: float
    values: dict[str, float] = field(default_factory=dict)
    temperatures: list[TemperatureSensor] = field(default_factory=list)
    fans: list[FanSensor] = field(default_factory=list)
    cores: list[float] = field(default_factory=list)
    memory_total: float = 0.0
    memory_used: float = 0.0
    disk_total: float = 0.0
    disk_free: float = 0.0
    cpu_mhz: float | None = None
    uptime: float | None = None
    load_average: tuple[float, float, float] | None = None
    memory_cached: float = 0.0
    swap_total: float = 0.0
    swap_used: float = 0.0
    disks: list[DiskUsage] = field(default_factory=list)
    processes: list[ProcessInfo] = field(default_factory=list)
    battery: "BatteryHealth | None" = None
    # False for the very first scan, when there is nothing to compare with.
    processes_measured: bool = False


def read_text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return None


def read_number(path: Path) -> float | None:
    text = read_text(path)
    try:
        return float(text) if text else None
    except ValueError:
        return None


def natural_key(path: Path) -> list[object]:
    return [int(part) if part.isdigit() else part for part in re.split(r"(\d+)", path.name)]


def categorize(chip: str) -> str:
    name = chip.lower()
    if name in CPU_CHIPS:
        return "cpu"
    if name in GPU_CHIPS:
        return "gpu"
    if name in DISK_CHIPS:
        return "disk"
    if name in MEMORY_CHIPS:
        return "memory"
    if name.startswith(NETWORK_PREFIXES):
        return "network"
    if name.startswith("bat"):
        return "battery"
    return "system"


def plausible_temperature(value: float) -> bool:
    """Reject the values unconnected motherboard inputs tend to report."""
    return -20.0 < value < 126.0 and value != 0.0


def limits_for(category: str, maximum: float | None, critical: float | None) -> tuple[float | None, float | None]:
    """Turn hardware limits into the points where we warn.

    Motherboard ("system") inputs are often unconnected or mislabelled, so they
    are shown but never raise an alarm.
    """
    if category not in DEFAULT_LIMITS:
        return None, None
    warn_default, crit_default = DEFAULT_LIMITS[category]
    usable_crit = critical if critical is not None and 50.0 <= critical <= 126.0 else None
    usable_max = maximum if maximum is not None and 45.0 <= maximum <= 126.0 else None
    if usable_crit is None:
        return warn_default, crit_default
    crit_point = usable_crit - 2.0
    if category in {"disk", "memory"} and usable_max is not None and usable_max < crit_point:
        return usable_max, crit_point
    return crit_point - 6.0, crit_point


class HardwareSampler:
    """Collects one `Reading` per call. Call from a single worker thread."""

    def __init__(self, sys_root: str | Path = "/sys", proc_root: str | Path = "/proc") -> None:
        self.sys = Path(sys_root)
        self.proc = Path(proc_root)
        self._cpu_previous: dict[str, tuple[int, int]] = {}
        self._counter_previous: dict[str, tuple[float, int]] = {}
        self._extremes: dict[str, tuple[float, float]] = {}
        self._slow_cache: dict[str, tuple[float, list[TemperatureSensor]]] = {}
        self._nvidia_cache: tuple[float, list[TemperatureSensor], float | None, float | None] = (float("-inf"), [], None, None)
        self._process_previous: dict[tuple[int, int], int] = {}
        self._process_ticks = 0
        self._users: dict[int, str] = {}
        self.cpu_model = self._cpu_model()
        self._lock = threading.Lock()
        self._hot: dict[str, dict] = {}
        # Warning limits chosen by the user, by sensor key.
        self.limits: dict[str, float] = {}
        self._energy_previous: dict[str, tuple[float, int]] = {}

    # -- public ---------------------------------------------------------

    def sample(self, now: float | None = None, processes: bool = False) -> Reading:
        now = time.time() if now is None else now
        reading = Reading(timestamp=now)
        probes = [self._cpu, self._memory, self._disk, self._network, self._disk_io, self._battery, self._cpu_power, self._uptime]
        if processes:
            probes += [self._disks, self._processes]
        for probe in probes:
            try:
                probe(reading)
            except (OSError, ValueError, IndexError, KeyError):
                continue
        self._temperatures(reading)
        self._track_hot(reading)
        return reading

    def hot_sensors(self) -> list[dict]:
        """Sensors that have stayed above their limit long enough to matter."""
        with self._lock:
            return [
                dict(entry) for entry in self._hot.values()
                if entry["last"] - entry["since"] >= HOT_SUSTAIN_SECONDS
            ]

    # -- load -----------------------------------------------------------

    def _cpu(self, reading: Reading) -> None:
        for line in (self.proc / "stat").read_text(encoding="utf-8").splitlines():
            if not line.startswith("cpu"):
                break
            name, *fields = line.split()
            # guest time is already part of user time, so only count the first 8 fields
            ticks = [int(value) for value in fields[:8]]
            total, idle = sum(ticks), ticks[3] + ticks[4]
            previous = self._cpu_previous.get(name)
            self._cpu_previous[name] = (total, idle)
            if previous is None:
                continue
            total_delta, idle_delta = total - previous[0], idle - previous[1]
            if total_delta <= 0:
                continue
            usage = max(0.0, min(100.0, 100.0 * (1.0 - idle_delta / total_delta)))
            if name == "cpu":
                reading.values["cpu"] = usage
            else:
                reading.cores.append(usage)
        speeds = [
            value for path in (self.sys / "devices/system/cpu").glob("cpu[0-9]*/cpufreq/scaling_cur_freq")
            if (value := read_number(path))
        ]
        if speeds:
            reading.cpu_mhz = max(speeds) / 1000.0

    def _cpu_model(self) -> str:
        for line in (read_text(self.proc / "cpuinfo") or "").splitlines():
            key, _, value = line.partition(":")
            if key.strip() in {"model name", "Model", "Hardware"} and value.strip():
                return re.sub(r"\((R|TM)\)|\bCPU\b|@.*|\b\d+-Core Processor\b|\bProcessor\b", "", value).strip()
        return ""

    def _memory(self, reading: Reading) -> None:
        values: dict[str, int] = {}
        for line in (self.proc / "meminfo").read_text(encoding="utf-8").splitlines():
            key, _, rest = line.partition(":")
            values[key] = int(rest.split()[0]) * 1024
        total = values["MemTotal"]
        available = values.get("MemAvailable", values.get("MemFree", 0))
        reading.memory_total = total
        reading.memory_used = total - available
        reading.values["memory"] = 100.0 * (total - available) / total
        reading.memory_cached = values.get("Cached", 0) + values.get("Buffers", 0) + values.get("SReclaimable", 0)
        swap_total = values.get("SwapTotal", 0)
        reading.swap_total, reading.swap_used = swap_total, swap_total - values.get("SwapFree", 0)
        if swap_total:
            reading.values["swap"] = 100.0 * (swap_total - values.get("SwapFree", 0)) / swap_total

    def _disk(self, reading: Reading) -> None:
        usage = shutil.disk_usage(system_disk())
        reading.disk_total, reading.disk_free = usage.total, usage.free
        if usage.total:
            reading.values["disk"] = 100.0 * usage.used / usage.total

    def _disks(self, reading: Reading) -> None:
        """Local file systems only: asking an unreachable network share would hang."""
        seen = set()
        for line in (self.proc / "self/mounts").read_text(encoding="utf-8").splitlines():
            device, mount, kind = line.split()[:3]
            if (kind in {"squashfs", "iso9660", "udf"} or kind.startswith("fuse") or device in seen
                    or not (device.startswith("/dev/") or (kind == "zfs" and mount == "/"))
                    or mount.startswith(("/boot", "/efi", "/snap/", "/var/snap/", "/var/lib/docker"))):
                continue
            seen.add(device)
            mount = re.sub(r"\\(\d{3})", lambda match: chr(int(match[1], 8)), mount)
            try:
                usage = shutil.disk_usage(mount)
            except OSError:
                continue
            if usage.total:
                reading.disks.append(DiskUsage(mount, usage.total, usage.used, usage.free))
        reading.disks.sort(key=lambda disk: disk.mount)

    def _processes(self, reading: Reading) -> None:
        total = self._cpu_previous.get("cpu", (0, 0))[0]
        first = not self._process_previous
        elapsed, self._process_ticks = total - self._process_ticks, total
        page = os.sysconf("SC_PAGE_SIZE")
        current: dict[tuple[int, int], int] = {}
        for folder in self.proc.iterdir():
            if not folder.name.isdigit():
                continue
            try:
                stat = (folder / "stat").read_text(encoding="utf-8", errors="replace")
                uid = folder.stat().st_uid
            except OSError:
                continue  # it ended while we were looking
            # The name is in parentheses and may itself contain spaces and parentheses.
            name = stat[stat.index("(") + 1:stat.rindex(")")]
            fields = stat[stat.rindex(")") + 2:].split()
            pid, started, ticks = int(folder.name), int(fields[19]), int(fields[11]) + int(fields[12])
            current[pid, started] = ticks
            memory = int(fields[21]) * page
            if not memory:
                continue  # kernel thread
            before = self._process_previous.get((pid, started))
            usage = 100.0 * (ticks - before) / elapsed if before is not None and elapsed > 0 else 0.0
            reading.processes.append(ProcessInfo(pid, name, self._user(uid), max(0.0, min(100.0, usage)), memory, started,
                                                 int(fields[1])))
        self._process_previous = current
        reading.processes_measured = not first

    def _user(self, uid: int) -> str:
        if uid not in self._users:
            try:
                self._users[uid] = pwd.getpwuid(uid).pw_name
            except KeyError:
                self._users[uid] = str(uid)
        return self._users[uid]

    def process_started(self, pid: int) -> int | None:
        """Start time of a process, to tell whether its number has been reused."""
        stat = read_text(self.proc / str(pid) / "stat")
        return int(stat[stat.rindex(")") + 2:].split()[19]) if stat else None

    def _rate(self, key: str, counter: int, now: float) -> float | None:
        previous = self._counter_previous.get(key)
        self._counter_previous[key] = (now, counter)
        if previous is None or now <= previous[0] or counter < previous[1]:
            return None
        return (counter - previous[1]) / (now - previous[0])

    def _sum_rates(self, reading: Reading, rates: dict[str, list[float | None]]) -> None:
        for metric, parts in rates.items():
            known = [part for part in parts if part is not None]
            if known:
                reading.values[metric] = sum(known)

    def _network(self, reading: Reading) -> None:
        rates: dict[str, list[float | None]] = {"net_down": [], "net_up": []}
        for path in sorted((self.sys / "class/net").iterdir()):
            # Only real hardware: VPN, bridge and container traffic would be counted twice.
            if not (path / "device").exists():
                continue
            received = read_number(path / "statistics/rx_bytes")
            sent = read_number(path / "statistics/tx_bytes")
            if received is None or sent is None:
                continue
            rates["net_down"].append(self._rate(f"rx:{path.name}", int(received), reading.timestamp))
            rates["net_up"].append(self._rate(f"tx:{path.name}", int(sent), reading.timestamp))
        self._sum_rates(reading, rates)

    def _disk_io(self, reading: Reading) -> None:
        rates: dict[str, list[float | None]] = {"disk_read": [], "disk_write": []}
        for path in sorted((self.sys / "block").iterdir()):
            if not (path / "device").exists():
                continue
            stat = (read_text(path / "stat") or "").split()
            if len(stat) < 7:
                continue
            # sysfs always counts 512-byte sectors here, whatever the disk uses
            rates["disk_read"].append(self._rate(f"rd:{path.name}", int(stat[2]) * 512, reading.timestamp))
            rates["disk_write"].append(self._rate(f"wr:{path.name}", int(stat[6]) * 512, reading.timestamp))
        self._sum_rates(reading, rates)

    def _battery(self, reading: Reading) -> None:
        for path in sorted((self.sys / "class/power_supply").glob("BAT*")):
            capacity = read_number(path / "capacity")
            if capacity is None:
                continue
            reading.values["battery"] = capacity
            # Drivers report either energy (µWh, µW) or charge (µAh, µA).
            full = read_number(path / "energy_full") or read_number(path / "charge_full")
            design = read_number(path / "energy_full_design") or read_number(path / "charge_full_design")
            cycles = read_number(path / "cycle_count")
            reading.battery = BatteryHealth(
                max(0.0, 100.0 * (1 - full / design)) if full and design else None, int(cycles) if cycles else None)
            power = read_number(path / "power_now")
            if power is None:
                current, voltage = read_number(path / "current_now"), read_number(path / "voltage_now")
                power = current * voltage / 1e6 if current is not None and voltage is not None else None
            # While charging this is the charger's work, not what the computer uses.
            if power and read_text(path / "status") == "Discharging":
                reading.values["power_system"] = abs(power) / 1e6
            return

    def _cpu_power(self, reading: Reading) -> None:
        """Most distributions let only root read the energy counter. Then there is simply no value."""
        total, found = 0.0, False
        for path in sorted((self.sys / "class/powercap").glob("intel-rapl:[0-9]")):
            energy = read_number(path / "energy_uj")
            if energy is None:
                continue
            previous = self._energy_previous.get(path.name)
            self._energy_previous[path.name] = (reading.timestamp, int(energy))
            if previous is None or reading.timestamp <= previous[0]:
                continue
            used = energy - previous[1]
            if used < 0:
                used += read_number(path / "max_energy_range_uj") or 0  # the counter wrapped around
            if used >= 0:
                total += used / 1e6 / (reading.timestamp - previous[0])
                found = True
        if found:
            reading.values["power_cpu"] = total

    def _uptime(self, reading: Reading) -> None:
        reading.uptime = float((self.proc / "uptime").read_text(encoding="utf-8").split()[0])
        one, five, fifteen = (self.proc / "loadavg").read_text(encoding="utf-8").split()[:3]
        reading.load_average = float(one), float(five), float(fifteen)

    # -- temperatures and fans ------------------------------------------

    def _temperatures(self, reading: Reading) -> None:
        sensors: list[TemperatureSensor] = []
        hwmon_root = self.sys / "class/hwmon"
        try:
            chips = sorted(hwmon_root.iterdir(), key=natural_key)
        except OSError:
            chips = []
        for path in chips:
            chip = read_text(path / "name") or path.name
            # Reading a sleeping laptop GPU would wake it up and drain the battery.
            if read_text(path / "device/power/runtime_status") == "suspended":
                continue
            sensors.extend(self._chip_temperatures(path, chip, reading.timestamp))
            reading.fans.extend(self._chip_fans(path, chip))
            if categorize(chip) == "gpu":
                power = read_number(path / "power1_average") or read_number(path / "power1_input")
                if power:
                    reading.values["power_gpu"] = reading.values.get("power_gpu", 0.0) + power / 1e6

        if not any(sensor.category == "cpu" for sensor in sensors):
            sensors.extend(self._thermal_zones(bool(sensors)))

        nvidia, nvidia_load, nvidia_power = self._nvidia(reading.timestamp)
        if nvidia_power is not None:
            reading.values["power_gpu"] = reading.values.get("power_gpu", 0.0) + nvidia_power
        sensors.extend(nvidia)
        gpu_load = nvidia_load if nvidia_load is not None else self._gpu_load()
        if gpu_load is not None:
            reading.values["gpu"] = gpu_load

        for sensor in sensors:
            if (limit := self.limits.get(sensor.key)) is not None:
                sensor.warning = limit
                if sensor.critical is not None:
                    sensor.critical = max(sensor.critical, limit + 5)
            low, high = self._extremes.get(sensor.key, (sensor.value, sensor.value))
            sensor.minimum, sensor.maximum = min(low, sensor.value), max(high, sensor.value)
            self._extremes[sensor.key] = (sensor.minimum, sensor.maximum)
            if not sensor.is_core:
                reading.values[f"temp:{sensor.key}"] = sensor.value
        sensors.sort(key=lambda sensor: CATEGORIES.index(sensor.category))
        reading.temperatures = sensors
        for category in ("cpu", "gpu", "disk"):
            value = representative_temperature(sensors, category)
            if value is not None:
                reading.values[f"temp_{category}"] = value

    def _device_id(self, path: Path) -> str:
        """hwmonN numbers change between boots, the device behind them does not."""
        device = path / "device"
        return device.resolve().name if device.exists() else path.name

    def _chip_temperatures(self, path: Path, chip: str, now: float) -> list[TemperatureSensor]:
        interval = SLOW_CHIPS.get(chip)
        cached = self._slow_cache.get(str(path))
        if interval and cached and 0 <= now - cached[0] < interval:
            return [TemperatureSensor(**vars(sensor)) for sensor in cached[1]]
        category = categorize(chip)
        device = self._device_id(path)
        model = read_text(path / "device/model") if category == "disk" else None
        found: list[TemperatureSensor] = []
        for source in sorted(path.glob("temp*_input"), key=natural_key):
            raw = read_number(source)
            if raw is None or not plausible_temperature(raw / 1000.0):
                continue
            stem = source.name.removesuffix("_input")
            maximum = read_number(path / f"{stem}_max")
            critical = read_number(path / f"{stem}_crit")
            warning, critical_point = limits_for(
                category,
                maximum / 1000.0 if maximum is not None else None,
                critical / 1000.0 if critical is not None else None,
            )
            label = read_text(path / f"{stem}_label") or ""
            found.append(
                TemperatureSensor(
                    key=f"{chip}:{device}:{stem}",
                    category=category,
                    chip=model or chip,
                    label=label or stem,
                    value=raw / 1000.0,
                    warning=warning,
                    critical=critical_point,
                )
            )
        if interval:
            self._slow_cache[str(path)] = (now, found)
            return [TemperatureSensor(**vars(sensor)) for sensor in found]
        return found

    def _chip_fans(self, path: Path, chip: str) -> list[FanSensor]:
        fans = []
        for source in sorted(path.glob("fan*_input"), key=natural_key):
            rpm = read_number(source)
            if rpm is None or rpm < 0 or rpm > 30000:
                continue
            stem = source.name.removesuffix("_input")
            label = read_text(path / f"{stem}_label")
            # Empty motherboard headers report 0 rpm forever. Keep named fans, which may just be idle.
            if rpm == 0 and not label and categorize(chip) != "gpu":
                continue
            fans.append(FanSensor(f"{chip}:{self._device_id(path)}:{stem}", chip, label or stem, int(rpm)))
        return fans

    def _thermal_zones(self, cpu_only: bool) -> list[TemperatureSensor]:
        """Fallback for boards (many ARM ones) that expose no hwmon CPU chip."""
        found = []
        for path in sorted((self.sys / "class/thermal").glob("thermal_zone*"), key=natural_key):
            kind = read_text(path / "type") or path.name
            raw = read_number(path / "temp")
            if raw is None or not plausible_temperature(raw / 1000.0):
                continue
            category = "cpu" if re.search(r"cpu|pkg|soc", kind, re.IGNORECASE) else "system"
            if cpu_only and category != "cpu":
                continue
            warning, critical = limits_for(category, None, None)
            found.append(TemperatureSensor(f"zone:{path.name}:{kind}", category, kind, kind, raw / 1000.0, warning, critical))
        return found

    def _gpu_load(self) -> float | None:
        for path in sorted((self.sys / "class/drm").glob("card[0-9]*/device/gpu_busy_percent")):
            if read_text(path.parent / "power/runtime_status") == "suspended":
                continue
            value = read_number(path)
            if value is not None:
                return max(0.0, min(100.0, value))
        return None

    def _nvidia_awake(self) -> bool:
        for path in (self.sys / "bus/pci/devices").glob("*"):
            if read_text(path / "vendor") == "0x10de" and (read_text(path / "class") or "").startswith("0x03"):
                if read_text(path / "power/runtime_status") != "suspended":
                    return True
        return False

    def _nvidia(self, now: float) -> tuple[list[TemperatureSensor], float | None, float | None]:
        stamp, sensors, load, power = self._nvidia_cache
        if 0 <= now - stamp < NVIDIA_INTERVAL:
            return [TemperatureSensor(**vars(sensor)) for sensor in sensors], load, power
        sensors, load, power = [], None, None
        if shutil.which("nvidia-smi") and self._nvidia_awake():
            try:
                output = subprocess.run(
                    ["nvidia-smi", "--query-gpu=index,name,temperature.gpu,utilization.gpu,power.draw",
                     "--format=csv,noheader,nounits"],
                    capture_output=True, text=True, timeout=3, check=True,
                ).stdout
                sensors, load, power = parse_nvidia(output)
            except (OSError, subprocess.SubprocessError):
                pass
        self._nvidia_cache = (now, sensors, load, power)
        return [TemperatureSensor(**vars(sensor)) for sensor in sensors], load, power

    def _track_hot(self, reading: Reading) -> None:
        with self._lock:
            seen = set()
            for sensor in reading.temperatures:
                if sensor.warning is None:
                    continue
                seen.add(sensor.key)
                entry = self._hot.get(sensor.key)
                threshold = sensor.warning - (HOT_HYSTERESIS if entry else 0.0)
                if sensor.value < threshold:
                    self._hot.pop(sensor.key, None)
                    continue
                if entry is None:
                    entry = self._hot[sensor.key] = {
                        "key": sensor.key, "category": sensor.category, "critical": False,
                        "since": reading.timestamp,
                    }
                entry.update(
                    name=f"{sensor.chip} · {sensor.label}", value=sensor.value,
                    warning=sensor.warning, last=reading.timestamp,
                )
                # Stay critical for the whole episode, so the notification does not flap.
                entry["critical"] = entry["critical"] or sensor.level == "critical"
            for key in set(self._hot) - seen:
                del self._hot[key]


def representative_temperature(sensors: list[TemperatureSensor], category: str) -> float | None:
    """One number per component: the package or edge sensor, or the hottest one."""
    group = [sensor for sensor in sensors if sensor.category == category]
    if not group:
        return None
    preferred = {"cpu": ("Package id", "Tdie", "Tctl"), "gpu": ("edge", "GPU"), "disk": ("Composite",)}
    for prefix in preferred.get(category, ()):
        matches = [sensor.value for sensor in group if sensor.label.startswith(prefix)]
        if matches:
            if category == "disk":
                # Composite exists on NVMe only, so still consider SATA disks.
                matches += [sensor.value for sensor in group if sensor.key.startswith("drivetemp")]
            return max(matches)
    return max(sensor.value for sensor in group)


def parse_nvidia(output: str) -> tuple[list[TemperatureSensor], float | None, float | None]:
    sensors, loads, powers = [], [], []
    warning, critical = DEFAULT_LIMITS["gpu"]
    for line in output.splitlines():
        parts = [part.strip() for part in line.split(",")]
        if len(parts) != 5:
            continue
        index, name, temperature, load, power = parts
        try:
            sensors.append(TemperatureSensor(f"nvidia:{index}", "gpu", name, "GPU", float(temperature), warning, critical))
        except ValueError:
            pass
        for values, text in ((loads, load), (powers, power)):
            try:
                values.append(float(text))
            except ValueError:
                pass
    return sensors, max(loads) if loads else None, sum(powers) if powers else None


def host_summary() -> str:
    info = os.uname()
    return f"{info.nodename} · {info.sysname} {info.release}"
