#!/usr/bin/env python3
"""
Laptop fan health test for Linux.

Runs three phases and watches fan speeds (RPM) and temperatures:
  1. Idle     - baseline readings
  2. Load     - all CPU cores at 100% to force the fans to ramp up
  3. Cooldown - load stopped; fans should bring the temperature back down

Then it gives a verdict for each fan and for cooling overall.
No extra packages needed: reads the kernel's sensors from /sys directly.

Usage:
    python3 fan_test.py                  # default: 20s idle, 120s load, 60s cooldown
    python3 fan_test.py --load 300       # longer stress phase
    python3 fan_test.py --csv log.csv    # also save every reading to a CSV file
Press Ctrl+C at any time to stop safely.
"""

import argparse
import csv
import glob
import multiprocessing as mp
import os
import sys
import time

# ---------------------------------------------------------------- sensors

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


def find_fans():
    """Return {label: path} for every fan the kernel reports an RPM for."""
    fans = {}
    for path in sorted(glob.glob("/sys/class/hwmon/hwmon*/fan*_input")):
        hw = os.path.dirname(path)
        chip = read_str(os.path.join(hw, "name"), "hwmon")
        idx = os.path.basename(path).split("_")[0]           # e.g. "fan1"
        label = read_str(os.path.join(hw, idx + "_label"), idx)
        fans[f"{chip}/{label}"] = path
    return fans


CPU_CHIPS = ("coretemp", "k10temp", "zenpower", "cpu_thermal", "acpitz", "thinkpad")


def find_temps():
    """Return {label: path} for temperature sensors, CPU sensors first."""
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
    # Keep CPU-related sensors if there are any, otherwise keep all.
    cpu = {k: v for k, v in temps.items() if k.split("/")[0] in CPU_CHIPS}
    return cpu or temps


def sample(fans, temps):
    rpm = {k: read_int(p) for k, p in fans.items()}
    deg = {}
    for k, p in temps.items():
        v = read_int(p)
        if v is not None and 0 < v < 150_000:   # millidegrees; ignore junk
            deg[k] = v / 1000.0
    return rpm, deg


# ---------------------------------------------------------------- load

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


# ---------------------------------------------------------------- test

def run_phase(name, seconds, fans, temps, log, max_temp, interval=1.0):
    print(f"\n=== {name} ({seconds}s) ===")
    end = time.time() + seconds
    while time.time() < end:
        rpm, deg = sample(fans, temps)
        hottest = max(deg.values()) if deg else None
        log.append({"t": time.time(), "phase": name, "rpm": rpm,
                    "temp": hottest})
        fan_txt = "  ".join(f"{k.split('/')[-1]}={v if v is not None else '?'}rpm"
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


def analyse(log, fans, hit_limit):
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
            drop = t_peak - t_end
            if drop < 10 and t_peak - t_idle > 15:
                print(f"  [WARN] Only dropped {drop:.1f}°C during cooldown. Cooling is slow;")
                print("         the fan may not be moving enough air.")
                problems += 1
            else:
                print(f"  [ OK ] Dropped {drop:.1f}°C during cooldown.")
    else:
        print("\nNo temperature sensors found, so temperatures can't be judged.")

    # ---- fans
    if not fans:
        print("\nNo fan RPM sensors found. Many laptops hide their fans from Linux.")
        print("Try loading your vendor's driver, then run this again:")
        print("  ThinkPad: sudo modprobe thinkpad_acpi     Dell: sudo modprobe dell_smm_hwmon")
        print("  ASUS: asus_wmi / asus-nb-wmi              Others: NBFC-Linux (nbfc)")
        print("Meanwhile, the temperature results above still show whether cooling works,")
        print("and you can listen: the fan should get clearly louder during the load phase.")
    for name in fans:
        r_idle = avg([r["rpm"][name] for r in idle])
        loads = [r["rpm"][name] for r in load if r["rpm"][name] is not None]
        r_peak = max(loads, default=None)
        r_end = cool[-1]["rpm"][name] if cool else None
        print(f"\nFan '{name}':")
        if r_peak is None:
            print("  [ ?  ] Could not read this fan.")
            continue
        print(f"  idle {r_idle:.0f} rpm -> peak {r_peak} rpm under load"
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
        # Check for erratic readings (big jumps between consecutive samples)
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

    if not sys.platform.startswith("linux"):
        sys.exit("This script only works on Linux.")

    fans, temps = find_fans(), find_temps()
    print(f"Found {len(fans)} fan(s): {', '.join(fans) or 'none'}")
    print(f"Found {len(temps)} temperature sensor(s): {', '.join(temps) or 'none'}")
    print("Plug in the charger and close other heavy apps for accurate results.")

    log, hit_limit, stop = [], False, None
    try:
        run_phase("Idle", args.idle, fans, temps, log, args.max_temp)
        stop, procs = start_load()
        hit_limit = run_phase("Load", args.load, fans, temps, log, args.max_temp)
        stop_load(stop, procs)
        stop = None
        run_phase("Cooldown", args.cool, fans, temps, log, args.max_temp + 50)
    except KeyboardInterrupt:
        print("\nStopped by user.")
    finally:
        if stop is not None:
            stop_load(stop, procs)

    if args.csv and log:
        with open(args.csv, "w", newline="") as f:
            w = csv.writer(f)
            w.writerow(["seconds", "phase", "max_temp_c"] + list(fans))
            t0 = log[0]["t"]
            for r in log:
                w.writerow([f"{r['t'] - t0:.1f}", r["phase"], r["temp"]]
                           + [r["rpm"][k] for k in fans])
        print(f"Readings saved to {args.csv}")

    if log:
        sys.exit(1 if analyse(log, fans, hit_limit) else 0)


if __name__ == "__main__":
    main()
