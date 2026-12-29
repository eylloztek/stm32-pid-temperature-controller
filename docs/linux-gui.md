# PID Temperature GUI on Linux

The Linux build targets x86-64 desktop systems. The manual build workflow packages the GUI on Ubuntu 22.04 and checks startup on Ubuntu 22.04 and 24.04 under Xvfb. A virtual serial port exercises the command and telemetry paths. Physical USB devices, desktop scaling and window manager behavior still need a separate test.

## Run the packaged GUI

1. Open [Releases](https://github.com/eylloztek/stm32-pid-temperature-controller/releases) and select the asset ending in `-linux-x64.tar.gz`. The Windows ZIP contains a different executable.
2. Open a terminal in the download folder. Use the filename for the version you downloaded. For example, run the following commands for the second beta.

```bash
mkdir -p "$HOME/Applications/pid-gui-0.1.0-beta.2"
tar -xzf PID-Temperature-GUI-0.1.0-beta.2-linux-x64.tar.gz -C "$HOME/Applications/pid-gui-0.1.0-beta.2"
cd "$HOME/Applications/pid-gui-0.1.0-beta.2/PID-Temperature-GUI"
./PID-Temperature-GUI
```

Keep the executable and its `_internal` directory together. Extract the archive on Linux to preserve file permissions and symbolic links. The desktop build includes the Python runtime and Tk. Run it from a graphical desktop session with X11 or XWayland available.

To check a download, place `SHA256SUMS.txt` in the same directory as the archive and run `sha256sum --check --ignore-missing SHA256SUMS.txt`. Verify that your archive is listed with an `OK` result.

## Connect the board

1. Connect the board with a USB data cable. Check which device appears when the board is plugged in. Common names include `/dev/ttyACM0` and `/dev/ttyUSB0`. The number can change between connections.
2. Refresh the **COM Port** list and select the Linux device path. For this project's firmware use 115200 baud, eight data bits, no parity and one stop bit.
3. Click **Connect**. Verify the live readings before starting a control run. The GUI requires a setpoint and temperature on the same newline-terminated telemetry line. For example, `SetPoint: 25.00 Temperature: 25.40 PIDOutput: 32.00`.
4. **START** transmits the current mode, target and gains before enabling control. Check the settings and use a safe test setup. Connecting alone lets you inspect incoming telemetry without starting a control run.

### If the connection fails

- **No serial device** — Check the cable and compare the output of `python3 -m serial.tools.list_ports -v` before and after plugging in the board if you have pySerial installed. With the standalone build, refresh the port list in the GUI.
- **Permission denied** — Run `ls -l /dev/ttyACM0` with your actual device path and compare its group with `id -nG`. On Ubuntu, if the device belongs to `dialout` and your account is authorized to access serial devices, an administrator can run `sudo usermod -aG dialout "$USER"` from your account. Sign out and back in. Membership grants access to other serial devices owned by that group too. Run the GUI as your normal user.
- **Device busy** — Close other programs using the port, including serial monitors and IDE terminals.
- **Blank graph** — Check whether live values update, plotting is active and the selected temperature range covers the data. **Fit** shows the selected range. Widen the limits under **Custom...** if needed.
- **Missing display or GLIBC error** — Use a graphical desktop session. On an older distribution, try the Python source with the system's own Tk libraries.

## Run from source on Ubuntu

From the directory containing `pid_temperature_controller_gui.py`, run the following commands. These dependencies are only needed for the source version.

```bash
sudo apt-get update
sudo apt-get install python3-venv python3-tk
python3 -m venv .venv
.venv/bin/python -m pip install pyserial==3.5
.venv/bin/python pid_temperature_controller_gui.py
```

The Linux executable normally stores `graph_settings.json` and local `saved_pid_values.json` in `~/PID-Temperature-GUI/`. The source version stores the local PID file beside the script. Saving to STM32 Flash requires firmware support.

## Hardware test checklist

- Confirm the window fits the desktop and all controls are reachable. Check wheel scrolling, Ctrl + wheel, Fit and Go to data.
- Apply a range of 24 to 26 °C with a 0.1 °C step. Restart and check that the range survives. Restore a range covering your actual readings.
- Test connect, disconnect and reconnect. Compare live readings with the transmitted data.
- With the actuator disconnected or on a controlled test bench, check START and STOP and verify the firmware response. Test local PID saving with **GUI** as the destination.
- On a failure, record the release version, distribution, `uname -m`, desktop session, serial device and terminal error.
