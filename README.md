# Signal Lantern

![Signal Lantern screenshot](assets/signal-lantern-screenshot.png)

Signal Lantern is a GTK 4 + libadwaita app for Linux desktops. It watches common network and system problems, explains them in plain language, and shows what the hardware is doing in a compact view inspired by terminal monitors such as btop.

## Monitoring

- **Overview:** processor and every core, memory, disks, network traffic, temperatures and processes, updated every other second. Click a process to end it.
- **Graphs:** live, 1 hour, 24 hours, 7 days and 30 days. Point at a graph to read exact values.
- **Temperatures:** every sensor Linux exposes through `hwmon` (processor, AMD and other graphics cards, NVMe and SATA disks, memory, Wi-Fi, motherboard), NVIDIA cards through `nvidia-smi`, and fan speeds. No root access needed.
- **Overheating warning** when a processor, graphics card, disk or memory module stays near its limit for 30 seconds. Motherboard inputs are shown but never raise an alarm, because unconnected ones report nonsense.
- **System:** disk health (SMART) and SSD wear through UDisks, crashed background services with their logs, waiting updates with security updates counted separately, battery wear and power use.
- **What happened here?** Click any point in a graph to see which programs used the most at that time.
- **Internet quality:** response time and packet loss over time, useful when talking to your provider.
- **Your own limits** for processor, memory, disk and every temperature sensor.
- **Mute** a warning for an hour, a day, a week or until you turn it on again. It is still logged.
- **Themes:** five built in, one of them light. Theme files for btop in `~/.config/btop/themes`, `/usr/share/btop/themes` or `~/.config/signal-lantern/themes` show up in Preferences.
- **Mini window** (`Ctrl+M`) with only the main meters.
- **Event log** of problems that came and went, even while you were away.
- **System tray icon** with bars for processor, memory and disk, plus a menu.

Sleeping laptop graphics cards are left asleep instead of being woken up to read their temperature. SATA disks are read once a minute.

If sensors are missing, install `lm-sensors` and run `sudo sensors-detect`. SATA disks need `sudo modprobe drivetemp`.

### Processes

`Ctrl+F` searches by name, user or number. In the list, the arrow keys move, `t` switches to the tree, left and right fold a branch, and `Delete` or `k` ends the selected process after a question.

### Processor power

Linux only lets root read the processor's energy counter, because it can leak secrets to other programs (the PLATYPUS attack). To allow it anyway on a computer only you use:

```bash
echo 'z /sys/class/powercap/intel-rapl:*/energy_uj 0444 - - -' | sudo tee /etc/tmpfiles.d/signal-lantern-power.conf
sudo systemd-tmpfiles --create signal-lantern-power.conf
```

Graphics card power and the battery's own reading need no extra permission.

### System tray

Closing the window minimizes it to the system tray. Quit from the tray menu or with `Ctrl+Q`. This can be changed in Preferences.

| Desktop | Icon | Values next to the icon |
|---|---|---|
| Ubuntu | yes | yes |
| GNOME on other distributions | needs the [AppIndicator extension](https://extensions.gnome.org/extension/615/appindicator-support/) | yes |
| KDE Plasma, Xfce, Cinnamon, Budgie | yes | shown in the tooltip |

Without a system tray, closing the window quits the app.

### Where data is stored

- History: `~/.local/share/signal-lantern/history.db` (SQLite). One-minute averages for 8 days, then 15-minute averages for 90 days by default.
- Settings: `~/.config/signal-lantern/settings.json`

To explain peaks, the names of the busiest programs are saved once a minute and kept for 8 days. Turn this off in Preferences.

No measurements are sent anywhere. The network checks ping `1.1.1.1` and `8.8.8.8` and look up `example.com`. Export history as CSV from the main menu.

### Command line

- `signal-lantern --background` starts minimized
- `signal-lantern --version`

## Health checks

- GTK 4 + libadwaita desktop app shell
- Beginner-first issue cards with expandable technical details
- Periodic background checks for:
  - no network connection
  - captive portal or sign-in required networks
  - Wi-Fi switched off in software
  - Wi-Fi hardware blocked or adapter likely missing
  - weak Wi-Fi signal, when NetworkManager exposes signal data
  - default gateway unreachable
  - slow DNS
  - failing DNS
  - high latency and unstable jitter against public DNS targets
  - sound service down, missing output/input devices, muted output, or muted microphone
  - restart required after updates or driver changes
  - high CPU load
  - low available memory
  - low disk space
- Desktop notifications on issue appearance or severity change
- English source strings with Swedish localization scaffolding and content
- Localized `.desktop` entry metadata in Swedish
- Unique SVG app icon
- Copy-diagnostics action for advanced troubleshooting
- First-pass accessibility improvements for screen readers and keyboard users
- Explicit text summaries for severity and “changed since last check”, so the UI does not rely only on color or icons
- Simple launch and packaging scripts

## Project layout

- `src/signallantern/app.py` GTK application and UI
- `src/signallantern/checks.py` health engine and Linux probes
- `src/signallantern/window.py` window and pages
- `src/signallantern/charts.py` graphs and meters drawn with Cairo
- `src/signallantern/sensors.py` temperatures, fans, load, disks, network and processes from `/proc` and `/sys`
- `src/signallantern/maintenance.py` disk health, services and updates
- `src/signallantern/themes.py` built-in themes and btop theme files
- `src/signallantern/processes.py`, `process_tree.py`, `system_page.py`, `mini.py`, `widgets.py` parts of the window
- `src/signallantern/history.py` measurement history and event log
- `src/signallantern/tray.py` system tray icon over D-Bus
- `src/signallantern/settings.py` preferences and autostart
- `src/signallantern/models.py` issue/snapshot data model
- `src/signallantern/i18n.py` gettext-based translation loader
- `data/io.github.signallantern.desktop` desktop launcher
- `data/io.github.signallantern.svg` app icon
- `po/sv.po` Swedish gettext catalog
- `scripts/run.sh` local launch helper
- `scripts/package.sh` simple source/appdir packaging helper
- `.github/workflows/transifex-sync.yml` GitHub Actions workflow for source push + translation pull
- `.github/workflows/secret-scan.yml` GitHub Actions workflow for secret scanning
- `scripts/sync-translations.py` completion-gated sync helper for pulled PO files
- `scripts/update-translations.sh` extract source strings and merge updated `.po` files
- `scripts/compile-translations.sh` compile `.po` files into gettext `.mo` catalogs
- `scripts/install-git-hooks.sh` local git hook installer for gitleaks scans

## Runtime dependencies

libadwaita 1.5 or newer is required, which means Ubuntu 24.04, Debian 13, Fedora 40 or later.

On Ubuntu or Debian:

```bash
sudo apt install python3 python3-gi python3-gi-cairo gir1.2-gtk-4.0 gir1.2-adw-1 librsvg2-common network-manager iproute2 iputils-ping
```

Optional helpers for action buttons:

```bash
sudo apt install gnome-control-center gnome-system-monitor baobab
```

## Run locally from source

```bash
chmod +x scripts/run.sh
./scripts/run.sh
```

Or with Python directly:

```bash
PYTHONPATH=src python3 -m signallantern
```

## Test the code without GTK

Syntax/import smoke test:

```bash
PYTHONPATH=src python3 -m compileall src
PYTHONPATH=src python3 - <<'PY'
from signallantern.checks import HealthEngine
snapshot = HealthEngine().collect()
print(snapshot.status_line)
print(snapshot.metrics)
print([issue.key for issue in snapshot.issues])
PY
```

## Desktop integration

Install the desktop entry and icon for one user:

```bash
mkdir -p ~/.local/share/applications ~/.local/share/icons/hicolor/scalable/apps
cp data/io.github.signallantern.desktop ~/.local/share/applications/
cp data/io.github.signallantern.svg ~/.local/share/icons/hicolor/scalable/apps/
update-desktop-database ~/.local/share/applications 2>/dev/null || true
gtk-update-icon-cache ~/.local/share/icons/hicolor 2>/dev/null || true
```

If you do not install the console script, adjust `Exec=` in the desktop file to point at `scripts/run.sh`.

## Update and compile translations

```bash
chmod +x scripts/update-translations.sh scripts/compile-translations.sh
./scripts/update-translations.sh
./scripts/compile-translations.sh
```

This refreshes `locale/signal-lantern.pot`, merges `po/*.po`, and writes compiled gettext catalogs under `locale/<lang>/LC_MESSAGES/`.

## Autostart after login

Turn it on in Preferences. The app then starts minimized, without opening its window, and waits a moment for the network before the first check. This creates a desktop entry under:

- `~/.config/autostart/io.github.signallantern.desktop`

So Signal Lantern starts automatically after login on GNOME-compatible desktops.

## Native package builds

Debian/Ubuntu:

```bash
chmod +x scripts/build-deb.sh
./scripts/build-deb.sh
```

Fedora/RHEL-style RPM:

```bash
chmod +x scripts/build-rpm.sh
./scripts/build-rpm.sh
```

## Simple packaging helper

```bash
chmod +x scripts/package.sh
./scripts/package.sh
```

This creates `dist/signal-lantern-appdir.tar.gz`, a lightweight appdir-style bundle containing the launcher, icon, and desktop file.

## Build a .deb (Ubuntu / Debian)

```bash
./scripts/build-deb.sh
```

This installs build dependencies, compiles translations, and runs `dpkg-buildpackage`. The resulting `.deb` lands in the parent directory. Install it with:

```bash
sudo dpkg -i ../signal-lantern_0.3.0-1_all.deb
sudo apt-get install -f   # resolve any missing deps
```

## Build an .rpm (Fedora)

```bash
./scripts/build-rpm.sh
```

This installs build dependencies, creates a source tarball from `git archive`, and runs `rpmbuild`. The resulting `.rpm` lands under `~/rpmbuild/RPMS/noarch/`. Install it with:

```bash
sudo dnf install ~/rpmbuild/RPMS/noarch/signal-lantern-0.3.0-1.*.noarch.rpm
```

## Flatpak

`packaging/flatpak/io.github.yeager.signal-lantern.yml` builds a Flatpak. The sandbox hides other programs, services and package updates, so those parts are limited. The manifest has not been test-built yet.

## Accessibility

The current UI now includes a first-pass a11y layer:

- accessible labels for the summary, issue list, and system detail rows
- clearer button and expander tooltips for assistive tech
- fewer noisy focus stops, so keyboard users land on controls instead of decorative containers
- plain-text severity summaries inside issue cards, so important states are still understandable in high-contrast or low-color situations
- a visible “changed since last check” summary block in the main status card
- keyboard shortcuts: `Ctrl+R` runs the checks again, `Ctrl+Shift+C` copies diagnostics, `Ctrl+1` to `Ctrl+5` switch page, `Ctrl+Q` quits
- selectable technical detail rows for copy/paste without turning every detail row into a separate focus stop

This is a pragmatic first pass, not a full accessibility audit.

The UI also now announces material status changes with a lightweight toast instead of forcing noisy focus changes.

It also keeps a small “changed since last check” summary so users can immediately see what got worse, what got better, and what is newly broken.

For network quality, the app now also keeps a short rolling latency sample against stable public targets such as `1.1.1.1` and `8.8.8.8`, so it can warn about both consistently high latency and unstable jitter.

## Transifex sync CI

The repository includes `.github/workflows/transifex-sync.yml`.

- pushes source updates to Transifex when `locale/signal-lantern.pot` changes on `main`
- pulls translations on a weekly schedule or manual dispatch
- only syncs languages meeting the minimum completion threshold, default `20%`
- opens a pull request instead of merging translation updates automatically

Required GitHub secret:

- `TX_TOKEN`, a Transifex API v3 token with access to the project

## Notes and limits

- Wi-Fi quality depends on NetworkManager or `nmcli` exposing signal information.
- DNS timing currently uses a real lookup of `example.com` via the system resolver.
- Gateway reachability uses `ping`, so environments that block ICMP may report false positives.
- The app now loads compiled gettext catalogs when they are available, and falls back to source strings when they are not.
- The system tray uses the StatusNotifierItem protocol directly, because GTK 4 has no tray API.
