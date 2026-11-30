"""Theme loading and rendering.

A theme is a directory with theme.yaml (and optional images). Static widgets are baked into the
base image once; dynamic widgets are redrawn every tick into their own box, so only boxes whose
pixels really changed are sent to the screen.
"""

import datetime as dt
import logging
import math
import string
import time
from collections import deque
from pathlib import Path
from typing import Iterator, Optional

import yaml
from PIL import Image, ImageChops, ImageColor, ImageDraw, ImageFont

log = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parent.parent
THEMES_DIR = ROOT / "themes"
FONTS_DIR = ROOT / "fonts"

MONTHS = {
    "pl": ["sty", "lut", "mar", "kwi", "maj", "cze", "lip", "sie", "wrz", "paź", "lis", "gru"],
    "en": ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"],
}
WEEKDAYS = {
    "pl": ["pon", "wt", "śr", "czw", "pt", "sob", "nd"],
    "en": ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"],
}
UNITS = ["B", "K", "M", "G", "T"]


# --- value formatting -------------------------------------------------------------

def human_size(value: float, unit: Optional[str] = None, decimals: Optional[int] = None) -> str:
    """1536 -> '1.5K'. With unit fixed ('M') the value is always shown in that unit."""
    if unit:
        idx = UNITS.index(unit.upper())
    else:
        idx = 0
        while abs(value) >= 1024.0 ** (idx + 1) and idx < len(UNITS) - 1:
            idx += 1
    scaled = value / (1024.0 ** idx)
    if decimals is None:
        decimals = 1 if abs(scaled) < 10 and idx > 0 else 0
    return f"{scaled:.{decimals}f}{UNITS[idx]}"


def human_duration(seconds: float) -> str:
    seconds = int(seconds)
    days, rest = divmod(seconds, 86400)
    hours, rest = divmod(rest, 3600)
    minutes, secs = divmod(rest, 60)
    if days:
        return f"{days}d {hours:02d}:{minutes:02d}"
    return f"{hours}:{minutes:02d}:{secs:02d}"


class ValueFormatter(string.Formatter):
    """str.format with extra specs. A spec may end with an alignment like '>8' or '<10'.

    {x:size}  {x:size/M}  {x:size/G.1}   bytes, auto or fixed unit, optional decimals
    {x:rate}                              bytes per second, e.g. '5.7M/s'
    {x:dur}                               seconds as '1d 02:14' or '0:14:05'
    {now:date}  {now:weekday}             localized date ('29 lis 2026'), weekday name
    {now:%H:%M:%S}                        any strftime pattern
    Missing values (None) are shown as '--'.
    """

    def __init__(self, language: str = "pl"):
        super().__init__()
        self.language = language if language in MONTHS else "en"

    @staticmethod
    def _split_align(spec: str):
        for i, ch in enumerate(spec):
            if ch in "<>^" and spec[i + 1:].isdigit():
                return spec[:i], spec[i:]
        return spec, ""

    def format_field(self, value, spec):
        base, align = self._split_align(spec)
        kind, _, arg = base.partition("/")
        if value is None or (isinstance(value, float) and math.isnan(value)):
            text = "--"
        elif kind in ("size", "rate"):
            unit, _, dec = arg.partition(".")
            text = human_size(float(value), unit or None, int(dec) if dec else None)
            if kind == "rate":
                text += "/s"
        elif kind == "dur":
            text = human_duration(value)
        elif kind == "date" and isinstance(value, dt.datetime):
            text = f"{value.day} {MONTHS[self.language][value.month - 1]} {value.year}"
        elif kind == "weekday" and isinstance(value, dt.datetime):
            text = WEEKDAYS[self.language][value.weekday()]
        else:
            return super().format_field(value, spec)
        return format(text, align) if align else text


# --- helpers ----------------------------------------------------------------------

def parse_color(value, default=(255, 255, 255)):
    if value is None:
        return default
    if isinstance(value, str):
        value = value.strip()
        if "," in value and not value.startswith(("#", "rgb")):
            return tuple(int(p) for p in value.split(","))
        return ImageColor.getrgb(value)
    return tuple(int(p) for p in value)


def parse_thresholds(spec) -> list:
    """[[limit, color], ...] -> sorted [(limit, rgb)]; the last limit <= value wins."""
    return sorted((float(limit), parse_color(color)) for limit, color in (spec or []))


def threshold_color(base, thresholds, value):
    color = base
    if value is not None and thresholds:
        for limit, c in thresholds:
            if float(value) >= limit:
                color = c
    return color


_font_cache = {}


def load_font(name: str, size: int, theme_dir: Path) -> ImageFont.FreeTypeFont:
    key = (name, size, theme_dir)
    if key not in _font_cache:
        for candidate in (theme_dir / name, FONTS_DIR / name, Path(name)):
            if candidate.is_file():
                _font_cache[key] = ImageFont.truetype(str(candidate), size)
                break
        else:
            raise FileNotFoundError(f"font not found: {name}")
    return _font_cache[key]


# --- widgets ----------------------------------------------------------------------

class Widget:
    dynamic = True

    def __init__(self, spec: dict, theme: "Theme"):
        self.spec = spec
        self.theme = theme
        x, y = spec.get("pos", (0, 0))
        w, h = spec.get("size", (0, 0))
        self.box = (int(x), int(y), int(x) + int(w), int(y) + int(h))
        self.interval = float(spec.get("interval", 1))
        self._last_update = -math.inf
        self.state = None

    @property
    def size(self):
        return self.box[2] - self.box[0], self.box[3] - self.box[1]

    def maybe_update(self, values: dict, now: float) -> bool:
        """Refresh the value if the interval elapsed. True = the widget must be repainted."""
        if now - self._last_update >= self.interval - 0.05:
            self._last_update = now
            return self.update(values)
        return False

    def update(self, values: dict) -> bool:
        return False

    def draw(self, canvas: Image.Image):
        """Draw onto a crop of the widget box (clipped to the box)."""
        pass

    def font(self):
        return load_font(self.spec.get("font", self.theme.defaults.get("font", "RobotoMono-Bold.ttf")),
                         int(self.spec.get("font_size", self.theme.defaults.get("font_size", 12))),
                         self.theme.dir)


class TextWidget(Widget):
    def __init__(self, spec, theme):
        super().__init__(spec, theme)
        self.template = str(spec.get("text", ""))
        self.dynamic = "{" in self.template
        self.color = parse_color(spec.get("color", theme.defaults.get("color")))
        # Optional outline (stroke) keeps text readable when drawn over a graph
        self.outline = parse_color(spec["outline"]) if "outline" in spec else None
        self.outline_width = int(spec.get("outline_width", 2)) if self.outline else 0
        # Optional colour by value: color_by: cpu_temp, thresholds: [[70, "#f85149"]]
        self.color_by = spec.get("color_by")
        self.thresholds = parse_thresholds(spec.get("thresholds"))
        self.cur_color = self.color
        self.align = spec.get("align", "left")
        self.valign = spec.get("valign", "top")
        # Optional absolute screen y of the text baseline: aligns values with labels in a background image
        self.baseline = int(spec["baseline"]) - self.box[1] if "baseline" in spec else None
        if not self.dynamic:
            self.state = self.template

    def update(self, values):
        try:
            text = self.theme.formatter.vformat(self.template, (), values)
        except (KeyError, ValueError, TypeError) as e:
            log.warning("text %r: %s", self.template, e)
            text = "?"
        color = threshold_color(self.color, self.thresholds, values.get(self.color_by)) if self.color_by else self.color
        changed = (text, color) != (self.state, self.cur_color)
        self.state, self.cur_color = text, color
        return changed

    def draw(self, canvas):
        if not self.state:
            return
        w, h = canvas.size
        x = {"left": 0, "center": w // 2, "right": w}[self.align]
        if self.baseline is not None:
            y, v = self.baseline, "s"
        else:
            y = {"top": 0, "middle": h // 2, "bottom": h}[self.valign]
            v = {"top": "t", "middle": "m", "bottom": "b"}[self.valign]
        anchor = {"left": "l", "center": "m", "right": "r"}[self.align] + v
        ImageDraw.Draw(canvas).text((x, y), self.state, font=self.font(), fill=self.cur_color, anchor=anchor,
                                    stroke_width=self.outline_width, stroke_fill=self.outline)


class BarWidget(Widget):
    def __init__(self, spec, theme):
        super().__init__(spec, theme)
        self.key = spec["value"]
        self.min = float(spec.get("min", 0))
        self.max = float(spec.get("max", 100))
        self.color = parse_color(spec.get("color"))
        self.background = parse_color(spec["background"]) if "background" in spec else None
        self.outline = parse_color(spec["outline"]) if "outline" in spec else None
        self.thresholds = parse_thresholds(spec.get("thresholds"))
        self.cur_color = self.color
        self.state = 0

    def update(self, values):
        v = values.get(self.key)
        frac = 0.0 if v is None else max(0.0, min(1.0, (float(v) - self.min) / (self.max - self.min)))
        filled = round(frac * self.size[0])
        color = threshold_color(self.color, self.thresholds, v)
        changed = (filled, color) != (self.state, self.cur_color)
        self.state, self.cur_color = filled, color
        return changed

    def draw(self, canvas):
        w, h = canvas.size
        d = ImageDraw.Draw(canvas)
        if self.background:
            d.rectangle((0, 0, w - 1, h - 1), fill=self.background)
        filled = self.state
        if filled > 0:
            d.rectangle((0, 0, filled - 1, h - 1), fill=self.cur_color)
        if self.outline:
            d.rectangle((0, 0, w - 1, h - 1), outline=self.outline)


class GraphWidget(Widget):
    """Scrolling line graph, newest value on the right.

    One series:   value: cpu_percent, color: "#fa5a3c"
    Several:      series: [{value: net_down, color: "#4fb3ff"}, {value: net_up, color: "#c39bff"}]
    All series share one scale (autoscale uses the highest value of any series).
    """

    def __init__(self, spec, theme):
        super().__init__(spec, theme)
        series = spec.get("series") or [{"value": spec["value"], "color": spec.get("color"),
                                         "fill": spec.get("fill")}]
        n = int(spec.get("history", 60))
        self.series = [{
            "key": item["value"],
            "color": parse_color(item.get("color")),
            "fill": parse_color(item["fill"]) if item.get("fill") else None,
            "history": deque([None] * n, maxlen=n),
        } for item in series]
        self.min = float(spec.get("min", 0))
        self.max = float(spec.get("max", 100))
        self.autoscale = bool(spec.get("autoscale", False))
        self.line_width = int(spec.get("line_width", 2))
        axis = spec.get("axis", {}) or {}
        self.axis = bool(axis) if not isinstance(axis, bool) else axis
        axis = axis if isinstance(axis, dict) else {}
        self.axis_color = parse_color(axis.get("color", "#7f9aab"))
        self.axis_font_size = int(axis.get("font_size", 9))
        self.axis_label = axis.get("label", "{:.0f}")
        self.axis_outline = parse_color(axis.get("outline")) if axis.get("outline") else None
        self.grid = parse_color(axis["grid"]) if "grid" in axis else None
        self.state = None  # (segments per series, label) in pixels

    def update(self, values):
        for item in self.series:
            v = values.get(item["key"])
            item["history"].append(None if v is None else float(v))
        state = self._geometry()
        changed = state != self.state
        self.state = state
        return changed

    def _scale(self):
        lo, hi = self.min, self.max
        if self.autoscale:
            data = [v for item in self.series for v in item["history"] if v is not None]
            peak = max(data) if data else 0.0
            hi = max(peak * 1.15, self.max)
        return lo, hi if hi > lo else lo + 1

    def _geometry(self):
        """Line segments rounded to pixels plus the axis label; equal geometry = identical image."""
        w, h = self.size
        lo, hi = self._scale()
        pad = self.line_width // 2
        span = h - 1 - 2 * pad
        lines = []
        for item in self.series:
            history = item["history"]
            step = (w - 1) / max(len(history) - 1, 1)
            segments, points = [], []
            for i, v in enumerate(history):
                if v is None:
                    if len(points) > 1:
                        segments.append(tuple(points))
                    points = []
                    continue
                frac = (min(max(v, lo), hi) - lo) / (hi - lo)
                points.append((round(i * step), round(pad + span * (1 - frac))))
            if len(points) > 1:
                segments.append(tuple(points))
            lines.append(tuple(segments))
        label = self.theme.formatter.format(self.axis_label, hi) if self.axis else ""
        return tuple(lines), label

    def draw(self, canvas):
        w, h = canvas.size
        d = ImageDraw.Draw(canvas)
        lines, label = self.state or ((), "")
        if self.grid:
            for frac in (0.25, 0.5, 0.75):
                yy = round((h - 1) * frac)
                d.point([(xx, yy) for xx in range(0, w, 4)], fill=self.grid)
        for item, segments in zip(self.series, lines):
            for seg in segments:
                seg = list(seg)
                if item["fill"]:
                    d.polygon(seg + [(seg[-1][0], h - 1), (seg[0][0], h - 1)], fill=item["fill"])
                d.line(seg, fill=item["color"], width=self.line_width, joint="curve")
        if self.axis:
            d.line((0, 0, 0, h - 1), fill=self.axis_color)
            d.line((0, h - 1, w - 1, h - 1), fill=self.axis_color)
            font = load_font("Roboto-Bold.ttf", self.axis_font_size, self.theme.dir)
            # Outline in the background color keeps the label readable over the lines
            outline = self.axis_outline or canvas.getpixel((w - 1, 0))
            d.text((3, 1), label, font=font, fill=self.axis_color, anchor="lt",
                   stroke_width=2, stroke_fill=outline)


class RectWidget(Widget):
    dynamic = False

    def draw(self, canvas):
        w, h = canvas.size
        fill = parse_color(self.spec["fill"]) if "fill" in self.spec else None
        outline = parse_color(self.spec["outline"]) if "outline" in self.spec else None
        ImageDraw.Draw(canvas).rounded_rectangle(
            (0, 0, w - 1, h - 1), radius=int(self.spec.get("radius", 0)),
            fill=fill, outline=outline, width=int(self.spec.get("width", 1)))


class ImageWidget(Widget):
    dynamic = False

    def __init__(self, spec, theme):
        super().__init__(spec, theme)
        self.image = Image.open(theme.dir / spec["path"]).convert("RGBA")
        if spec.get("size"):
            self.image = self.image.resize(self.size)
        else:
            x, y = self.box[:2]
            self.box = (x, y, x + self.image.width, y + self.image.height)

    def draw(self, canvas):
        canvas.paste(self.image, (0, 0), self.image)


WIDGETS = {"text": TextWidget, "bar": BarWidget, "graph": GraphWidget, "rect": RectWidget, "image": ImageWidget}


# --- theme ------------------------------------------------------------------------

def list_themes() -> list:
    return sorted(p.parent.name for p in THEMES_DIR.glob("*/theme.yaml"))


class Theme:
    def __init__(self, name_or_path: str, language: str = "pl"):
        path = Path(name_or_path)
        self.dir = path if path.is_dir() else THEMES_DIR / name_or_path
        data = yaml.safe_load((self.dir / "theme.yaml").read_text(encoding="utf-8"))
        self.name = data.get("name", self.dir.name)
        self.orientation = data.get("orientation", "landscape")
        self.size = tuple(data.get("size", (480, 320)))
        self.defaults = data.get("defaults", {}) or {}
        self.formatter = ValueFormatter(data.get("language", language))

        bg = data.get("background", "#000000")
        if (self.dir / str(bg)).is_file():
            self.base = Image.open(self.dir / bg).convert("RGB").resize(self.size)
        else:
            self.base = Image.new("RGB", self.size, parse_color(bg))

        self.widgets = []
        for spec in data.get("widgets", []):
            cls = WIDGETS.get(spec.get("type"))
            if cls is None:
                raise ValueError(f"unknown widget type: {spec.get('type')}")
            widget = cls(spec, self)
            if widget.dynamic:
                self.widgets.append(widget)
            else:
                self._paint(self.base, widget)  # static: bake into the base image once

    @staticmethod
    def _paint(frame: Image.Image, widget: Widget):
        if widget.size[0] <= 0 or widget.size[1] <= 0:
            return
        region = frame.crop(widget.box)
        widget.draw(region)
        frame.paste(region, widget.box[:2])


class Renderer:
    """Keeps a persistent frame, repaints only widgets whose state changed and yields
    only the regions that differ from what is on the screen."""

    def __init__(self, theme: Theme):
        self.theme = theme
        self.frame = None
        self.sent = None      # None = screen content unknown, next changes() sends the full frame
        self._dirty = []      # [(box, previous pixels)] from the last render()
        # Widgets whose boxes overlap must be repainted together (repaint starts from the base)
        ws = theme.widgets
        self._overlaps = {
            id(a): [b for b in ws if b is not a and a.box[0] < b.box[2] and b.box[0] < a.box[2]
                    and a.box[1] < b.box[3] and b.box[1] < a.box[3]]
            for a in ws
        }

    def render(self, values: dict, now: Optional[float] = None) -> Image.Image:
        now = time.monotonic() if now is None else now
        if self.frame is None:
            self.frame = self.theme.base.copy()
            for widget in self.theme.widgets:
                widget.maybe_update(values, now)
                Theme._paint(self.frame, widget)
            self._dirty = []
            return self.frame

        changed = {id(w) for w in self.theme.widgets if w.maybe_update(values, now)}
        for wid in list(changed):
            changed.update(id(o) for o in self._overlaps[wid])
        self._dirty = []
        for widget in self.theme.widgets:
            if id(widget) in changed and widget.size[0] > 0 and widget.size[1] > 0:
                previous = self.frame.crop(widget.box)
                region = self.theme.base.crop(widget.box)
                widget.draw(region)
                self.frame.paste(region, widget.box[:2])
                self._dirty.append((widget.box, previous))
        return self.frame

    def changes(self, frame: Image.Image) -> Iterator:
        """Yield (x, y, image) regions that differ from what is on the screen."""
        if self.sent is None:
            self.sent = True
            yield 0, 0, frame.copy()
            return
        for box, previous in self._dirty:
            diff = ImageChops.difference(frame.crop(box), previous).getbbox()
            if diff:
                x0, y0, x1, y1 = diff
                yield box[0] + x0, box[1] + y0, frame.crop((box[0] + x0, box[1] + y0, box[0] + x1, box[1] + y1))
