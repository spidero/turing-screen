# turing-screen

Lightweight system monitor for the Turing Smart Screen 3.5" (hardware revision A, USB `1a86:5722`),
written from scratch in Python. Built for small ARM boards (Orange Pi Zero3): one thread, about 24 MB RAM,
starts in about 2 seconds, sends only the parts of the screen that changed.

Dependencies: `pyserial`, `Pillow`, `psutil`, `PyYAML` (no numpy).

## Themes

| `sbc-dashboard` | `minimal` |
|---|---|
| ![sbc-dashboard theme](docs/screenshots/sbc-dashboard.png) | ![minimal theme](docs/screenshots/minimal.png) |
| CPU and network graphs, load average, memory and disk | large clock, bars for CPU, temperature, RAM, disk and load |

Screenshots are rendered with sample data: `.venv/bin/python tools/screenshots.py`.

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

A minimal image (about 20 MB: Alpine, Python without pip/tests/SSL, Pillow with PNG and FreeType only,
built `FROM scratch`):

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

Measured on Orange Pi Zero3 (refresh 10 s): 22 MB RSS, under 1 % of one core. Building the image on the
board itself is slow (Pillow is compiled from source; over 45 minutes on a Zero3 with an SD card), so use the
prebuilt image there.

## Configuration (`config.yaml`)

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
```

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

### Format specs

Standard Python format specs work (`{cpu_temp:.0f}`), plus:

| Spec | Example |
|---|---|
| `{x:size}`, `{x:size/M}`, `{x:size/G.1}` | `1.9G`, `1986M`, `6.9G` |
| `{x:rate}` | `5.7M/s` |
| `{x:dur}` | `0:14:05`, `5d 08:58` |
| `{now:date}`, `{now:weekday}`, `{now:%H:%M:%S}` | `29 lis 2026`, `nd`, `17:09:28` |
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
