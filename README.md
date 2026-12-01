# turing-screen

Lightweight system monitor for the Turing Smart Screen 3.5" (hardware revision A, USB `1a86:5722`),
written from scratch in Python. Built for small ARM boards (Orange Pi Zero3): one thread, about 24 MB RAM,
starts in about 2 seconds, sends only the parts of the screen that changed.

Dependencies: `pyserial`, `Pillow`, `psutil`, `PyYAML` (no numpy).

## Supported screens

The manufacturer ([TURZX / Turing, turzx.com](https://www.turzx.com/en/)) lists these USB screens
(as of December 2026). Protocol names follow
[turing-smart-screen-python](https://github.com/mathoudebine/turing-smart-screen-python).

| Screen | Resolution | Shape | Protocol | turing-screen |
|---|---|---|---|---|
| 3.5" | 320x480 | rectangle | revision A (serial, `1a86:5722`) | **supported**, tested on hardware |
| 2.1" | 480x480 | round | revision C (serial) | not yet |
| 4.6" | 960x320 | bar | TUR_USB (USB bulk, encrypted frames) | not yet |
| 5.2" | 1280x720 | rectangle | TUR_USB | not yet |
| 8" | 1280x800 | rectangle | TUR_USB | not yet |
| 8.8" | 1920x480 | bar | revision C (v1.0) or TUR_USB (v1.1) | not yet |
| 9.2" | 1920x462 | bar | TUR_USB | not yet |
| 12.3" | 1920x720 | bar | TUR_USB | not yet |

Other 3.5" USB screens sold under different names (XuanFang revision B, Kipye revision D, WeAct) use
related serial protocols and are not supported yet either. If you own one and can test, please open an issue.

## Themes

| | |
|---|---|
| ![sbc-dashboard theme](docs/screenshots/sbc-dashboard.png) | ![minimal theme](docs/screenshots/minimal.png) |
| `sbc-dashboard`: CPU, network and disk I/O graphs, load, memory, disk | `minimal`: large clock, bars for CPU, temperature, RAM, disk, load |
| ![thermal theme](docs/screenshots/thermal.png) | ![htop-retro theme](docs/screenshots/htop-retro.png) |
| `thermal`: temperature gauge and history, thermal zones, throttling, frequency, fan | `htop-retro`: per-core bars, memory, top processes, green terminal look |
| ![desk-clock theme](docs/screenshots/desk-clock.png) | ![weather theme](docs/screenshots/weather.png) |
| `desk-clock`: analog and digital clock, full date, quiet status line | `weather`: current weather and 5-day forecast (wbieszczady.eu or Open-Meteo) |
| ![homelab theme](docs/screenshots/homelab.png) | ![network theme](docs/screenshots/network.png) |
| `homelab`: system, all mounted disks, service checks, failed units, pending reboot | `network`: latency graph and loss, traffic of every interface including VPNs |
| ![nas theme](docs/screenshots/nas.png) | ![pihole theme](docs/screenshots/pihole.png) |
| `nas`: drives with temperature and I/O, mdadm RAID and ZFS health, volumes | `pihole`: Pi-hole or AdGuard Home queries, blocked share, clients, per-minute graph |

Screenshots are rendered with sample data: `.venv/bin/python tools/screenshots.py`.
Themes compute only the values they show: `sbc-dashboard` and `minimal` read no processes, drives or web APIs.

## Usage

```sh
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python -m tss                      # run with config.yaml
.venv/bin/python -m tss -t minimal -b 20     # other theme, 20 % backlight
.venv/bin/python -m tss --list-themes
.venv/bin/python -m tss --simulate preview.png --seconds 10   # no screen needed
.venv/bin/python -m unittest discover -s tests -t .
```

The user must be in the `dialout` group to open the serial port.

Deploy to the Orange Pi and run as a service:

```sh
tools/deploy.sh pi@orangepi.local               # rsync + virtualenv into ~/turing-screen
sudo install -m 644 systemd/turing-screen.service /etc/systemd/system/
sudo systemctl enable --now turing-screen
```

## Docker

A minimal image (Alpine, Python without pip and tests, Pillow with PNG and FreeType only, OpenSSL for the
HTTPS weather API, built `FROM scratch`):

```sh
docker compose pull && docker compose up -d   # prebuilt image: ghcr.io/spidero/turing-screen (amd64, arm64)
docker compose up -d --build                  # or build locally
docker compose logs -f
```

GitHub Actions builds the image natively on amd64 and arm64 runners and publishes it as one multi-arch
image: `latest` from `main`, `dev` from `dev`, `X.Y.Z` from version tags, `sha-<commit>` for every push.
Set `TSS_TAG=dev` in `.env` next to `compose.yaml` to follow the development branch.

`compose.yaml` runs the container as `nobody` with a read-only file system and no capabilities, on the host
network (interface rates, IP and host name), with the screen mapped to `/dev/ttyACM0`, the host root mounted
read-only at `/host` for disk widgets and `/etc/localtime` for the clock. `config.yaml` and `themes/` are
mounted from the project directory. Variables: `TSS_DEVICE` (host device, a `/dev/serial/by-id/...` path
survives renumbering) and `TSS_DIALOUT_GID` (group owning the device, default 20).
Do not run the container and the systemd service at the same time - both open the same serial port.
The `htop-retro` theme needs `pid: host` (commented out in `compose.yaml`) to see host processes.
Failed systemd units cannot be read from the container (no `systemctl`) and show as `--`.

Measured on Orange Pi Zero3 (refresh 10 s): 22 MB RSS, under 1 % of one core. Building the image on the
board itself is slow (Pillow is compiled from source; over 45 minutes on a Zero3 with an SD card), so use the
prebuilt image there.

## Configuration (`config.yaml`)

Settings for one machine can go to `config.local.yaml` next to `config.yaml`: it is read afterwards and
`tools/deploy.sh` never overwrites it. In Docker mount it with a `compose.override.yaml` (read by
`docker compose` automatically, also kept by `deploy.sh`):

```yaml
services:
  turing-screen:
    volumes:
      - ./config.local.yaml:/app/config.local.yaml:ro
```

| Key | Default | Meaning |
|---|---|---|
| `port` | `auto` | serial port, or `auto` (detect by USB id) |
| `theme` | `sbc-dashboard` | directory in `themes/` or a path |
| `brightness` | `10` | backlight 0-100 % |
| `refresh` | `1` | seconds between screen updates (min 0.5, also `-r`); a widget never refreshes more often, its own `interval` can make it slower |
| `language` | `pl` | month and weekday names (`pl`, `en`) |
| `net_interface` | `auto` | interface for network widgets |
| `disk_path` | `/` | mount point for disk widgets (also `--disk-path`) |
| `temp_sensor` | `auto` | psutil sensor name, e.g. `cpu_thermal` |
| `io_device` | `auto` | block device for disk I/O widgets, e.g. `mmcblk0p1`; `auto` = the one holding `disk_path` |
| `reset_on_start` | `false` | hardware reset at start (+5 s) |
| `on_exit` | `off` | `off` turns the screen off when stopped, `keep` leaves the last frame |
| `night` | off | `{start: "22:00", end: "07:00", brightness: 1}`: backlight at night |
| `weather` | off | `{provider: wbieszczady, city: Cisna}` (Cisna, Wetlina, Ustrzyki Dolne, Ustrzyki Górne, Lutowiska, Solina) or `{provider: open-meteo, latitude: 52.23, longitude: 21.01, name: Warszawa}`; `interval` (s, default 600) |
| `services` | none | TCP checks for `homelab`: `[{name: ssh, host: 127.0.0.1, port: 22}, ...]` (up to 6) |
| `ping` | gateway, 1.1.1.1, 8.8.8.8 | `{targets: [{name, host, port}], interval: 5, method: auto}`; `host: gateway` = default gateway. `auto` uses ICMP when `net.ipv4.ping_group_range` allows it, else the TCP connect time |
| `dns_filter` | Pi-hole on 127.0.0.1 | `{type: pihole\|pihole5\|adguard, url, password, password_file, username, interval: 30}` |
| `disks` | `auto` | mount points for `disk0`..`disk3`, or a list (`["/", "/srv"]`); `auto` finds real file systems (below `/host` in Docker) |
| `interfaces` | `auto` | interfaces for `if0`..`if3`, or a list; `auto` skips loopback, bridges and veth |
| `processes` | `8` | rows of `proc0`..`procN` |
| `public_ip` | off | `{url: "http://api.ipify.org", interval: 600}` (asks a third party, so only when set) |
| `host_root` | `auto` | host file system for `os_name` and `reboot_required`; `auto` = `disk_path` in a container |

## Writing themes

A theme is a directory in `themes/` with `theme.yaml` and optional images and fonts.
Fonts are looked up in the theme directory, then in `fonts/`.

```yaml
name: My theme
orientation: landscape        # landscape, portrait, reverse_landscape, reverse_portrait
size: [480, 320]
background: background.png    # image file or a color ("#0b0f14")
defaults: {font: RobotoMono-Bold.ttf, font_size: 12, color: "#f0f4f8"}
widgets:
  - {type: text, text: "{cpu_percent:.0f}%", pos: [56, 56], size: [48, 16], align: left, interval: 1}
  - {type: text, text: "{ip}", pos: [200, 13], size: [122, 16], baseline: 25}   # baseline: absolute y of the text baseline
  - {type: bar, value: mem_percent, pos: [19, 269], size: [206, 7], color: "#38c8d7", background: "#1f2a36"}
  - type: graph
    value: net_down
    pos: [254, 74]
    size: [208, 58]
    max: 10240
    autoscale: true
    history: 50
    color: "#82e6a0"
    fill: "#1b3a2a"            # optional area under the line
    axis: {color: "#5a7887", font_size: 9, label: "{:size}", grid: "#203040"}
  - {type: rect, pos: [12, 12], size: [456, 106], outline: "#1f2a36", fill: "#111820", radius: 10}
  - {type: image, path: logo.png, pos: [10, 10]}
  - {type: gauge, value: cpu_temp, min: 30, max: 90, pos: [16, 40], size: [200, 200], width: 16,
     color: "#56d364", background: "#1f2a36", thresholds: [[70, "#f85149"]]}   # arc, start/end in degrees
  - {type: analog_clock, pos: [14, 30], size: [220, 220], face: "#10161d", rim: "#243140", seconds: false}
  - {type: weather_icon, value: weather_icon, pos: [12, 34], size: [116, 116]}  # OpenWeatherMap codes
  - {type: text, text: "{core4_percent:.0f}%", pos: [244, 28], size: [52, 16], show_if: core4_percent}
```

`show_if: name` (or a list) draws a widget only while those values exist; `"!name"` only while a value is
missing. Themes use it to adapt to the board: a fifth core, a third disk, a fan.

Widgets without data (`rect`, `image`, `text` without `{...}`) are drawn once into the base image.
Each widget is clipped to its `pos`/`size` box; `interval` (seconds) sets how often its value is refreshed.
Text is aligned to the top of its box (`valign: top|middle|bottom`), or with `baseline: Y` to an absolute
baseline, which keeps values in line with labels painted in a background image.
`outline: "#color"` (and `outline_width`, default 2) draws a stroke around text, useful over graphs.

### Values

| Value | Description |
|---|---|
| `hostname`, `ip`, `net_interface` | text |
| `now` | current date and time |
| `uptime` | seconds since boot |
| `cpu_percent`, `cpu_freq` (MHz), `cpu_ghz`, `cpu_temp`, `gpu_temp` | numbers |
| `load1`, `load5`, `load15` | load average over 1, 5, 15 minutes (as in `uptime`) |
| `cpu_count`, `load_percent` | number of CPUs, `load1` relative to it (100 = all cores busy) |
| `mem_total`, `mem_used`, `mem_free`, `mem_percent` | bytes / % (free = available) |
| `disk_total`, `disk_used`, `disk_free`, `disk_percent` | bytes / % |
| `net_down`, `net_up` (bytes/s), `net_rx`, `net_tx` (bytes since boot) | numbers |
| `io_read`, `io_write` (bytes/s), `io_read_total`, `io_write_total`, `io_busy` (% of time the disk was busy, like `iostat %util`), `io_device` | disk I/O |
| `cpu_iowait` | % of CPU time waiting for I/O |
| `cpu_temp_min`, `cpu_temp_max` | lowest / highest CPU temperature since start |
| `swap_total`, `swap_used`, `swap_percent` | swap |

Optional groups, computed only when a theme uses them (`i` = 0, 1, 2 ...):

| Values | Description |
|---|---|
| `core{i}_percent`, `cores_count` | load of each CPU core |
| `proc{i}_name`, `_pid`, `_cpu`, `_mem` (bytes), `_mem_percent`; `procs_total`, `procs_running` | processes by CPU use |
| `temp{i}_name`, `temp{i}_value`, `temps_count` | thermal zones (`cpu`, `gpu`, `ddr` ...) |
| `trip_passive`, `trip_critical`, `temp_headroom` | throttling limit, degrees left to it |
| `cpu_freq_max`, `cpu_freq_cap`, `cpu_freq_percent` | maximum and current limit of the CPU frequency (MHz) |
| `throttled` (1/0), `throttle_status` (`OK`, `THROTTLED`, `FREQ CAP`, `UNDERVOLT`), `undervoltage` | throttling (Raspberry Pi under-voltage) |
| `fan_rpm`, `fan_level` (%) | fans (hwmon) and fan cooling devices |
| `disk{i}_name`, `_total`, `_used`, `_free`, `_percent`; `disks_count` | mounted file systems |
| `drive{i}_name`, `_model`, `_type` (SD, eMMC, HDD, SSD, NVMe), `_size`, `_temp`, `_read`, `_write`; `drives_temp_max` | block devices; SATA temperatures need the `drivetemp` kernel module |
| `raid{i}_name`, `_level`, `_disks` (`[UU]`), `_status`, `_degraded`, `_sync`, `_alert` (0/1/2); `raid_count`, `raid_degraded` | Linux software RAID (`/proc/mdstat`) |
| `zpool{i}_name`, `_state`, `_alert` | ZFS pool health |
| `if{i}_name`, `_ip`, `_state`, `_up_state`, `_speed`, `_down`, `_up`, `_rx`, `_tx` | network interfaces |
| `ping{i}_name`, `_host`, `_ms`, `_avg`, `_jitter`, `_loss`, `_ok`, `_fail`; `ping_method` | latency |
| `svc{i}_name`, `_ms`, `_ok`, `_fail`, `_state`; `services_count`, `services_down` | TCP service checks |
| `tcp_established`, `public_ip` | network state |
| `os_name`, `kernel`, `arch`, `users`, `failed_units`, `failed_status`, `reboot_required`, `reboot_status` | host |
| `dns_name`, `dns_status`, `dns_ok`, `dns_enabled`, `dns_alert`, `dns_queries`, `dns_blocked`, `dns_blocked_percent`, `dns_clients`, `dns_domains`, `dns_cached`, `dns_forwarded`, `dns_qpm`, `dns_bpm`, `dns_avg_ms` | Pi-hole / AdGuard Home |
| `weather_city`, `_temp`, `_feels`, `_desc`, `_icon`, `_wind`, `_humidity`, `_pressure`, `_sunrise`, `_sunset`, `_updated`, `_ok`; `fc{i}_date`, `_min`, `_max`, `_rain`, `_icon`, `_desc` | weather and forecast |

### Format specs

Standard Python format specs work (`{cpu_temp:.0f}`), plus:

| Spec | Example |
|---|---|
| `{x:size}`, `{x:size/M}`, `{x:size/G.1}` | `1.9G`, `1986M`, `6.9G` |
| `{x:rate}` | `5.7M/s` |
| `{x:dur}` | `0:14:05`, `5d 08:58` |
| `{now:date}`, `{now:weekday}`, `{now:%H:%M:%S}` | `29 lis 2026`, `nd`, `17:09:28` |
| `{now:longdate}`, `{now:longweekday}` | `29 listopada 2026`, `niedziela` |
| suffix `>N` / `<N` / `^N` | alignment and width, e.g. `{x:size>6}` |

Missing values are shown as `--`.

## Protocol (revision A)

Every command is 6 bytes: x, y, ex, ey (10 bits each) packed into bytes 0-4, command code in byte 5.
Serial: 115200 baud, RTS/CTS. Codes: 101 reset, 102 clear, 108 screen off, 109 screen on,
110 brightness (0 = brightest, 255 = darkest), 121 orientation (16-byte frame), 197 bitmap
(followed by RGB565 little-endian pixels of the rectangle), 69 hello.

Protocol knowledge comes from [turing-smart-screen-python](https://github.com/mathoudebine/turing-smart-screen-python);
this project shares no code with it.

## Support

turing-screen is free and open source. If it runs your screen, you can support its development:

- [GitHub Sponsors](https://github.com/sponsors/spidero)
- [PayPal](https://paypal.me/spidero)

Support is a voluntary donation and does not buy features or priority.

## License

GPL-3.0-or-later, see `LICENSE`.
Fonts: Roboto and Roboto Mono, Apache License 2.0 (`fonts/LICENSE-Roboto.txt`).
