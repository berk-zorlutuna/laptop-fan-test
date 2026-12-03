#!/usr/bin/env python3
"""
Laptop fan health test for Windows 10/11 and Linux.

Runs three phases and watches fan speeds (RPM) and temperatures:
  1. Idle     - baseline readings
  2. Load     - all CPU cores at 100% to force the fans to ramp up
  3. Cooldown - load stopped; fans should bring the temperature back down

Then it gives a verdict for each fan and for cooling overall.
Needs only Python 3 (no extra packages).

Where the readings come from:
  Linux   - the kernel's sensors in /sys/class/hwmon
  Windows - LibreHardwareMonitor (or OpenHardwareMonitor), which must be
            running as administrator while the test runs. Without it, only
            Windows' ACPI temperature is available (run as administrator).

Usage:
    python fan_test.py                  # default: 20s idle, 120s load, 60s cooldown
    python fan_test.py --load 300       # longer stress phase
    python fan_test.py --csv log.csv    # also save every reading to a CSV file
Press Ctrl+C at any time to stop safely.
"""

import argparse
import base64
import csv
import glob
import json
import multiprocessing as mp
import os
import shutil
import subprocess
import sys
import threading
import time

PLATFORM = sys.platform


def short(name):
    """Readable label from a sensor key ("chip/label" or "id|name")."""
    return name.split("|")[-1] if "|" in name else name.split("/")[-1]


# ================================================================ Linux

def read_int(path):
    try:
        with open(path) as f:
            return int(f.read().strip())
    except (OSError, ValueError):
        return None


def read_str(path, default=""):
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return default


CPU_CHIPS = ("coretemp", "k10temp", "zenpower", "cpu_thermal", "acpitz", "thinkpad")


class LinuxSensors:
    def __init__(self):
        self.fan_paths = {}
        for path in sorted(glob.glob("/sys/class/hwmon/hwmon*/fan*_input")):
            hw = os.path.dirname(path)
            chip = read_str(os.path.join(hw, "name"), "hwmon")
            idx = os.path.basename(path).split("_")[0]          # e.g. "fan1"
            label = read_str(os.path.join(hw, idx + "_label"), idx)
            self.fan_paths[f"{chip}/{label}"] = path

        temps = {}
        for path in sorted(glob.glob("/sys/class/hwmon/hwmon*/temp*_input")):
            hw = os.path.dirname(path)
            chip = read_str(os.path.join(hw, "name"), "hwmon")
            idx = os.path.basename(path).split("_")[0]
            label = read_str(os.path.join(hw, idx + "_label"), idx)
            temps[f"{chip}/{label}"] = path
        if not temps:  # fall back to ACPI thermal zones
            for path in sorted(glob.glob("/sys/class/thermal/thermal_zone*/temp")):
                zone = os.path.dirname(path)
                temps[read_str(os.path.join(zone, "type"), os.path.basename(zone))] = path
        cpu = {k: v for k, v in temps.items() if k.split("/")[0] in CPU_CHIPS}
        self.temp_paths = cpu or temps

        self.fans = list(self.fan_paths)
        self.temps = list(self.temp_paths)
        self.source = "Linux kernel sensors (/sys/class/hwmon)"
        self.notes = []

    def read(self):
        rpm = {k: read_int(p) for k, p in self.fan_paths.items()}
        deg = []
        for p in self.temp_paths.values():
            v = read_int(p)
            if v is not None and 0 < v < 150_000:   # millidegrees; ignore junk
                deg.append(v / 1000.0)
        return rpm, (max(deg) if deg else None)

    def close(self):
        pass


# ================================================================ Windows

# Runs in one long-lived PowerShell process and prints one JSON line per
# second, so we don't pay PowerShell's start-up cost on every reading.
PS_READER = r"""
$ErrorActionPreference = 'SilentlyContinue'
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$ns = $null
foreach ($n in 'root/LibreHardwareMonitor', 'root/OpenHardwareMonitor') {
    if (Get-CimInstance -Namespace $n -ClassName Sensor | Select-Object -First 1) { $ns = $n; break }
}
while ($true) {
    $fans = @{}; $temps = @{}; $src = $ns
    if ($ns) {
        foreach ($s in Get-CimInstance -Namespace $ns -ClassName Sensor) {
            if ($s.Value -eq $null -or [double]::IsNaN([double]$s.Value)) { continue }
            $key = [string]$s.Identifier + '|' + [string]$s.Name
            if ($s.SensorType -eq 'Fan') { $fans[$key] = [double]$s.Value }
            elseif ($s.SensorType -eq 'Temperature') { $temps[$key] = [double]$s.Value }
        }
    }
    if ($temps.Count -eq 0) {
        foreach ($z in Get-CimInstance -Namespace root/wmi -ClassName MSAcpi_ThermalZoneTemperature) {
            $temps['acpi|' + [string]$z.InstanceName] = [math]::Round($z.CurrentTemperature / 10.0 - 273.15, 1)
        }
        if ($temps.Count -gt 0 -and -not $ns) { $src = 'acpi' }
    }
    $line = @{ source = $src; fans = $fans; temps = $temps } | ConvertTo-Json -Compress
    [Console]::Out.WriteLine($line)
    [Console]::Out.Flush()
    Start-Sleep -Milliseconds 1000
}
"""


class WindowsSensors:
    def __init__(self, timeout=45):
        exe = shutil.which("powershell") or shutil.which("pwsh")
        if not exe:
            sys.exit("PowerShell was not found. It's part of Windows 10/11, so check your PATH.")
        encoded = base64.b64encode(PS_READER.encode("utf-16-le")).decode("ascii")
        self.proc = subprocess.Popen(
            [exe, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
             "-EncodedCommand", encoded],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
            text=True, encoding="utf-8", errors="replace",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self.latest = None
        self.ready = threading.Event()
        threading.Thread(target=self._reader, daemon=True).start()

        print("Reading Windows sensors (this can take a few seconds)...")
        self.ready.wait(timeout)
        first = self.latest or {}
        src = first.get("source")
        fans = first.get("fans") or {}
        temps = first.get("temps") or {}

        self.fans = sorted(fans)
        cpu = [k for k in temps if "cpu" in k.lower()]
        self.temps = sorted(cpu or temps)
        self.notes = []
        if src in ("root/LibreHardwareMonitor", "root/OpenHardwareMonitor"):
            self.source = src.split("/")[-1]
        elif src == "acpi":
            self.source = "Windows ACPI thermal zone (no fan readings)"
            self.notes.append("ACPI temperature is coarse and on some laptops never changes. "
                              "LibreHardwareMonitor gives much better readings.")
        else:
            self.source = "none"

    def _reader(self):
        for line in self.proc.stdout:
            line = line.strip().lstrip("﻿")
            if not line.startswith("{"):
                continue
            try:
                self.latest = json.loads(line)
            except ValueError:
                continue
            self.ready.set()

    def read(self):
        d = self.latest or {}
        f, t = d.get("fans") or {}, d.get("temps") or {}
        rpm = {k: (int(round(f[k])) if isinstance(f.get(k), (int, float)) else None)
               for k in self.fans}
        vals = [t[k] for k in self.temps
                if isinstance(t.get(k), (int, float)) and 0 < t[k] < 150]
        return rpm, (max(vals) if vals else None)

    def close(self):
        if self.proc.poll() is None:
            self.proc.kill()


def is_windows_admin():
    try:
        import ctypes
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


# ================================================================ load

def burn(stop):
    x = 0
    while not stop.is_set():
        for i in range(100_000):
            x = (x * 31 + i) % 1_000_003


def start_load():
    stop = mp.Event()
    procs = [mp.Process(target=burn, args=(stop,), daemon=True)
             for _ in range(os.cpu_count() or 1)]
    for p in procs:
        p.start()
    return stop, procs


def stop_load(stop, procs):
    stop.set()
    for p in procs:
        p.join(timeout=2)
        if p.is_alive():
            p.terminate()


# ================================================================ test

def run_phase(name, seconds, sensors, log, max_temp, interval=1.0):
    print(f"\n=== {name} ({seconds}s) ===")
    end = time.time() + seconds
    while time.time() < end:
        rpm, hottest = sensors.read()
        log.append({"t": time.time(), "phase": name, "rpm": rpm, "temp": hottest})
        fan_txt = "  ".join(f"{short(k)}={v if v is not None else '?'}rpm"
                            for k, v in rpm.items()) or "no fan RPM"
        temp_txt = f"{hottest:5.1f}°C" if hottest is not None else "  ?  °C"
        left = int(end - time.time())
        print(f"\r  {temp_txt}   {fan_txt}   ({left:3d}s left)   ", end="", flush=True)
        if hottest is not None and hottest >= max_temp:
            print(f"\n  !! {hottest:.1f}°C reached the safety limit of {max_temp}°C, stopping this phase.")
            return True
        time.sleep(interval)
    print()
    return False


def avg(xs):
    xs = [x for x in xs if x is not None]
    return sum(xs) / len(xs) if xs else None


def no_fans_help(windows):
    print("\nNo fan RPM sensors found. Many laptops hide their fans from the operating system.")
    if windows:
        print("To get fan readings on Windows:")
        print("  1. Install LibreHardwareMonitor (free): https://github.com/LibreHardwareMonitor/LibreHardwareMonitor")
        print("  2. Start it with 'Run as administrator' and leave it open.")
        print("  3. Run this test again.")
        print("If LibreHardwareMonitor shows no fans either, your laptop doesn't expose them.")
        print("Your laptop maker's diagnostics usually include a fan test instead:")
        print("  HP PC Hardware Diagnostics, Dell SupportAssist, Lenovo Diagnostics,")
        print("  or your maker's control app (e.g. ASUS Armoury Crate, MSI Center).")
    else:
        print("Try loading your vendor's driver, then run this again:")
        print("  ThinkPad: sudo modprobe thinkpad_acpi     Dell: sudo modprobe dell_smm_hwmon")
        print("  ASUS: asus_wmi / asus-nb-wmi              Others: NBFC-Linux (nbfc)")
    print("Meanwhile, the temperature results above still show whether cooling works,")
    print("and you can listen: the fan should get clearly louder during the load phase.")


def analyse(log, fans, hit_limit, windows=False):
    print("\n" + "=" * 60 + "\nRESULTS\n" + "=" * 60)
    by = lambda ph: [r for r in log if r["phase"] == ph]
    idle, load, cool = by("Idle"), by("Load"), by("Cooldown")
    problems = 0

    t_idle = avg([r["temp"] for r in idle])
    t_peak = max((r["temp"] for r in load if r["temp"] is not None), default=None)
    t_end = cool[-1]["temp"] if cool and cool[-1]["temp"] is not None else None

    # ---- temperatures
    if t_idle is not None and t_peak is not None:
        print(f"\nTemperature: idle {t_idle:.1f}°C -> peak {t_peak:.1f}°C under load"
              + (f" -> {t_end:.1f}°C after cooldown" if t_end is not None else ""))
        if hit_limit or t_peak >= 95:
            print("  [WARN] Got very hot. The CPU is probably throttling. Likely dust in the")
            print("         heatsink/fan, dried thermal paste, or a weak fan.")
            problems += 1
        elif t_peak >= 88:
            print("  [ OK ] Hot but within the normal range for many laptops under full load.")
        else:
            print("  [ OK ] Temperatures stayed in a healthy range.")
        if t_end is not None:
            # Measure from the hottest point seen, in case a sensor lags behind.
            t_top = max([t_peak] + [r["temp"] for r in cool if r["temp"] is not None])
            drop = t_top - t_end
            if drop < 10 and t_peak - t_idle > 15:
                print(f"  [WARN] Only dropped {drop:.1f}°C during cooldown. Cooling is slow;")
                print("         the fan may not be moving enough air.")
                problems += 1
            else:
                print(f"  [ OK ] Dropped {drop:.1f}°C during cooldown.")
    else:
        print("\nNo temperature readings, so temperatures can't be judged.")

    # ---- fans
    if not fans:
        no_fans_help(windows)
    for name in fans:
        r_idle = avg([r["rpm"].get(name) for r in idle])
        loads = [r["rpm"].get(name) for r in load if r["rpm"].get(name) is not None]
        r_peak = max(loads, default=None)
        r_end = cool[-1]["rpm"].get(name) if cool else None
        print(f"\nFan '{short(name)}':")
        if r_peak is None:
            print("  [ ?  ] Could not read this fan.")
            continue
        print(f"  idle {r_idle or 0:.0f} rpm -> peak {r_peak} rpm under load"
              + (f" -> {r_end} rpm after cooldown" if r_end is not None else ""))
        heated = t_peak is not None and t_idle is not None and t_peak - t_idle > 10
        if r_peak == 0:
            if heated:
                print("  [FAIL] Fan reports 0 RPM while the CPU heated up. It's not spinning,")
                print("         is stuck, or its connector/sensor is faulty.")
                problems += 1
            else:
                print("  [ ?  ] Stayed at 0 RPM, but the CPU barely heated. Run a longer --load.")
        elif r_idle and r_peak < r_idle * 1.15 and heated:
            print("  [WARN] Speed barely increased under load. The fan may be stuck at a fixed")
            print("         speed, or fan control is set to manual.")
            problems += 1
        else:
            print("  [ OK ] Fan ramped up under load as it should.")
        jumps = [abs(a - b) for a, b in zip(loads, loads[1:])]
        if jumps and r_peak and max(jumps) > 0.5 * r_peak:
            print("  [WARN] RPM jumped around erratically. Can mean a worn bearing or a")
            print("         loose connector. Listen for grinding or rattling.")
            problems += 1

    print("\n" + "=" * 60)
    if not fans and t_peak is None:
        print("VERDICT: Not enough sensor data to judge. No fan or temperature readings.")
        return 0
    if problems:
        print(f"VERDICT: {problems} possible problem(s) found, see the WARN/FAIL lines above.")
    else:
        print("VERDICT: Fans and cooling look healthy.")
    print("Also listen: grinding, clicking or rattling means a worn fan even if the numbers look fine.")
    return problems


def main():
    ap = argparse.ArgumentParser(description="Test laptop fan health under CPU load.")
    ap.add_argument("--idle", type=int, default=20, help="idle baseline seconds (default 20)")
    ap.add_argument("--load", type=int, default=120, help="full-load seconds (default 120)")
    ap.add_argument("--cool", type=int, default=60, help="cooldown seconds (default 60)")
    ap.add_argument("--max-temp", type=float, default=97, help="stop load at this °C (default 97)")
    ap.add_argument("--csv", help="save all readings to this CSV file")
    args = ap.parse_args()

    try:  # never crash on a console that can't print "°"
        sys.stdout.reconfigure(errors="replace")
    except Exception:
        pass

    windows = PLATFORM.startswith("win")
    if windows:
        sensors = WindowsSensors()
    elif PLATFORM.startswith("linux"):
        sensors = LinuxSensors()
    else:
        sys.exit("This script works on Windows 10/11 and Linux only.")

    print(f"Sensor source: {sensors.source}")
    print(f"Found {len(sensors.fans)} fan(s): {', '.join(map(short, sensors.fans)) or 'none'}")
    print(f"Found {len(sensors.temps)} temperature sensor(s): "
          f"{', '.join(map(short, sensors.temps)) or 'none'}")
    for note in sensors.notes:
        print(f"Note: {note}")
    if windows and sensors.source == "none":
        print("Note: no sensors could be read. Start LibreHardwareMonitor as administrator, "
              "or run this from an administrator terminal for ACPI temperatures.")
        if not is_windows_admin():
            print("      (This terminal is not running as administrator.)")
    print("Plug in the charger and close other heavy apps for accurate results.")

    log, hit_limit, stop, procs = [], False, None, []
    try:
        run_phase("Idle", args.idle, sensors, log, args.max_temp)
        stop, procs = start_load()
        hit_limit = run_phase("Load", args.load, sensors, log, args.max_temp)
        stop_load(stop, procs)
        stop = None
        run_phase("Cooldown", args.cool, sensors, log, args.max_temp + 50)
    except KeyboardInterrupt:
        print("\nStopped by user.")
    finally:
        if stop is not None:
            stop_load(stop, procs)
        sensors.close()

    if args.csv and log:
        with open(args.csv, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["seconds", "phase", "max_temp_c"] + [short(k) for k in sensors.fans])
            t0 = log[0]["t"]
            for r in log:
                w.writerow([f"{r['t'] - t0:.1f}", r["phase"], r["temp"]]
                           + [r["rpm"].get(k) for k in sensors.fans])
        print(f"Readings saved to {args.csv}")

    if log:
        sys.exit(1 if analyse(log, sensors.fans, hit_limit, windows) else 0)


if __name__ == "__main__":
    main()
