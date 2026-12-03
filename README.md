# laptop-fan-test

A Linux script that checks whether your laptop's fans and cooling are healthy.
It needs only Python 3, with no extra packages.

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

## Usage

```bash
python3 fan_test.py
```

Plug in the charger and close heavy apps first.

| Option | Default | Meaning |
| --- | --- | --- |
| `--idle N` | 20 | idle baseline, in seconds |
| `--load N` | 120 | full-load phase, in seconds |
| `--cool N` | 60 | cooldown phase, in seconds |
| `--max-temp C` | 97 | stop the load at this temperature (°C) |
| `--csv FILE` | | save every reading to a CSV file |

The script exits with code 0 when no problems are found and 1 when it finds any.

## If no fans are found

Many laptops don't report fan speed to Linux. Try your manufacturer's driver, then run again:

- ThinkPad: `sudo modprobe thinkpad_acpi`
- Dell: `sudo modprobe dell_smm_hwmon`
- ASUS: `asus_wmi` / `asus-nb-wmi`
- Others: [NBFC-Linux](https://github.com/nbfc-linux/nbfc-linux)

Without fan readings, the script still judges cooling from temperatures.
Also listen: grinding, clicking or rattling means a worn fan even if the numbers look fine.

## Status

Tested only with simulated readings so far, not yet on real laptop hardware.
Sensor names differ between manufacturers, so results may vary.
