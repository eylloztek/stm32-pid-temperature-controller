import tkinter as tk
from tkinter import ttk, messagebox, simpledialog

import json
import math
import os
import queue
import re
import sys
import threading
from collections import deque
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import NamedTuple

import serial
import serial.tools.list_ports


MAX_INTERVALS = 2000


def user_settings_directory():
    return Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "PID-Temperature-GUI"


def pid_settings_directory():
    # A bundled app's __file__ can point into a temporary extraction directory.
    if getattr(sys, "frozen", False):
        return user_settings_directory()
    return Path(__file__).resolve().parent


class TemperatureScale(NamedTuple):
    """Use integer millidegrees for exact tick placement, including fractional steps."""

    minimum: int
    maximum: int
    step: int

    @classmethod
    def parse(cls, minimum, maximum, step):
        values = []
        for raw in (minimum, maximum, step):
            value = str(raw).strip().replace(",", ".")
            if not re.fullmatch(r"[+-]?(?:[0-9]{1,5}(?:\.[0-9]{0,3})?|\.[0-9]{1,3})", value):
                raise ValueError("Enter numbers with up to 5 integer and 3 decimal digits.")
            values.append(int(Decimal(value) * 1000))
        low, high, spacing = values
        if low >= high:
            raise ValueError("Minimum must be lower than maximum.")
        if not 0 < spacing <= high - low:
            raise ValueError("Grid step must be positive and cannot exceed the temperature span.")
        if high - low > MAX_INTERVALS * spacing:
            raise ValueError(f"Use a larger step or a smaller range (maximum {MAX_INTERVALS:,} intervals).")
        return cls(low, high, spacing)

    @property
    def intervals(self):
        return (self.maximum - self.minimum) / self.step

    @staticmethod
    def label(value):
        return f"{value / 1000:.3f}".rstrip("0").rstrip(".")

    def fields(self):
        return [self.label(v) for v in self]

    def grid(self, height):
        # Preserve the exact upper limit even if the final interval is shorter.
        span = self.maximum - self.minimum
        spacing = height / self.intervals
        stride = max(1, math.ceil(14 / spacing))
        line_stride = 1 if spacing >= 2 else stride
        for i, value in enumerate(range(self.minimum, self.maximum, self.step * line_stride)):
            offset = round(height * (value - self.minimum) / span)
            if height - offset < 2:
                continue
            label = (i * line_stride) % stride == 0 and height - offset >= 14
            yield offset, value, label
        yield height, self.maximum, True


class ScaleDialog(simpledialog.Dialog):
    def __init__(self, parent, scale, default):
        self.scale = scale
        self.default = default
        super().__init__(parent, "Temperature axis")

    def body(self, parent):
        self.entries = []
        for row, name in enumerate(("Minimum (°C)", "Maximum (°C)", "Grid step (°C)")):
            ttk.Label(parent, text=name).grid(row=row, column=0, sticky="w", padx=8, pady=5)
            entry = ttk.Entry(parent, width=17)
            entry.grid(row=row, column=1, sticky="ew", padx=8, pady=5)
            self.entries.append(entry)
        self.fill(self.scale)
        ttk.Label(parent, text=f"Up to {MAX_INTERVALS:,} intervals. Decimals: 0.5 or 0,5.\nDisplay only. No commands are sent to the device.",
                  justify="left").grid(row=3, column=0, columnspan=2, sticky="w", padx=8, pady=6)
        return self.entries[0]

    def fill(self, scale):
        for entry, value in zip(self.entries, scale.fields()):
            entry.delete(0, tk.END)
            entry.insert(0, value)

    def buttonbox(self):
        box = ttk.Frame(self)
        box.pack(fill=tk.X, padx=12, pady=(4, 12))
        ttk.Button(box, text="Reset", command=lambda: self.fill(self.default)).pack(side=tk.LEFT)
        ttk.Button(box, text="Cancel", command=self.cancel).pack(side=tk.RIGHT)
        ttk.Button(box, text="Apply", command=self.ok).pack(side=tk.RIGHT, padx=6)
        self.bind("<Return>", self.ok)
        self.bind("<Escape>", self.cancel)

    def validate(self):
        try:
            self.selection = TemperatureScale.parse(*(entry.get() for entry in self.entries))
        except ValueError as exc:
            messagebox.showerror("Invalid temperature scale", str(exc), parent=self)
            return False
        return True

    def apply(self):
        self.result = self.selection


class TemperaturePlot:
    """Draw the chart with Tk primitives, keeping grid and line items between samples."""

    SERIES = (("Temperature", "#1f77b4"), ("Set Point", "#e87914"), ("PID Output", "#249146"))

    # Pixels per grid interval. Zero fits the entire range into the panel.
    ROW_HEIGHTS = (0, 6, 9, 12, 16, 24, 32, 48)
    DETAIL = 16
    TOP = 12
    BOTTOM = 12

    def __init__(self, parent, ticks):
        self.settings_path = user_settings_directory() / "graph_settings.json"
        self.default = TemperatureScale.parse(ticks[0], ticks[-1], ticks.step)
        self.presets = [TemperatureScale.parse(ticks[0], high, ticks.step)
                        for high in sorted({160, ticks[-1], 950})]
        self.custom = self.default
        self.scale = self.read_settings()
        self.row_height = self.DETAIL
        self.size = None
        self.x_limits = self.pid_limits = None
        self.traces = [[], [], []]
        self.pending = None
        self.data = ((), (), (), ())
        self.anchor = (25.0, None)
        self.focus_first_sample = True

        bar = tk.Frame(parent, bg="#d7e8f6")
        bar.pack(fill=tk.X, pady=(0, 6))
        labels = [f"{p.label(p.minimum)} to {p.label(p.maximum)} °C" for p in self.presets]
        self.ranges = ttk.Combobox(bar, width=22, state="readonly", values=labels + ["Custom..."])
        self.show_selection()
        self.ranges.pack(side=tk.LEFT, padx=(0, 8))
        self.ranges.bind("<<ComboboxSelected>>", self.change_range)

        self.minus = ttk.Button(bar, text="−", width=3, command=lambda: self.zoom(-1))
        self.plus = ttk.Button(bar, text="+", width=3, command=lambda: self.zoom(1))
        self.zoom_label = tk.Label(bar, width=7, bg="#d7e8f6")
        for widget in (self.minus, self.zoom_label, self.plus):
            widget.pack(side=tk.LEFT)
        ttk.Button(bar, text="Fit", width=5, command=lambda: self.set_zoom(0)).pack(side=tk.LEFT, padx=(8, 2))
        ttk.Button(bar, text="Go to data", width=11, command=self.go_to_data).pack(side=tk.LEFT)

        # Keep the legend and the sample axis visible while the graph scrolls.
        self.header = tk.Canvas(parent, height=50, bg="white", highlightthickness=0, borderwidth=0)
        self.header.pack(fill=tk.X)
        self.footer = tk.Canvas(parent, height=42, bg="white", highlightthickness=0, borderwidth=0)
        self.footer.pack(side=tk.BOTTOM, fill=tk.X)

        # Use the canvas's virtual coordinates rather than a tall bitmap or a second plot.
        self.frame = tk.Canvas(parent, bg="white", highlightthickness=0, borderwidth=0)
        self.scrollbar = ttk.Scrollbar(parent, orient=tk.VERTICAL, command=self.scroll)
        self.scrollbar.pack(side=tk.RIGHT, fill=tk.Y)
        self.frame.configure(yscrollcommand=self.scrollbar.set)
        self.frame.pack(fill=tk.BOTH, expand=True)
        self.frame.bind("<Configure>", self.request_draw)
        for event in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
            self.frame.bind(event, self.on_wheel)
        self.frame.bind("<ButtonPress-1>", self.start_drag)
        self.frame.bind("<B1-Motion>", self.drag)
        self.frame.bind("<ButtonRelease-1>", lambda event: self.frame.configure(cursor=""))

    def read_settings(self):
        try:
            config = json.loads(self.settings_path.read_text(encoding="utf-8"))
            scale = TemperatureScale.parse(config["minimum"], config["maximum"], config["step"])
            self.custom = scale
            if config["active"] == "custom":
                return scale
            return next(p for p in self.presets if p.maximum / 1000 == config["active"])
        except (OSError, ValueError, KeyError, TypeError, StopIteration, RecursionError):
            return self.default

    def save_settings(self):
        config = dict(zip(("minimum", "maximum", "step"), self.custom.fields()))
        config["active"] = self.scale.maximum / 1000 if self.scale in self.presets else "custom"
        temp = None
        try:
            self.settings_path.parent.mkdir(parents=True, exist_ok=True)
            with NamedTemporaryFile(mode="w", encoding="utf-8", dir=self.settings_path.parent,
                                    delete=False) as stream:
                temp = Path(stream.name)
                json.dump(config, stream, indent=2)
            temp.replace(self.settings_path)
        except OSError as exc:
            if temp is not None:
                try:
                    temp.unlink(missing_ok=True)
                except OSError:
                    pass
            messagebox.showwarning("Graph settings", f"Settings apply to this session only.\n{exc}",
                                   parent=self.frame)

    def show_selection(self):
        if self.scale in self.presets:
            self.ranges.current(self.presets.index(self.scale))
        else:
            low, high, _ = self.scale.fields()
            self.ranges.set(f"{low} to {high} °C *")

    def change_range(self, _event=None):
        index = self.ranges.current()
        if index == len(self.presets):
            self.show_selection()
            dialog = ScaleDialog(self.frame.winfo_toplevel(), self.custom, self.default)
            if dialog.result is None:
                return
            self.custom = self.scale = dialog.result
        elif 0 <= index < len(self.presets):
            self.scale = self.presets[index]
        else:
            return
        self.show_selection()
        self.anchor = (self.latest_temperature(), None)
        self.row_height = min(self.row_height, self.ROW_HEIGHTS[-1])
        self.request_draw()
        self.save_settings()

    def latest_temperature(self):
        for series in self.data[1:3]:
            if series and math.isfinite(series[-1]):
                return series[-1]
        return 25.0

    def go_to_data(self):
        self.anchor = (self.latest_temperature(), None)
        self.row_height = max(self.DETAIL, self.row_height)
        self.request_draw()

    def temperature_at(self, y):
        # Use the last rendered scale while a resize or another zoom is pending.
        scale = self.size[2]
        fraction = (self.frame.canvasy(y) - self.TOP) / self.height
        return (scale.maximum - fraction * (scale.maximum - scale.minimum)) / 1000

    def set_zoom(self, row_height, y=None):
        if self.size and self.anchor is None:
            pos = self.size[1] / 2 if y is None else y
            self.anchor = (self.temperature_at(pos), y)
        self.row_height = row_height
        self.focus_first_sample = False
        self.request_draw()

    def zoom_levels(self):
        fit = (self.frame.winfo_height() - self.TOP - self.BOTTOM) / self.scale.intervals
        heights = self.ROW_HEIGHTS
        if self.scale.intervals < 20:
            heights += (64, 96, 128, 192, 256, 384, 512, 768, 1024, 1536, 2048)
        return [0] + [step for step in heights if step > fit and step > 0]

    def zoom(self, direction, y=None):
        levels = self.zoom_levels()
        current = self.row_height if self.row_height in levels else 0
        index = levels.index(current) + direction
        if 0 <= index < len(levels):
            self.set_zoom(levels[index], y)

    def scroll(self, *args):
        self.focus_first_sample = False
        self.frame.yview(*args)

    def on_wheel(self, event):
        if event.num in (4, 5):
            steps = 1 if event.num == 4 else -1
        elif event.delta:
            steps = (1 if event.delta > 0 else -1) * max(1, abs(event.delta) // 120)
        else:
            return "break"
        if event.state & 0x0004:  # Control
            self.zoom(1 if steps > 0 else -1, event.y)
        else:
            self.scroll("scroll", -steps, "units")
        return "break"

    def start_drag(self, event):
        self.frame.scan_mark(0, event.y)
        self.frame.configure(cursor="hand2")

    def drag(self, event):
        self.focus_first_sample = False
        self.frame.scan_dragto(0, event.y, gain=1)

    def set_data(self, samples, temperature, setpoint, output):
        # Hold references to the bounded history buffers, not copies of them.
        self.data = (samples, temperature, setpoint, output)
        if self.focus_first_sample and temperature:
            self.anchor = (self.latest_temperature(), None)
            self.focus_first_sample = False
        self.request_draw()

    def request_draw(self, event=None):
        if self.pending is None:
            self.pending = self.frame.after(33, self.draw)

    def layout(self, w, viewport):
        if self.size and self.anchor is None:
            self.anchor = (self.temperature_at(self.size[1] / 2), None)
        self.header.delete("all")
        self.footer.delete("all")
        self.frame.delete("all")
        self.traces = [[], [], []]
        self.x_limits = self.pid_limits = None
        self.size = (w, viewport, self.scale, self.row_height)
        self.left, self.top = (66 if self.scale in self.presets else 100), self.TOP
        self.width = w - self.left - 74
        self.height = max(viewport - self.TOP - self.BOTTOM, round(self.scale.intervals * self.row_height))
        h = self.height + self.TOP + self.BOTTOM
        self.frame.configure(scrollregion=(0, 0, w, h))
        self.minus.configure(state="disabled" if h == viewport else "normal")
        at_max = self.row_height >= self.zoom_levels()[-1]
        self.plus.configure(state="disabled" if at_max else "normal")
        self.zoom_label.configure(text="Fit" if h == viewport else f"{self.row_height / self.DETAIL:.0%}")

        text = self.frame.create_text
        for offset, value, show_label in self.scale.grid(self.height):
            y = self.top + self.height - offset
            if show_label:
                text(self.left - 8, y, text=self.scale.label(value), anchor="e", font=("Segoe UI", -11))
            color = "#bdc8d2" if value % (4 * self.scale.step) == 0 else "#e5e9ed"
            self.frame.create_line(self.left, y, self.left + self.width, y, fill=color)
        self.frame.create_rectangle(self.left, self.top, self.left + self.width, self.top + self.height, outline="#73818d")

        # Clip traces to the plot without altering any measurements.
        for y1, y2 in ((0, self.top - 1), (self.top + self.height + 1, h)):
            self.frame.create_rectangle(self.left, y1, self.left + self.width + 2, y2, fill="white",
                                        outline="", tags="margin")
        center = self.left + self.width / 2
        middle = self.top + self.height / 2
        self.header.create_text(center, 16, text="PID Temperature Response", font=("Segoe UI", -16, "bold"))
        self.footer.create_text(center, 28, text="Sample", font=("Segoe UI", -13))
        text(16, middle, text="Temperature / Set Point (°C)", angle=90, font=("Segoe UI", -13))
        text(w - 16, middle, text="PID Output / PWM (%)", angle=90, font=("Segoe UI", -13))
        for i, (name, color) in enumerate(self.SERIES):
            x = center - 219 + 150 * i
            self.header.create_line(x, 39, x + 22, 39, fill=color, width=2)
            unit = "%" if i == 2 else "°C"
            self.header.create_text(x + 28, 39, text=f"{name} ({unit})", anchor="w", font=("Segoe UI", -12))

    def update_axes(self, samples, output):
        first, last = (samples[0], samples[-1]) if samples else (0, 100)
        if first == last:
            first, last = first - 1, last + 1

        if self.x_limits != (first, last):
            self.x_limits = (first, last)
            self.footer.delete("samples")
            self.frame.delete("sample_grid")
            count = min(5, last - first)
            for i in range(count + 1):
                value = first + round(i * (last - first) / count)
                x = round((value - first) * self.width / (last - first))
                self.footer.create_text(self.left + x, 9,
                                       text=str(value), font=("Segoe UI", -11), tags="samples")
                if 0 < i < count:
                    self.frame.create_line(self.left + x, self.top, self.left + x, self.top + self.height,
                                           fill="#e5e9ed", tags="sample_grid")
            self.frame.tag_lower("sample_grid")

        values = [v for v in output if math.isfinite(v)]
        low, high = 0.0, 100.0
        if values:
            low, high = min(values), max(values)
            span = high - low
            padding = (10.0 - span) / 2 if span < 10 else 0.15 * span
            low, high = low - padding, high + padding

        if self.pid_limits != (low, high):
            self.pid_limits = (low, high)
            self.frame.delete("pwm")
            count = max(5, self.height // 110)
            for i in range(count + 1):
                y = self.top + self.height * (1 - i / count)
                value = low + (high - low) * i / count
                label = f"{value:.2f}".rstrip("0").rstrip(".")
                self.frame.create_text(self.left + self.width + 8, y, text=label, anchor="w",
                                       font=("Segoe UI", -11), tags="pwm")

    def draw_trace(self, index, xs, values, limits):
        low, high = limits
        scale = self.height / (high - low)
        color = self.SERIES[index][1]
        items = self.traces[index]
        used = 0
        points = []

        # Missing PWM readings must break the trace instead of joining across gaps.
        def finish_segment():
            nonlocal used
            if not points:
                return
            if len(points) == 2:
                points.extend((points[0] + 0.5, points[1]))
            if used == len(items):
                items.append(self.frame.create_line(*points, fill=color, width=2, capstyle="round"))
                self.frame.tag_lower(items[-1], "margin")
            else:
                self.frame.coords(items[used], *points)
            used += 1
            points.clear()

        # Intersect crossing segments with the selected range. Off-screen values
        # must not produce false plateaus or huge coordinates on a narrow scale.
        previous = None
        for x, value in zip(xs, values):
            if not math.isfinite(value):
                finish_segment()
                previous = None
                continue
            inside = low <= value <= high
            if previous is not None:
                px, pv = previous
                if (pv < low <= value) or (pv > high >= value):
                    edge = low if pv < low else high
                    cross = px + (x - px) * ((edge - pv) / (value - pv))
                    points.extend((cross, self.top + (high - edge) * scale))
                if (pv >= low > value) or (pv <= high < value):
                    edge = low if value < low else high
                    cross = px + (x - px) * ((edge - pv) / (value - pv))
                    points.extend((cross, self.top + (high - edge) * scale))
                    finish_segment()
            if inside:
                points.extend((x, self.top + (high - value) * scale))
            previous = (x, value)
        finish_segment()
        for item in items[used:]:
            self.frame.delete(item)
        del items[used:]

    def draw(self):
        self.pending = None
        w, h = self.frame.winfo_width(), self.frame.winfo_height()
        if w < 200 or h < 140:
            return
        if self.size != (w, h, self.scale, self.row_height):
            self.layout(w, h)
        if self.anchor is not None:
            value, pointer = self.anchor
            fraction = (self.scale.maximum - value * 1000) / (self.scale.maximum - self.scale.minimum)
            fraction = max(0.0, min(1.0, fraction))
            offset = self.top + fraction * self.height - (h / 2 if pointer is None else pointer)
            self.frame.yview_moveto(offset / (self.top + self.height + self.BOTTOM))
            self.anchor = None
        samples, temperature, setpoint, output = self.data
        self.update_axes(samples, output)
        first, last = self.x_limits
        scale = self.width / (last - first)
        xs = [self.left + (sample - first) * scale for sample in samples]
        limits = self.scale.minimum / 1000, self.scale.maximum / 1000
        self.draw_trace(0, xs, temperature, limits)
        self.draw_trace(1, xs, setpoint, limits)
        self.draw_trace(2, xs, output, self.pid_limits)


class PIDTemperatureControllerGUI:
    TEMPERATURE_MIN_C = -60
    TEMPERATURE_MAX_C = 900
    TEMPERATURE_TICK_C = 5
    RX_QUEUE_SIZE = 512
    RX_BATCH_SIZE = 32

    UART_VALUE_PATTERN = re.compile(
        r"([A-Za-z][A-Za-z0-9_ °C%/-]*)\s*[:=]\s*"
        r"([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)"
    )

    KEYED_NUMERIC_PATTERN = re.compile(
        r"\b("
        r"Set\s*Point|Target\s*Cycles|PID\s*Output|Fan\s*PWM|"
        r"Measured\s*Temperature|Temperature|Humidity|Pressure|"
        r"Cycle|Output|PWM|Temp|Ku|Tu|Kp|Ki|Kd"
        r")\s*[:=]\s*"
        r"([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)",
        re.IGNORECASE
    )

    UART_MODE_PATTERN = re.compile(
        r"\bMode\s*[:=]\s*([A-Za-z_ -]+)",
        re.IGNORECASE
    )

    AUTOTUNE_STATE_PATTERN = re.compile(
        r"\bAutotune\s*[:=]\s*([A-Za-z_]+)",
        re.IGNORECASE
    )

    AUTOTUNE_RULE_PATTERN = re.compile(
        r"\bRule\s*[:=]\s*([A-Za-z_]+)",
        re.IGNORECASE
    )

    AUTOTUNE_REASON_PATTERN = re.compile(
        r"\bReason\s*[:=]\s*([A-Za-z_]+)",
        re.IGNORECASE
    )

    SAVED_PID_STATE_PATTERN = re.compile(
        r"\bSavedPID\s*[:=]\s*([A-Za-z_]+)",
        re.IGNORECASE
    )

    PID_AUTOTUNE_MODES = {
        "Basic PID": "BASIC",
        "Less Overshoot": "LESS_OVERSHOOT",
        "No Overshoot": "NO_OVERSHOOT"
    }

    PID_GAIN_PRESETS = {
        "Ziegler-Nichols": {
            "rule": "ziegler-nichols",
            "kp": 0.60,
            "ki": 0.50,
            "kd": 0.125
        },
        "Tyreus-Luyben": {
            "rule": "tyreus-luyben",
            "kp": 0.4545,
            "ki": 2.20,
            "kd": 0.1587
        },
        "Ciancone-Marlin": {
            "rule": "ciancone-marlin",
            "kp": 0.303,
            "ki": 0.227,
            "kd": 0.1235
        },
        "Pessen Integral": {
            "rule": "pessen-integral",
            "kp": 0.70,
            "ki": 0.40,
            "kd": 0.15
        },
        "Some Overshoot": {
            "rule": "some-overshoot",
            "kp": 0.33,
            "ki": 0.50,
            "kd": 0.33
        },
        "No Overshoot": {
            "rule": "no-overshoot",
            "kp": 0.20,
            "ki": 0.50,
            "kd": 0.33
        },
        "Brewing": {
            "rule": "brewing",
            "kp": 8.1507,
            "ki": 0.1482,
            "kd": 7.0783
        }
    }

    SAVE_DESTINATIONS = (
        "GUI",
        "STM32 Flash",
        "GUI + STM32 Flash"
    )

    LOAD_SOURCES = (
        "GUI",
        "STM32 Flash"
    )

    def __init__(self, root):
        self.root = root
        self.root.title("STM32 PID Temperature Controller")
        self.root.geometry("1220x900")
        self.root.minsize(1100, 760)
        self.root.resizable(True, True)

        self.serial_port = None
        self.serial_thread = None
        self.running = False
        self.plot_enabled = False
        self.rx_queue = queue.Queue(maxsize=self.RX_QUEUE_SIZE)
        self.rx_timer = None

        self.max_points = 300
        self.time_data = deque(maxlen=self.max_points)
        self.temperature_data = deque(maxlen=self.max_points)
        self.setpoint_data = deque(maxlen=self.max_points)
        self.pid_output_data = deque(maxlen=self.max_points)

        self.sample_index = 0
        self.sample_time_s = 1.0

        self.current_setpoint = 25.0
        self.current_temperature = None
        self.current_humidity = None
        self.current_pressure = None
        self.current_mode = "COOLING"
        self.current_autotune_mode = "NO_OVERSHOOT"
        self.current_gain_preset = None
        self.local_pid_config_path = pid_settings_directory() / "saved_pid_values.json"

        self.temperature_var = tk.StringVar(value="-- °C")
        self.humidity_var = tk.StringVar(value="-- %")
        self.pressure_var = tk.StringVar(value="-- hPa")
        self.pid_output_var = tk.StringVar(value="-- %")
        self.mode_var = tk.StringVar(value="COOLING")
        self.gain_preset_info_var = tk.StringVar(
            value="Select a preset to fill Kp, Ki and Kd manually."
        )
        self.autotune_info_var = tk.StringVar(
            value="STM32 relay autotune will calculate Kp, Ki and Kd."
        )
        self.autotune_status_var = tk.StringVar(value="IDLE")
        self.autotune_cycle_var = tk.StringVar(value="--")
        self.autotune_output_var = tk.StringVar(value="-- %")
        self.autotune_ku_var = tk.StringVar(value="--")
        self.autotune_tu_var = tk.StringVar(value="-- s")
        self.autotune_kp_var = tk.StringVar(value="--")
        self.autotune_ki_var = tk.StringVar(value="--")
        self.autotune_kd_var = tk.StringVar(value="--")
        self.autotune_rule_var = tk.StringVar(value="NO_OVERSHOOT")

        self.saved_pid_status_var = tk.StringVar(value="IDLE")
        self.saved_pid_info_var = tk.StringVar(
            value="Save or load PID values from the GUI config file or STM32 Flash."
        )

        self.rise_time_var = tk.StringVar(value="--")
        self.settling_time_var = tk.StringVar(value="--")
        self.overshoot_var = tk.StringVar(value="--")
        self.steady_state_error_var = tk.StringVar(value="--")

        self.latched_rise_time = None
        self.latched_settling_time = None
        self.latched_overshoot_percent = None
        self.latched_overshoot_value = None
        self.latest_steady_state_error = None

        self.create_widgets()
        self.refresh_ports()
        self.update_plot()

    def create_widgets(self):
        main_frame = tk.Frame(self.root, bg="#d7e8f6")
        main_frame.pack(fill=tk.BOTH, expand=True)

        left_container = tk.Frame(main_frame, bg="#d7e8f6", width=390)
        left_container.pack(side=tk.LEFT, fill=tk.Y, padx=15, pady=15)
        left_container.pack_propagate(False)

        left_canvas = tk.Canvas(
            left_container,
            bg="#d7e8f6",
            highlightthickness=0,
            width=370
        )
        left_scrollbar = ttk.Scrollbar(
            left_container,
            orient=tk.VERTICAL,
            command=left_canvas.yview
        )
        left_frame = tk.Frame(left_canvas, bg="#d7e8f6")

        left_window = left_canvas.create_window(
            (0, 0),
            window=left_frame,
            anchor="nw"
        )

        def update_left_scroll_region(_event=None):
            left_canvas.configure(scrollregion=left_canvas.bbox("all"))

        def resize_left_window(event):
            left_canvas.itemconfigure(left_window, width=event.width)

        left_frame.bind("<Configure>", update_left_scroll_region)
        left_canvas.bind("<Configure>", resize_left_window)
        left_canvas.configure(yscrollcommand=left_scrollbar.set)

        left_canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        left_scrollbar.pack(side=tk.RIGHT, fill=tk.Y)

        right_frame = tk.Frame(main_frame, bg="#d7e8f6")
        right_frame.pack(side=tk.RIGHT, fill=tk.BOTH, expand=True, padx=15, pady=15)

        connection_frame = tk.LabelFrame(
            left_frame,
            text="Connection",
            bg="#d7e8f6",
            padx=10,
            pady=10
        )
        connection_frame.pack(fill=tk.X, pady=5)

        tk.Label(connection_frame, text="COM Port:", bg="#d7e8f6").grid(
            row=0,
            column=0,
            sticky="w"
        )

        self.port_combo = ttk.Combobox(
            connection_frame,
            width=16,
            state="readonly"
        )
        self.port_combo.grid(row=0, column=1, padx=5, pady=4)

        self.refresh_button = tk.Button(
            connection_frame,
            text="⟳",
            width=3,
            command=self.refresh_ports
        )
        self.refresh_button.grid(row=0, column=2, padx=5)

        tk.Label(connection_frame, text="Baudrate:", bg="#d7e8f6").grid(
            row=1,
            column=0,
            sticky="w"
        )

        self.baud_combo = ttk.Combobox(
            connection_frame,
            values=[
                "9600",
                "19200",
                "38400",
                "57600",
                "115200",
                "230400",
                "460800",
                "921600"
            ],
            width=16,
            state="readonly"
        )
        self.baud_combo.set("115200")
        self.baud_combo.grid(row=1, column=1, padx=5, pady=4)

        tk.Label(connection_frame, text="StopBits:", bg="#d7e8f6").grid(
            row=2,
            column=0,
            sticky="w"
        )

        self.stopbits_combo = ttk.Combobox(
            connection_frame,
            values=["One", "Two"],
            width=16,
            state="readonly"
        )
        self.stopbits_combo.set("One")
        self.stopbits_combo.grid(row=2, column=1, padx=5, pady=4)

        tk.Label(connection_frame, text="Parity:", bg="#d7e8f6").grid(
            row=3,
            column=0,
            sticky="w"
        )

        self.parity_combo = ttk.Combobox(
            connection_frame,
            values=["None", "Even", "Odd"],
            width=16,
            state="readonly"
        )
        self.parity_combo.set("None")
        self.parity_combo.grid(row=3, column=1, padx=5, pady=4)

        self.connect_button = tk.Button(
            connection_frame,
            text="Connect",
            width=12,
            command=self.connect_serial
        )
        self.connect_button.grid(row=4, column=0, pady=10)

        self.disconnect_button = tk.Button(
            connection_frame,
            text="Disconnect",
            width=12,
            command=self.disconnect_serial
        )
        self.disconnect_button.grid(row=5, column=0, pady=4)

        self.status_label = tk.Label(
            connection_frame,
            text="DISCONNECTED",
            bg="#f2c6c6",
            fg="black",
            width=18
        )
        self.status_label.grid(row=4, column=1, padx=5)

        parameter_frame = tk.LabelFrame(
            left_frame,
            text="PID Parameters",
            bg="#d7e8f6",
            padx=10,
            pady=10
        )
        parameter_frame.pack(fill=tk.X, pady=8)

        self.setpoint_entry = self.create_parameter_row(
            parameter_frame,
            "Set Point (°C):",
            0,
            self.send_setpoint
        )
        self.kp_entry = self.create_parameter_row(parameter_frame, "Kp:", 1, self.send_kp)
        self.ki_entry = self.create_parameter_row(parameter_frame, "Ki:", 2, self.send_ki)
        self.kd_entry = self.create_parameter_row(parameter_frame, "Kd:", 3, self.send_kd)

        self.setpoint_entry.insert(0, "25.00")
        self.kp_entry.insert(0, "8.0")
        self.ki_entry.insert(0, "0.05")
        self.kd_entry.insert(0, "0.0")

        mode_frame = tk.LabelFrame(
            left_frame,
            text="Control Mode",
            bg="#d7e8f6",
            padx=10,
            pady=10
        )
        mode_frame.pack(fill=tk.X, pady=4)

        tk.Label(mode_frame, text="Mode:", bg="#d7e8f6").grid(
            row=0,
            column=0,
            sticky="w",
            pady=5
        )

        self.mode_combo = ttk.Combobox(
            mode_frame,
            values=["COOLING", "HEATING"],
            width=16,
            state="readonly"
        )
        self.mode_combo.set("COOLING")
        self.mode_combo.grid(row=0, column=1, padx=8, pady=5)

        self.mode_button = tk.Button(
            mode_frame,
            text="SET MODE",
            width=10,
            command=self.send_mode
        )
        self.mode_button.grid(row=0, column=2, padx=5, pady=5)

        preset_frame = tk.LabelFrame(
            left_frame,
            text="Manual PID Gain Presets",
            bg="#d7e8f6",
            padx=10,
            pady=8
        )
        preset_frame.pack(fill=tk.X, pady=5)

        tk.Label(preset_frame, text="Preset:", bg="#d7e8f6").grid(
            row=0,
            column=0,
            sticky="w",
            pady=4
        )

        self.gain_preset_combo = ttk.Combobox(
            preset_frame,
            values=list(self.PID_GAIN_PRESETS.keys()),
            width=18,
            state="readonly"
        )
        self.gain_preset_combo.set("Select preset")
        self.gain_preset_combo.grid(row=0, column=1, padx=8, pady=4, sticky="ew")
        self.gain_preset_combo.bind(
            "<<ComboboxSelected>>",
            self.on_gain_preset_selected
        )

        self.gain_preset_send_button = tk.Button(
            preset_frame,
            text="SEND PRESET",
            width=12,
            command=self.send_gain_preset
        )
        self.gain_preset_send_button.grid(row=0, column=2, padx=5, pady=4)

        tk.Label(
            preset_frame,
            textvariable=self.gain_preset_info_var,
            bg="#d7e8f6",
            anchor="w",
            justify="left",
            wraplength=330
        ).grid(row=1, column=0, columnspan=3, sticky="ew", pady=(4, 0))

        preset_frame.grid_columnconfigure(1, weight=1)

        autotune_frame = tk.LabelFrame(
            left_frame,
            text="PID Autotune",
            bg="#d7e8f6",
            padx=10,
            pady=8
        )
        autotune_frame.pack(fill=tk.X, pady=5)

        tk.Label(autotune_frame, text="ZN Mode:", bg="#d7e8f6").grid(
            row=0,
            column=0,
            sticky="w",
            pady=4
        )

        self.autotune_mode_combo = ttk.Combobox(
            autotune_frame,
            values=list(self.PID_AUTOTUNE_MODES.keys()),
            width=18,
            state="readonly"
        )
        self.autotune_mode_combo.set("No Overshoot")
        self.autotune_mode_combo.grid(row=0, column=1, padx=8, pady=4, sticky="ew")
        self.autotune_mode_combo.bind(
            "<<ComboboxSelected>>",
            self.on_autotune_mode_selected
        )

        tk.Label(autotune_frame, text="Cycles:", bg="#d7e8f6").grid(
            row=1,
            column=0,
            sticky="w",
            pady=4
        )

        self.autotune_cycles_entry = tk.Entry(autotune_frame, width=10)
        self.autotune_cycles_entry.insert(0, "6")
        self.autotune_cycles_entry.grid(row=1, column=1, padx=8, pady=4, sticky="w")

        tk.Label(autotune_frame, text="Min Output (%):", bg="#d7e8f6").grid(
            row=2,
            column=0,
            sticky="w",
            pady=4
        )

        self.autotune_min_output_entry = tk.Entry(autotune_frame, width=10)
        self.autotune_min_output_entry.insert(0, "0")
        self.autotune_min_output_entry.grid(row=2, column=1, padx=8, pady=4, sticky="w")

        tk.Label(autotune_frame, text="Max Output (%):", bg="#d7e8f6").grid(
            row=3,
            column=0,
            sticky="w",
            pady=4
        )

        self.autotune_max_output_entry = tk.Entry(autotune_frame, width=10)
        self.autotune_max_output_entry.insert(0, "100")
        self.autotune_max_output_entry.grid(row=3, column=1, padx=8, pady=4, sticky="w")

        self.autotune_start_button = tk.Button(
            autotune_frame,
            text="START AUTOTUNE",
            width=15,
            command=self.start_autotune
        )
        self.autotune_start_button.grid(row=4, column=0, padx=5, pady=8)

        self.autotune_stop_button = tk.Button(
            autotune_frame,
            text="STOP AUTOTUNE",
            width=15,
            command=self.stop_autotune
        )
        self.autotune_stop_button.grid(row=4, column=1, padx=5, pady=8, sticky="w")

        tk.Label(
            autotune_frame,
            textvariable=self.autotune_info_var,
            bg="#d7e8f6",
            anchor="w",
            justify="left",
            wraplength=330
        ).grid(row=5, column=0, columnspan=3, sticky="ew", pady=(2, 6))

        self.create_value_row(autotune_frame, "Status:", self.autotune_status_var, 6)
        self.create_value_row(autotune_frame, "Cycle:", self.autotune_cycle_var, 7)
        self.create_value_row(autotune_frame, "Relay Output:", self.autotune_output_var, 8)
        self.create_value_row(autotune_frame, "Ku:", self.autotune_ku_var, 9)
        self.create_value_row(autotune_frame, "Tu:", self.autotune_tu_var, 10)
        self.create_value_row(autotune_frame, "Result Kp:", self.autotune_kp_var, 11)
        self.create_value_row(autotune_frame, "Result Ki:", self.autotune_ki_var, 12)
        self.create_value_row(autotune_frame, "Result Kd:", self.autotune_kd_var, 13)
        self.create_value_row(autotune_frame, "Rule:", self.autotune_rule_var, 14)

        autotune_frame.grid_columnconfigure(1, weight=1)

        saved_pid_frame = tk.LabelFrame(
            left_frame,
            text="Saved PID Values",
            bg="#d7e8f6",
            padx=10,
            pady=8
        )
        saved_pid_frame.pack(fill=tk.X, pady=5)

        tk.Label(saved_pid_frame, text="Save to:", bg="#d7e8f6").grid(
            row=0,
            column=0,
            sticky="w",
            pady=4
        )

        self.saved_pid_destination_combo = ttk.Combobox(
            saved_pid_frame,
            values=self.SAVE_DESTINATIONS,
            width=18,
            state="readonly"
        )
        self.saved_pid_destination_combo.set("GUI + STM32 Flash")
        self.saved_pid_destination_combo.grid(
            row=0,
            column=1,
            padx=8,
            pady=4,
            sticky="ew"
        )

        self.saved_pid_save_button = tk.Button(
            saved_pid_frame,
            text="SAVE PID VALUES",
            width=16,
            command=self.save_pid_values
        )
        self.saved_pid_save_button.grid(row=0, column=2, padx=5, pady=4)

        tk.Label(saved_pid_frame, text="Load from:", bg="#d7e8f6").grid(
            row=1,
            column=0,
            sticky="w",
            pady=4
        )

        self.saved_pid_load_source_combo = ttk.Combobox(
            saved_pid_frame,
            values=self.LOAD_SOURCES,
            width=18,
            state="readonly"
        )
        self.saved_pid_load_source_combo.set("GUI")
        self.saved_pid_load_source_combo.grid(
            row=1,
            column=1,
            padx=8,
            pady=4,
            sticky="ew"
        )

        self.saved_pid_load_button = tk.Button(
            saved_pid_frame,
            text="LOAD PID VALUES",
            width=16,
            command=self.load_pid_values
        )
        self.saved_pid_load_button.grid(row=1, column=2, padx=5, pady=4)

        tk.Label(
            saved_pid_frame,
            textvariable=self.saved_pid_info_var,
            bg="#d7e8f6",
            anchor="w",
            justify="left",
            wraplength=330
        ).grid(row=2, column=0, columnspan=3, sticky="ew", pady=(4, 4))

        self.create_value_row(
            saved_pid_frame,
            "Saved PID Status:",
            self.saved_pid_status_var,
            3
        )

        saved_pid_frame.grid_columnconfigure(1, weight=1)

        control_frame = tk.Frame(left_frame, bg="#d7e8f6")
        control_frame.pack(fill=tk.X, pady=8)

        self.start_button = tk.Button(
            control_frame,
            text="START",
            width=12,
            command=self.start_pid
        )
        self.start_button.grid(row=0, column=0, padx=8)

        self.stop_button = tk.Button(
            control_frame,
            text="STOP",
            width=12,
            command=self.stop_pid
        )
        self.stop_button.grid(row=0, column=1, padx=8)

        self.clear_button = tk.Button(
            control_frame,
            text="CLEAR GRAPH",
            width=26,
            command=self.clear_graph
        )
        self.clear_button.grid(row=1, column=0, columnspan=2, pady=8)

        live_frame = tk.LabelFrame(
            left_frame,
            text="Live Sensor Data",
            bg="#d7e8f6",
            padx=10,
            pady=10
        )
        live_frame.pack(fill=tk.X, pady=6)

        self.create_value_row(live_frame, "Temperature:", self.temperature_var, 0)
        self.create_value_row(live_frame, "Humidity:", self.humidity_var, 1)
        self.create_value_row(live_frame, "Pressure:", self.pressure_var, 2)
        self.create_value_row(live_frame, "PID Output:", self.pid_output_var, 3)
        self.create_value_row(live_frame, "Mode:", self.mode_var, 4)

        metrics_frame = tk.LabelFrame(
            left_frame,
            text="Temperature Response Metrics",
            bg="#d7e8f6",
            padx=10,
            pady=10
        )
        metrics_frame.pack(fill=tk.X, pady=6)

        self.create_value_row(metrics_frame, "Rise Time:", self.rise_time_var, 0)
        self.create_value_row(metrics_frame, "Settling Time:", self.settling_time_var, 1)
        self.create_value_row(metrics_frame, "Overshoot:", self.overshoot_var, 2)
        self.create_value_row(metrics_frame, "Steady State Error:", self.steady_state_error_var, 3)

        graph_frame = tk.LabelFrame(
            right_frame,
            text="Graph",
            bg="#d7e8f6",
            padx=10,
            pady=10
        )
        graph_frame.pack(fill=tk.BOTH, expand=True)

        ticks = range(self.TEMPERATURE_MIN_C, self.TEMPERATURE_MAX_C + 1, self.TEMPERATURE_TICK_C)
        self.plot = TemperaturePlot(graph_frame, ticks)

    def create_value_row(self, parent, label_text, text_variable, row):
        parent.grid_columnconfigure(1, weight=1)

        tk.Label(
            parent,
            text=label_text,
            bg="#d7e8f6",
            anchor="w"
        ).grid(
            row=row,
            column=0,
            sticky="w",
            pady=4
        )

        tk.Label(
            parent,
            textvariable=text_variable,
            bg="#d7e8f6",
            anchor="w",
            justify="left",
            width=24
        ).grid(
            row=row,
            column=1,
            sticky="ew",
            padx=8
        )

    def create_parameter_row(self, parent, label_text, row, command):
        tk.Label(parent, text=label_text, bg="#d7e8f6").grid(
            row=row,
            column=0,
            sticky="w",
            pady=7
        )

        entry = tk.Entry(parent, width=12)
        entry.grid(row=row, column=1, padx=8, pady=7)

        button = tk.Button(parent, text="SET", width=8, command=command)
        button.grid(row=row, column=2, padx=5, pady=7)

        return entry

    def refresh_ports(self):
        previous_selection = self.port_combo.get()

        ports = serial.tools.list_ports.comports()
        port_names = [port.device for port in ports]

        self.port_combo["values"] = port_names

        if previous_selection in port_names:
            self.port_combo.set(previous_selection)
        elif port_names:
            self.port_combo.set(port_names[0])
        else:
            self.port_combo.set("")

    def connect_serial(self):
        if self.serial_port and self.serial_port.is_open:
            return

        port = self.port_combo.get()

        if not port:
            messagebox.showerror("Error", "No COM port selected.")
            return

        try:
            baudrate = int(self.baud_combo.get())

            stopbits = serial.STOPBITS_ONE
            if self.stopbits_combo.get() == "Two":
                stopbits = serial.STOPBITS_TWO

            parity = serial.PARITY_NONE
            if self.parity_combo.get() == "Even":
                parity = serial.PARITY_EVEN
            elif self.parity_combo.get() == "Odd":
                parity = serial.PARITY_ODD

            self.serial_port = serial.Serial(
                port=port,
                baudrate=baudrate,
                bytesize=serial.EIGHTBITS,
                parity=parity,
                stopbits=stopbits,
                timeout=0.1
            )

            self.running = True
            self.serial_thread = threading.Thread(target=self.read_serial, args=(self.serial_port,), daemon=True)
            self.serial_thread.start()
            self.rx_timer = self.root.after(20, self.process_serial_queue)

            self.status_label.config(text="CONNECTED", bg="#bfe6bf")

        except (serial.SerialException, ValueError) as e:
            self.serial_port = None
            self.status_label.config(text="FAILED", bg="#f2c6c6")
            messagebox.showerror("Serial Error", str(e))

    def disconnect_serial(self):
        self.running = False
        self.plot_enabled = False
        if self.rx_timer is not None:
            self.root.after_cancel(self.rx_timer)
            self.rx_timer = None

        if self.serial_port:
            try:
                if self.serial_port.is_open:
                    self.serial_port.close()
            except serial.SerialException:
                pass

        if self.serial_thread and self.serial_thread.is_alive():
            self.serial_thread.join(timeout=0.3)

        self.serial_thread = None
        self.serial_port = None
        self.rx_queue = queue.Queue(maxsize=self.RX_QUEUE_SIZE)

        self.status_label.config(text="DISCONNECTED", bg="#f2c6c6")

    def read_serial(self, port):
        inbox = self.rx_queue

        def enqueue(line):
            # Apply backpressure without blocking disconnect on a full queue.
            while self.running and self.serial_port is port:
                try:
                    inbox.put(line, timeout=0.05)
                    return True
                except queue.Full:
                    continue
            return False

        pending = bytearray()
        discarding = False
        while self.running and self.serial_port is port:
            try:
                chunk = port.read(max(1, min(port.in_waiting, 4096)))
            except (OSError, serial.SerialException, TypeError):
                enqueue("SERIAL_ERROR")
                return

            if not chunk:
                continue
            pending.extend(chunk)
            while True:
                end = pending.find(b"\n")
                if end < 0:
                    # Bound memory even if a device stops sending line endings.
                    if len(pending) > 4096:
                        pending.clear()
                        discarding = True
                    break
                if not discarding and end <= 4096:
                    line = pending[:end].decode("utf-8", errors="ignore").strip()
                    if line and not enqueue(line):
                        return
                del pending[:end + 1]
                discarding = False

    def process_serial_queue(self):
        self.rx_timer = None
        changed = False
        for _ in range(self.RX_BATCH_SIZE):
            try:
                line = self.rx_queue.get_nowait()
            except queue.Empty:
                break
            self.rx_queue.task_done()

            if line == "SERIAL_ERROR":
                self.disconnect_serial()
                messagebox.showerror("Serial Error", "Serial connection lost.")
                break

            if self.handle_saved_pid_line(line) or self.handle_autotune_line(line):
                continue

            parsed = self.parse_uart_data(line)
            if parsed is None:
                continue

            temperature, setpoint, pid_output, humidity, pressure, mode = parsed
            self.update_live_values(temperature, humidity, pressure, pid_output, mode)
            if self.plot_enabled:
                self.sample_index += 1
                self.time_data.append(self.sample_index)
                self.temperature_data.append(temperature)
                self.setpoint_data.append(setpoint)
                self.pid_output_data.append(math.nan if pid_output is None else pid_output)
                # Keep per-sample latching, but refresh the display once per batch.
                self.update_response_metrics()
                changed = True

        if changed:
            self.refresh_metric_labels()
            self.update_plot()
        if self.running:
            delay = 20 if self.rx_queue.empty() else 1
            self.rx_timer = self.root.after(delay, self.process_serial_queue)

    def parse_uart_data(self, line):
        matches = self.UART_VALUE_PATTERN.findall(line)

        if not matches:
            print("Invalid UART data:", line)
            return None

        data = {}

        for key, value in matches:
            normalized_key = self.normalize_key(key)

            try:
                data[normalized_key] = float(value)
            except ValueError:
                print("Invalid numeric value:", line)
                return None

        setpoint = self.first_not_none(
            data.get("setpoint"),
            data.get("targettemperature"),
            data.get("target")
        )

        temperature = self.first_not_none(
            data.get("temperature"),
            data.get("temp"),
            data.get("measuredtemperature")
        )

        pid_output = self.first_not_none(
            data.get("pidoutput"),
            data.get("pwm"),
            data.get("fanpwm")
        )

        humidity = data.get("humidity")
        pressure = data.get("pressure")

        mode = self.current_mode
        mode_match = self.UART_MODE_PATTERN.search(line)
        if mode_match:
            mode = self.normalize_mode(mode_match.group(1))

        if setpoint is None or temperature is None:
            print("Missing SetPoint or Temperature:", line)
            return None

        self.current_setpoint = setpoint
        self.current_temperature = temperature
        self.current_humidity = humidity
        self.current_pressure = pressure
        self.current_mode = mode

        return temperature, setpoint, pid_output, humidity, pressure, mode

    def update_live_values(self, temperature, humidity, pressure, pid_output, mode):
        self.temperature_var.set(f"{temperature:.2f} °C")

        if humidity is None:
            self.humidity_var.set("-- %")
        else:
            self.humidity_var.set(f"{humidity:.2f} %")

        if pressure is None:
            self.pressure_var.set("-- hPa")
        else:
            self.pressure_var.set(f"{pressure:.2f} hPa")

        if pid_output is None:
            self.pid_output_var.set("-- %")
        else:
            self.pid_output_var.set(f"{pid_output:.2f} %")

        self.mode_var.set(mode)

    @staticmethod
    def first_not_none(*values):
        for value in values:
            if value is not None:
                return value

        return None

    @staticmethod
    def normalize_key(key):
        return (
            key.strip()
            .lower()
            .replace(" ", "")
            .replace("_", "")
            .replace("-", "")
            .replace("/", "")
            .replace("(", "")
            .replace(")", "")
            .replace("°", "")
            .replace("%", "")
        )

    @staticmethod
    def normalize_mode(mode):
        normalized = mode.strip().upper().replace(" ", "").replace("_", "")

        if "HEAT" in normalized:
            return "HEATING"

        if "COOL" in normalized:
            return "COOLING"

        return normalized

    def reset_metrics(self):
        self.latched_rise_time = None
        self.latched_settling_time = None
        self.latched_overshoot_percent = None
        self.latched_overshoot_value = None
        self.latest_steady_state_error = None

        self.rise_time_var.set("--")
        self.settling_time_var.set("--")
        self.overshoot_var.set("--")
        self.steady_state_error_var.set("--")

    def refresh_metric_labels(self):
        if self.latched_rise_time is None:
            self.rise_time_var.set("--")
        else:
            self.rise_time_var.set(f"{self.latched_rise_time:.2f} s")

        if self.latched_settling_time is None:
            self.settling_time_var.set("--")
        else:
            self.settling_time_var.set(f"{self.latched_settling_time:.2f} s")

        if self.latched_overshoot_percent is None:
            self.overshoot_var.set("--")
        else:
            self.overshoot_var.set(
                f"{self.latched_overshoot_percent:.2f}% / "
                f"{self.latched_overshoot_value:.3f} °C"
            )

        if self.latest_steady_state_error is None:
            self.steady_state_error_var.set("--")
        else:
            self.steady_state_error_var.set(
                f"{self.latest_steady_state_error:.3f} °C"
            )

    def update_response_metrics(self):
        metrics = self.calculate_response_metrics()

        if metrics is None:
            return

        rise_time = metrics["rise_time"]
        settling_time = metrics["settling_time"]
        overshoot_percent = metrics["overshoot_percent"]
        overshoot_value = metrics["overshoot_value"]
        steady_state_error = metrics["steady_state_error"]
        has_overshoot = metrics["has_overshoot"]

        if self.latched_rise_time is None and rise_time is not None:
            self.latched_rise_time = rise_time

        if self.latched_settling_time is None and settling_time is not None:
            self.latched_settling_time = settling_time
            self.latched_overshoot_percent = overshoot_percent
            self.latched_overshoot_value = overshoot_value

        if self.latched_settling_time is None and has_overshoot:
            self.latched_overshoot_percent = overshoot_percent
            self.latched_overshoot_value = overshoot_value

        self.latest_steady_state_error = steady_state_error

    def calculate_response_metrics(self):
        temperature_values = list(self.temperature_data)
        if len(temperature_values) < 5 or len(self.setpoint_data) < 5:
            return None

        initial_value = temperature_values[0]
        final_setpoint = self.setpoint_data[-1]

        step_amplitude = final_setpoint - initial_value
        abs_step = abs(step_amplitude)

        min_valid_step = max(0.02 * abs(final_setpoint), 0.10)

        rise_time = None
        overshoot_percent = None
        overshoot_value = 0.0
        has_overshoot = False

        if abs_step >= min_valid_step:
            direction = 1.0 if step_amplitude > 0.0 else -1.0

            y_10 = initial_value + 0.10 * step_amplitude
            y_90 = initial_value + 0.90 * step_amplitude

            index_10 = None
            index_90 = None

            for i, value in enumerate(temperature_values):
                if index_10 is None:
                    if direction * (value - y_10) >= 0.0:
                        index_10 = i

                if index_10 is not None:
                    if direction * (value - y_90) >= 0.0:
                        index_90 = i
                        break

            if index_10 is not None and index_90 is not None:
                rise_time = (index_90 - index_10) * self.sample_time_s

            if direction > 0.0:
                peak_value = max(temperature_values)
                overshoot_value = max(0.0, peak_value - final_setpoint)
            else:
                peak_value = min(temperature_values)
                overshoot_value = max(0.0, final_setpoint - peak_value)

            overshoot_percent = (overshoot_value / abs_step) * 100.0

            overshoot_threshold = max(0.05, 0.002 * abs(final_setpoint))
            has_overshoot = overshoot_value > overshoot_threshold

        settling_tolerance = max(0.02 * abs(final_setpoint), 0.20)

        # Only the trailing uninterrupted run inside the tolerance band counts.
        settled_samples = 0
        for value in reversed(temperature_values):
            if not abs(value - final_setpoint) <= settling_tolerance:
                break
            settled_samples += 1

        settling_time = None
        if settled_samples >= 10:
            settling_time = (len(temperature_values) - settled_samples) * self.sample_time_s

        steady_state_window = min(20, len(temperature_values))
        steady_state_average = (
            sum(temperature_values[-steady_state_window:]) / steady_state_window
        )

        steady_state_error = abs(final_setpoint - steady_state_average)

        return {
            "rise_time": rise_time,
            "settling_time": settling_time,
            "overshoot_percent": overshoot_percent,
            "overshoot_value": overshoot_value,
            "has_overshoot": has_overshoot,
            "steady_state_error": steady_state_error
        }

    def update_plot(self):
        self.plot.set_data(self.time_data, self.temperature_data, self.setpoint_data, self.pid_output_data)

    def send_uart_command(self, command):
        if not self.serial_port or not self.serial_port.is_open:
            messagebox.showwarning("Warning", "Serial port is not connected.")
            return False

        try:
            self.serial_port.write(command.encode("utf-8"))
            self.serial_port.flush()
            return True

        except serial.SerialException as e:
            messagebox.showerror("Serial Error", str(e))
            return False

    def send_setpoint(self):
        value = self.get_float_from_entry(self.setpoint_entry, "Set Point")

        if value is None:
            return

        if self.send_uart_command(f"SETPOINT:{value:.2f}\r\n"):
            self.current_setpoint = value
            self.clear_graph()

    def send_kp(self):
        value = self.get_float_from_entry(self.kp_entry, "Kp")

        if value is None:
            return

        if self.send_uart_command(f"KP:{value}\r\n"):
            self.clear_graph()

    def send_ki(self):
        value = self.get_float_from_entry(self.ki_entry, "Ki")

        if value is None:
            return

        if self.send_uart_command(f"KI:{value}\r\n"):
            self.clear_graph()

    def send_kd(self):
        value = self.get_float_from_entry(self.kd_entry, "Kd")

        if value is None:
            return

        if self.send_uart_command(f"KD:{value}\r\n"):
            self.clear_graph()

    def send_mode(self):
        mode = self.mode_combo.get().strip().upper()

        if mode not in ("COOLING", "HEATING"):
            messagebox.showerror("Invalid Mode", "Mode must be COOLING or HEATING.")
            return

        if self.send_uart_command(f"MODE:{mode}\r\n"):
            self.current_mode = mode
            self.mode_var.set(mode)
            self.clear_graph()

    def on_gain_preset_selected(self, _event=None):
        self.apply_gain_preset()

    def get_selected_gain_preset(self):
        preset_name = self.gain_preset_combo.get().strip()

        if preset_name not in self.PID_GAIN_PRESETS:
            messagebox.showerror(
                "Invalid Gain Preset",
                "Please select a valid manual PID gain preset."
            )
            return None

        return preset_name, self.PID_GAIN_PRESETS[preset_name]

    def apply_gain_preset(self, send_to_stm=False):
        selected = self.get_selected_gain_preset()

        if selected is None:
            return False

        preset_name, gains = selected

        self.set_entry_value(self.kp_entry, gains["kp"])
        self.set_entry_value(self.ki_entry, gains["ki"])
        self.set_entry_value(self.kd_entry, gains["kd"])

        self.current_gain_preset = gains["rule"]
        summary = (
            f"{preset_name}: Kp={self.format_gain(gains['kp'])}, "
            f"Ki={self.format_gain(gains['ki'])}, "
            f"Kd={self.format_gain(gains['kd'])}"
        )

        self.gain_preset_info_var.set(summary)
        if send_to_stm:
            if not self.serial_port or not self.serial_port.is_open:
                messagebox.showwarning(
                    "Serial Port Not Connected",
                    "Preset gains were applied to the GUI fields, but they "
                    "were not sent to STM32 because the serial port is not connected."
                )
                return False

            commands = [
                f"KP:{self.format_gain(gains['kp'])}\r\n",
                f"KI:{self.format_gain(gains['ki'])}\r\n",
                f"KD:{self.format_gain(gains['kd'])}\r\n"
            ]

            for command in commands:
                if not self.send_uart_command(command):
                    return False

            self.clear_graph()
            self.gain_preset_info_var.set(f"Sent via UART · {summary}")

        return True

    def send_gain_preset(self):
        self.apply_gain_preset(send_to_stm=True)

    def get_current_pid_config(self):
        setpoint = self.get_float_from_entry(self.setpoint_entry, "Set Point")
        kp = self.get_float_from_entry(self.kp_entry, "Kp")
        ki = self.get_float_from_entry(self.ki_entry, "Ki")
        kd = self.get_float_from_entry(self.kd_entry, "Kd")
        mode = self.mode_combo.get().strip().upper()

        if setpoint is None or kp is None or ki is None or kd is None:
            return None

        if mode not in ("COOLING", "HEATING"):
            messagebox.showerror("Invalid Mode", "Mode must be COOLING or HEATING.")
            return None

        return {
            "version": 1,
            "kp": kp,
            "ki": ki,
            "kd": kd,
            "setpoint": setpoint,
            "mode": mode
        }

    def apply_pid_config_to_gui(self, config):
        required_keys = ("kp", "ki", "kd", "setpoint", "mode")

        for key in required_keys:
            if key not in config:
                raise ValueError(f"Missing '{key}' in saved PID config.")

        kp = float(config["kp"])
        ki = float(config["ki"])
        kd = float(config["kd"])
        setpoint = float(config["setpoint"])
        mode = str(config["mode"]).strip().upper()

        if mode not in ("COOLING", "HEATING"):
            raise ValueError("Saved mode must be COOLING or HEATING.")

        self.set_entry_value(self.kp_entry, kp)
        self.set_entry_value(self.ki_entry, ki)
        self.set_entry_value(self.kd_entry, kd)
        self.set_entry_value(self.setpoint_entry, setpoint)
        self.mode_combo.set(mode)

        self.current_setpoint = setpoint
        self.current_mode = mode
        self.mode_var.set(mode)

    def save_pid_values(self):
        destination = self.saved_pid_destination_combo.get().strip()
        config = self.get_current_pid_config()

        if config is None:
            return

        saved_to_gui = False
        requested_stm32_save = False

        if destination in ("GUI", "GUI + STM32 Flash"):
            saved_to_gui = self.save_pid_values_to_gui(config)

        if destination in ("STM32 Flash", "GUI + STM32 Flash"):
            requested_stm32_save = self.save_pid_values_to_stm32_flash(config)

        if saved_to_gui and requested_stm32_save:
            self.saved_pid_info_var.set(
                "PID values were saved to the GUI file and the STM32 Flash "
                "save request was sent."
            )
        elif saved_to_gui:
            self.saved_pid_info_var.set(
                f"PID values were saved to {self.local_pid_config_path.name}."
            )

    def save_pid_values_to_gui(self, config):
        config_to_save = dict(config)
        config_to_save["saved_at"] = datetime.now().isoformat(timespec="seconds")

        try:
            self.local_pid_config_path.parent.mkdir(parents=True, exist_ok=True)
            self.local_pid_config_path.write_text(
                json.dumps(config_to_save, indent=4),
                encoding="utf-8"
            )
        except OSError as exc:
            messagebox.showerror("Save Error", str(exc))
            self.saved_pid_status_var.set("GUI SAVE FAILED")
            return False

        self.saved_pid_status_var.set("SAVED TO GUI")
        return True

    def save_pid_values_to_stm32_flash(self, config):
        if not self.serial_port or not self.serial_port.is_open:
            messagebox.showwarning(
                "Serial Port Not Connected",
                "PID values were not saved to STM32 Flash because the serial "
                "port is not connected."
            )
            self.saved_pid_status_var.set("STM32 SAVE NOT SENT")
            return False

        commands = [
            f"MODE:{config['mode']}\r\n",
            f"SETPOINT:{config['setpoint']:.2f}\r\n",
            f"KP:{self.format_gain(config['kp'])}\r\n",
            f"KI:{self.format_gain(config['ki'])}\r\n",
            f"KD:{self.format_gain(config['kd'])}\r\n",
            "SAVE_PID_FLASH\r\n"
        ]

        for command in commands:
            if not self.send_uart_command(command):
                self.saved_pid_status_var.set("STM32 SAVE FAILED")
                return False

        self.saved_pid_status_var.set("STM32 SAVE REQUESTED")
        self.saved_pid_info_var.set("STM32 Flash save command was sent.")
        return True

    def load_pid_values(self):
        source = self.saved_pid_load_source_combo.get().strip()

        if source == "GUI":
            self.load_pid_values_from_gui()
        elif source == "STM32 Flash":
            self.load_pid_values_from_stm32_flash()
        else:
            messagebox.showerror("Invalid Source", "Please select a valid load source.")

    def load_pid_values_from_gui(self):
        if not self.local_pid_config_path.exists():
            messagebox.showinfo(
                "No GUI Config",
                f"No saved PID file was found: {self.local_pid_config_path.name}"
            )
            self.saved_pid_status_var.set("GUI CONFIG EMPTY")
            return False

        try:
            config = json.loads(self.local_pid_config_path.read_text(encoding="utf-8"))
            self.apply_pid_config_to_gui(config)
        except (OSError, json.JSONDecodeError, ValueError) as exc:
            messagebox.showerror("Load Error", str(exc))
            self.saved_pid_status_var.set("GUI LOAD FAILED")
            return False

        self.saved_pid_status_var.set("LOADED FROM GUI")
        self.saved_pid_info_var.set(
            f"PID values were loaded from {self.local_pid_config_path.name}."
        )
        return True

    def load_pid_values_from_stm32_flash(self):
        if self.send_uart_command("LOAD_PID_FLASH\r\n"):
            self.saved_pid_status_var.set("STM32 LOAD REQUESTED")
            self.saved_pid_info_var.set("STM32 Flash load command was sent.")
            return True

        return False

    def handle_saved_pid_line(self, line):
        state_match = self.SAVED_PID_STATE_PATTERN.search(line)

        if not state_match:
            return False

        state = state_match.group(1).strip().upper().replace(" ", "_")
        values = self.parse_numeric_fields(line)

        mode = self.current_mode
        mode_match = self.UART_MODE_PATTERN.search(line)
        if mode_match:
            mode = self.normalize_mode(mode_match.group(1))

        if state in ("SAVE_OK", "LOAD_OK", "VALID"):
            try:
                config = {
                    "kp": values["kp"],
                    "ki": values["ki"],
                    "kd": values["kd"],
                    "setpoint": values["setpoint"],
                    "mode": mode
                }
                self.apply_pid_config_to_gui(config)
            except (KeyError, ValueError) as exc:
                self.saved_pid_status_var.set(f"{state}: PARSE FAILED")
                self.saved_pid_info_var.set(str(exc))
                return True

            if state == "SAVE_OK":
                self.saved_pid_status_var.set("SAVED TO STM32 FLASH")
                self.saved_pid_info_var.set(
                    "STM32 confirmed that the PID values were saved to Flash."
                )
            elif state == "LOAD_OK":
                self.saved_pid_status_var.set("LOADED FROM STM32 FLASH")
                self.saved_pid_info_var.set(
                    "STM32 loaded the saved PID values and the GUI fields were updated."
                )
            else:
                self.saved_pid_status_var.set("READ FROM STM32 FLASH")
                self.saved_pid_info_var.set(
                    "Saved PID values were read from STM32 Flash and copied to the GUI fields."
                )

        elif state == "EMPTY":
            self.saved_pid_status_var.set("STM32 FLASH EMPTY")
            self.saved_pid_info_var.set(
                "STM32 reported that there is no valid saved PID configuration."
            )

        elif state == "CLEAR_OK":
            self.saved_pid_status_var.set("STM32 FLASH CLEARED")
            self.saved_pid_info_var.set("STM32 Flash PID configuration was cleared.")

        elif state == "BUSY":
            self.saved_pid_status_var.set("STM32 FLASH BUSY")
            self.saved_pid_info_var.set(
                "STM32 rejected the request because another operation is active."
            )

        else:
            self.saved_pid_status_var.set(state)
            self.saved_pid_info_var.set(f"STM32 SavedPID response: {line}")

        return True

    def on_autotune_mode_selected(self, _event=None):
        selected_label = self.autotune_mode_combo.get().strip()
        selected_mode = self.PID_AUTOTUNE_MODES.get(selected_label)

        if selected_mode is None:
            return

        self.current_autotune_mode = selected_mode
        self.autotune_rule_var.set(selected_mode)
        self.autotune_info_var.set(
            f"Selected STM32 autotune mode: {selected_mode}. "
            "Press START AUTOTUNE to run relay tuning on the board."
        )

    def get_selected_autotune_mode(self):
        selected_label = self.autotune_mode_combo.get().strip()
        selected_mode = self.PID_AUTOTUNE_MODES.get(selected_label)

        if selected_mode is None:
            messagebox.showerror(
                "Invalid Autotune Mode",
                "Please select a valid Ziegler-Nichols autotune mode."
            )
            return None

        return selected_mode

    @staticmethod
    def format_gain(value):
        return f"{value:.12g}"

    @staticmethod
    def set_entry_value(entry, value):
        entry.delete(0, tk.END)
        entry.insert(0, PIDTemperatureControllerGUI.format_gain(value))

    def get_int_from_entry(self, entry, name, minimum=None, maximum=None):
        try:
            value = int(entry.get())
        except ValueError:
            messagebox.showerror("Invalid Value", f"{name} must be an integer.")
            return None

        if minimum is not None and value < minimum:
            messagebox.showerror(
                "Invalid Value",
                f"{name} must be greater than or equal to {minimum}."
            )
            return None

        if maximum is not None and value > maximum:
            messagebox.showerror(
                "Invalid Value",
                f"{name} must be less than or equal to {maximum}."
            )
            return None

        return value

    def reset_autotune_display(self):
        self.autotune_status_var.set("STARTING")
        self.autotune_cycle_var.set("--")
        self.autotune_output_var.set("-- %")
        self.autotune_ku_var.set("--")
        self.autotune_tu_var.set("-- s")
        self.autotune_kp_var.set("--")
        self.autotune_ki_var.set("--")
        self.autotune_kd_var.set("--")

    def start_autotune(self):
        if not self.serial_port or not self.serial_port.is_open:
            messagebox.showwarning("Warning", "Serial port is not connected.")
            return

        setpoint = self.get_float_from_entry(self.setpoint_entry, "Set Point")
        cycles = self.get_int_from_entry(
            self.autotune_cycles_entry,
            "Autotune cycles",
            minimum=3,
            maximum=30
        )
        min_output = self.get_float_from_entry(
            self.autotune_min_output_entry,
            "Autotune min output"
        )
        max_output = self.get_float_from_entry(
            self.autotune_max_output_entry,
            "Autotune max output"
        )
        control_mode = self.mode_combo.get().strip().upper()
        autotune_mode = self.get_selected_autotune_mode()

        if (
            setpoint is None or cycles is None or min_output is None
            or max_output is None or autotune_mode is None
        ):
            return

        if control_mode not in ("COOLING", "HEATING"):
            messagebox.showerror("Invalid Mode", "Mode must be COOLING or HEATING.")
            return

        if min_output < 0.0 or max_output > 100.0 or min_output >= max_output:
            messagebox.showerror(
                "Invalid Output Range",
                "Autotune min/max output must satisfy 0 <= min < max <= 100."
            )
            return

        commands = [
            f"MODE:{control_mode}\r\n",
            f"SETPOINT:{setpoint:.2f}\r\n",
            f"AUTOTUNE_MODE:{autotune_mode}\r\n",
            f"AUTOTUNE_CYCLES:{cycles}\r\n",
            f"AUTOTUNE_MIN_OUTPUT:{min_output:.2f}\r\n",
            f"AUTOTUNE_MAX_OUTPUT:{max_output:.2f}\r\n",
            "AUTOTUNE_START\r\n"
        ]

        for command in commands:
            if not self.send_uart_command(command):
                return

        self.current_setpoint = setpoint
        self.current_mode = control_mode
        self.current_autotune_mode = autotune_mode
        self.mode_var.set(control_mode)
        self.autotune_rule_var.set(autotune_mode)
        self.autotune_info_var.set(
            "STM32 relay autotune is running. "
            "The board will calculate Kp, Ki and Kd from Ku and Tu."
        )
        self.reset_autotune_display()
        self.clear_graph()
        self.plot_enabled = True

    def stop_autotune(self):
        if self.send_uart_command("AUTOTUNE_STOP\r\n"):
            self.plot_enabled = False
            self.autotune_status_var.set("STOP REQUESTED")
            self.autotune_info_var.set("Autotune stop command was sent to STM32.")

    def handle_autotune_line(self, line):
        state_match = self.AUTOTUNE_STATE_PATTERN.search(line)

        if not state_match:
            return False

        state = state_match.group(1).strip().upper().replace(" ", "_")
        values = self.parse_numeric_fields(line)

        rule_match = self.AUTOTUNE_RULE_PATTERN.search(line)
        if rule_match:
            rule = self.normalize_autotune_rule(rule_match.group(1))
            self.current_autotune_mode = rule
            self.autotune_rule_var.set(rule)

        if state == "RUNNING":
            self.update_autotune_running_values(values)
        elif state == "DONE":
            self.update_autotune_done_values(values)
        elif state == "STOPPED":
            self.update_autotune_stopped_values(line)
        else:
            self.autotune_status_var.set(state)

        return True

    def parse_numeric_fields(self, line):
        matches = self.KEYED_NUMERIC_PATTERN.findall(line)
        data = {}

        for key, value in matches:
            normalized_key = self.normalize_key(key)

            try:
                data[normalized_key] = float(value)
            except ValueError:
                continue

        return data

    def update_autotune_running_values(self, values):
        cycle = values.get("cycle")
        target_cycles = values.get("targetcycles")
        output = values.get("output")
        temperature = values.get("temperature")
        ku = values.get("ku")
        tu = values.get("tu")

        self.autotune_status_var.set("RUNNING")

        if cycle is not None and target_cycles is not None:
            self.autotune_cycle_var.set(f"{int(cycle)} / {int(target_cycles)}")
        elif cycle is not None:
            self.autotune_cycle_var.set(f"{int(cycle)}")

        if output is not None:
            self.autotune_output_var.set(f"{output:.2f} %")
            self.pid_output_var.set(f"{output:.2f} %")

        if temperature is not None:
            self.temperature_var.set(f"{temperature:.2f} °C")

        if ku is not None:
            self.autotune_ku_var.set(f"{ku:.6f}")

        if tu is not None:
            self.autotune_tu_var.set(f"{tu:.3f} s")

    def update_autotune_done_values(self, values):
        kp = values.get("kp")
        ki = values.get("ki")
        kd = values.get("kd")
        ku = values.get("ku")
        tu = values.get("tu")

        self.autotune_status_var.set("DONE")
        self.autotune_info_var.set(
            "Autotune completed. Calculated Kp, Ki and Kd were applied "
            "to the GUI fields."
        )

        if kp is not None:
            self.autotune_kp_var.set(f"{kp:.6f}")
            self.set_entry_value(self.kp_entry, kp)

        if ki is not None:
            self.autotune_ki_var.set(f"{ki:.6f}")
            self.set_entry_value(self.ki_entry, ki)

        if kd is not None:
            self.autotune_kd_var.set(f"{kd:.6f}")
            self.set_entry_value(self.kd_entry, kd)

        if ku is not None:
            self.autotune_ku_var.set(f"{ku:.6f}")

        if tu is not None:
            self.autotune_tu_var.set(f"{tu:.3f} s")

    def update_autotune_stopped_values(self, line):
        reason = "UNKNOWN"
        reason_match = self.AUTOTUNE_REASON_PATTERN.search(line)

        if reason_match:
            reason = reason_match.group(1).strip().upper().replace(" ", "_")

        self.plot_enabled = False
        self.autotune_status_var.set(f"STOPPED: {reason}")
        self.autotune_info_var.set(f"Autotune stopped by STM32. Reason: {reason}.")

    @staticmethod
    def normalize_autotune_rule(rule):
        normalized = rule.strip().upper().replace(" ", "_").replace("-", "_")

        if normalized in ("BASIC", "BASIC_PID", "ZN_BASIC_PID"):
            return "BASIC"

        if normalized in ("LESS", "LESS_OVERSHOOT", "ZN_LESS_OVERSHOOT"):
            return "LESS_OVERSHOOT"

        if normalized in ("NO", "NO_OVERSHOOT", "ZN_NO_OVERSHOOT"):
            return "NO_OVERSHOOT"

        return normalized

    def get_float_from_entry(self, entry, name):
        try:
            return float(entry.get())

        except ValueError:
            messagebox.showerror("Invalid Value", f"{name} must be a number.")
            return None

    def start_pid(self):
        if not self.send_all_parameters():
            return

        if self.send_uart_command("START\r\n"):
            self.clear_graph()
            self.plot_enabled = True

    def stop_pid(self):
        self.plot_enabled = False
        self.send_uart_command("STOP\r\n")

    def clear_graph(self):
        self.time_data.clear()
        self.temperature_data.clear()
        self.setpoint_data.clear()
        self.pid_output_data.clear()

        self.sample_index = 0

        self.reset_metrics()
        self.update_plot()

    def send_all_parameters(self):
        setpoint = self.get_float_from_entry(self.setpoint_entry, "Set Point")
        kp = self.get_float_from_entry(self.kp_entry, "Kp")
        ki = self.get_float_from_entry(self.ki_entry, "Ki")
        kd = self.get_float_from_entry(self.kd_entry, "Kd")
        mode = self.mode_combo.get().strip().upper()

        if setpoint is None or kp is None or ki is None or kd is None:
            return False

        if mode not in ("COOLING", "HEATING"):
            messagebox.showerror("Invalid Mode", "Mode must be COOLING or HEATING.")
            return False

        commands = [
            f"MODE:{mode}\r\n",
            f"SETPOINT:{setpoint:.2f}\r\n",
            f"KP:{kp}\r\n",
            f"KI:{ki}\r\n",
            f"KD:{kd}\r\n"
        ]

        for command in commands:
            if not self.send_uart_command(command):
                return False

        self.current_setpoint = setpoint
        self.current_mode = mode
        self.mode_var.set(mode)

        return True

    def on_close(self):
        self.disconnect_serial()
        self.root.destroy()


if __name__ == "__main__":
    root = tk.Tk()
    app = PIDTemperatureControllerGUI(root)
    root.protocol("WM_DELETE_WINDOW", app.on_close)
    root.mainloop()
