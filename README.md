# laptop-fan-test

A script that checks whether your laptop's fans and cooling are healthy.
Works on **Windows 10/11** and **Linux**. It needs only Python 3, with no extra Python packages.

## What it does

1. **Idle (20 s):** records the normal fan speed (RPM) and CPU temperature.
2. **Load (120 s):** runs every CPU core at 100% so the fans should speed up.
3. **Cooldown (60 s):** stops the load and checks that the temperature comes back down.

Each check is marked **OK**, **WARN** or **FAIL**, followed by an overall verdict:

- **FAIL:** a fan reads 0 RPM while the CPU heats up (dead or stuck fan).
- **WARN:** a fan barely speeds up under load (fixed speed or manual fan control).
- **WARN:** fan speed jumps around erratically (possible worn bearing or loose connector).
- **WARN:** the CPU reaches 95 °C or more, or cools slowly (dust, old thermal paste or a weak fan).

For safety, the load stops early at 97 °C. Press Ctrl+C at any time to stop.

## Windows 10/11

Windows has no built-in way to read fan speed, so the script reads sensors through
**LibreHardwareMonitor**, a free, open-source tool.

1. Install Python 3 from [python.org](https://www.python.org/downloads/) or the Microsoft Store.
2. Download [LibreHardwareMonitor](https://github.com/LibreHardwareMonitor/LibreHardwareMonitor/releases),
   unzip it, right-click `LibreHardwareMonitor.exe` and choose **Run as administrator**. Leave it open.
   Check that it lists your fans (look for a "Fans" group with RPM values).
3. Plug in the charger, open a terminal (PowerShell or Command Prompt) in this folder and run:

   ```
   python fan_test.py
   ```

OpenHardwareMonitor also works. Without either one, the script falls back to Windows' ACPI
temperature reading (run the terminal as administrator for that). This gives no fan speeds,
and on some laptops the ACPI temperature never changes.

If LibreHardwareMonitor shows no fans, your laptop doesn't expose them to Windows. Use your
laptop maker's diagnostics instead, which usually include a fan test: HP PC Hardware Diagnostics,
Dell SupportAssist, Lenovo Diagnostics, or your maker's control app (ASUS Armoury Crate, MSI Center).

## Linux

Readings come straight from the kernel (`/sys/class/hwmon`). Plug in the charger and run:

```bash
python3 fan_test.py
```

If no fans are found, try your laptop maker's driver and run again:

- ThinkPad: `sudo modprobe thinkpad_acpi`
- Dell: `sudo modprobe dell_smm_hwmon`
- ASUS: `asus_wmi` / `asus-nb-wmi`
- Others: [NBFC-Linux](https://github.com/nbfc-linux/nbfc-linux)

## Options

| Option | Default | Meaning |
| --- | --- | --- |
| `--idle N` | 20 | idle baseline, in seconds |
| `--load N` | 120 | full-load phase, in seconds |
| `--cool N` | 60 | cooldown phase, in seconds |
| `--max-temp C` | 97 | stop the load at this temperature (°C) |
| `--csv FILE` | | save every reading to a CSV file |

The script exits with code 0 when no problems are found and 1 when it finds any.

Without fan readings, the script still judges cooling from temperatures.
Also listen: grinding, clicking or rattling means a worn fan even if the numbers look fine.

## Status

Not yet tested on real laptop hardware. The Windows support was tested on Linux with
simulated LibreHardwareMonitor readings, not on an actual Windows machine.
Sensor names differ between manufacturers, so results may vary.
