"""Exercise the real serial reader, parser and command writer on a Linux PTY."""

import os
import pty
import select
import sys
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import pid_temperature_controller_gui as gui


def receive(master, suffix):
    result = bytearray()
    deadline = time.monotonic() + 4
    while not result.endswith(suffix):
        remaining = deadline - time.monotonic()
        if remaining <= 0 or not select.select([master], [], [], remaining)[0]:
            raise TimeoutError(f"Missing {suffix!r} in {result!r}")
        result.extend(os.read(master, 4096))
    return bytes(result)


def test_connection(app, master, device, process_events):
    # PTYs do not normally appear in pySerial's USB device list.
    app.port_combo.set(device)
    assert app.port_combo.get() == device
    app.connect_serial()
    assert app.serial_port.is_open and app.serial_port.port == device
    app.start_pid()
    commands = receive(master, b"START\r\n").splitlines()
    assert [line.split(b":")[0] for line in commands] == [
        b"MODE", b"SETPOINT", b"KP", b"KI", b"KD", b"START"
    ], commands
    os.write(master, b"SetPoint: 25.00 Tempera")
    time.sleep(0.15)
    os.write(master, b"ture: 25.40 PIDOutput: 32.00\r\nSetPoint: 25 Temperature: 25.2 PIDOutput: 18\n")
    deadline = time.monotonic() + 5
    while len(app.temperature_data) < 2 and time.monotonic() < deadline:
        process_events()
        time.sleep(0.01)
    assert list(app.temperature_data) == [25.4, 25.2], list(app.temperature_data)
    assert list(app.setpoint_data) == [25.0, 25.0]
    assert list(app.pid_output_data) == [32.0, 18.0]
    app.stop_pid()
    assert receive(master, b"STOP\r\n") == b"STOP\r\n"
    app.disconnect_serial()
    assert app.serial_port is None and not app.running


def fail_dialog(title, message, **kwargs):
    raise RuntimeError(f"{title}: {message}")


def main():
    root = gui.tk.Tk()
    errors = []
    root.report_callback_exception = lambda cls, value, tb: errors.append(value)
    master, slave = pty.openpty()
    app = None
    try:
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"HOME": tmp}), \
                patch.object(gui.messagebox, "showerror", fail_dialog), \
                patch.object(gui.messagebox, "showwarning", fail_dialog):
            os.environ.pop("LOCALAPPDATA", None)
            app = gui.PIDTemperatureControllerGUI(root)
            root.update()
            assert root.winfo_viewable()
            device = os.ttyname(slave)
            for _ in range(2):
                test_connection(app, master, device, root.update)
            plot = app.plot
            plot.custom = plot.scale = gui.TemperatureScale.parse(24, 26, "0.1")
            plot.save_settings()
            assert plot.settings_path.is_relative_to(Path(tmp))
            assert plot.read_settings() == plot.scale
            plot.set_zoom(0)
            root.after(200, root.quit)
            root.mainloop()
            assert plot.size and plot.size[2] == plot.scale
            assert all(plot.traces), plot.traces
            if errors:
                raise errors[0]
            print("Tk startup, PTY traffic, reconnect, graph and settings passed.")
    finally:
        if app:
            app.disconnect_serial()
        root.destroy()
        os.close(slave)
        os.close(master)


if __name__ == "__main__":
    main()
