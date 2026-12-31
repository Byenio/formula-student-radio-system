#!/usr/bin/env python3
"""
walk.py -- flash, check and record in the field, without internet (FIELD_TEST test C)

    walk.py check                        what is on the ST-LINK, and what does it hear? (10 s)
    walk.py flash master flrc            flash and check; configs: gfsk, flrc (slave also gfsk_hsoff, flrc_hsoff)
    walk.py rec 50                       60 s at 50 m, antennas at 0.3 m; config read from the slave
    walk.py rec 50 --high                the same with the antennas at 1 m
    walk.py rec 30 --variant body        extra run at a point: rep, end (same point again), body (you in between)
    walk.py list                         loss of every point so far

Runs go to runs_walk_low/ and runs_walk_high/, one line each to walk_log.csv.
field.py then analyses each folder. Firmware comes from fw/ next to this file,
or from the repo's build folders. The slave is logged; the master stands at the
other end with its PTT on (100 packets/s).
"""
import argparse
import csv
import glob
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time

from serial.tools import list_ports

HERE = os.path.dirname(os.path.abspath(__file__))
REPO_BUILDS = {("master", "gfsk"): "walk_gfsk", ("master", "flrc"): "walk_flrc"}
CONFIG = {("0", "3"): "gfsk", ("3", "3"): "flrc", ("0", "0"): "gfsk_hsoff", ("3", "0"): "flrc_hsoff"}   # phy, rx_gain
CHIP = {"master": "0x479", "slave": "0x454"}
RATE = 100.0            # voice packets/s with PTT on (S2)
RUNS = {"low": "runs_walk_low", "high": "runs_walk_high"}
LOG = ["time", "folder", "tag", "loss_pct", "rx_per_s", "rssi_median", "damaged", "build", "tx_power", "note"]


def die(msg):
    sys.exit("\n  !! " + msg + "\n")


def image(board, config):
    for p in (os.path.join(HERE, "fw", f"{board}_{config}.bin"),
              os.path.join(HERE, "..", "..", "firmware", board, "build", REPO_BUILDS.get((board, config), config), f"{board}.bin")):
        if os.path.exists(p):
            return os.path.normpath(p)
    die(f"no firmware for {board} {config}")


def programmer():
    exe = "STM32_Programmer_CLI"
    found = shutil.which(exe) or next((p for pat in (
        "/opt/st/stm32cubeclt*/STM32CubeProgrammer/bin/" + exe,
        os.path.expanduser("~/STMicroelectronics/STM32Cube/STM32CubeProgrammer/bin/") + exe,
        "/usr/local/STMicroelectronics/STM32Cube/STM32CubeProgrammer/bin/" + exe,
        r"C:\ST\STM32CubeCLT*\STM32CubeProgrammer\bin" + "\\" + exe + ".exe",
        r"C:\Program Files\STMicroelectronics\STM32Cube\STM32CubeProgrammer\bin" + "\\" + exe + ".exe",
        "/Applications/STMicroelectronics/STM32Cube/STM32CubeProgrammer/STM32CubeProgrammer.app/Contents/MacOs/bin/" + exe,
    ) for p in sorted(glob.glob(pat), reverse=True)), None)
    return found or die("STM32CubeProgrammer not found: install it, or put STM32_Programmer_CLI on the PATH")


def port():
    p = [x for x in list_ports.comports() if x.vid == 0x0483 and x.pid not in (0x5710, 0x5711, 0xDF11)]
    if len(p) != 1:
        die(f"{len(p)} ST-LINK ports found, need exactly one: " + ", ".join(x.device for x in p))
    return p[0].device


def record(root, tag, seconds, board="slave"):
    r = subprocess.run([sys.executable, os.path.join(HERE, "statlink.py"), port(), "--board", board, "--tag", tag,
                        "--duration", str(seconds), "--out", root, "--quiet"], capture_output=True, text=True)
    if r.returncode:
        die("logger failed:\n" + r.stderr[-800:])
    return max(glob.glob(os.path.join(root, f"*_{board}_{tag}")), key=os.path.basename)


def read(run):
    f = glob.glob(os.path.join(run, "samples*.csv"))
    if not f:
        die("no data from the board: is it powered, and is the MINIE pushed in all the way?")
    if len(f) > 1:
        die("two boards in one run")
    s = json.load(open(os.path.join(run, "meta.json")))["schemas"][0]
    rows = sorted(csv.DictReader(open(f[0])), key=lambda x: float(x["host_time"]))
    t0 = float(rows[0]["host_time"])
    w = [x for x in rows if float(x["host_time"]) - t0 >= 3] or rows      # as field.py: skip the start
    a, b = w[0], w[-1]
    t = max(1e-3, float(b["host_time"]) - float(a["host_time"]))
    rssi = sorted(int(x["radio.rssi"]) for x in w)
    d = {k: (int(b["radio." + k]) - int(a["radio." + k])) for k in ("rx", "tx", "crc_err")}
    return dict(board=s["board"], build=s["build"].split()[0], t=t, rx=d["rx"] / t, tx=d["tx"] / t, bad=d["crc_err"],
                loss=100 * (1 - d["rx"] / t / RATE), rssi=rssi[len(rssi) // 2] if d["rx"] else None, power=b["radio.tx_power"],
                config=CONFIG.get((b["radio.phy"], b["radio.rx_gain"]), "?"), ptt=b.get("ptt.open"),
                reboot=any(int(y["t_ms"]) < int(x["t_ms"]) for x, y in zip(rows, rows[1:])))


def look(seconds=8, required=True):
    with tempfile.TemporaryDirectory() as t:
        run = record(t, "look", seconds, "x")
        if not required and not glob.glob(os.path.join(run, "samples*.csv")):
            return None
        return read(run)


def show(x):
    print(f"  {x['board']}  {x['config']}  build {x['build']}  TX power {x['power']}")
    if x["board"] == "master":
        print(f"  sends {x['tx']:.0f} packets/s, PTT {'ON' if x['ptt'] == '1' else 'OFF: press the button on the master'}")
    else:
        print(f"  hears {x['rx']:.1f} packets/s, signal {x['rssi']} dBm, {x['bad']} damaged")
        if x["rx"] < 1:
            print("  hears nothing: PTT off, other modulation on the master, or out of range")
        if x["rx"] > 103:
            print("  more than 100/s: telemetry is on, unplug the Nucleo")
    if x["power"] != "-18":
        print("  !! TX power is not -18: do not use this build outside")


def cmd_check(a):
    show(look())
    programmer()
    for b, c in (("master", "gfsk"), ("master", "flrc"), *(("slave", c) for c in CONFIG.values())):
        image(b, c)
    print("  programmer and all six firmware files found")


def cmd_flash(a):
    f = image(a.board, a.config)
    cp = programmer()
    # Ask the running firmware which board this is. Not mode=HOTPLUG: on the
    # slave's U375 it leaves every interrupt disabled until a reset (2026-12-30).
    x = look(7, required=False)
    if x:
        wrong = x["board"] != a.board
    else:                       # silent board: read the chip ID, which resets it
        out = subprocess.run([cp, "-c", "port=SWD", "-rst"], capture_output=True, text=True).stdout
        wrong = CHIP[a.board] not in out
    if wrong:
        die(f"this is not the {a.board} (or the board has no power). Nothing flashed.")
    print(f"  flashing {a.board} {a.config} ({os.path.basename(f)}, sha256 {hashlib.sha256(open(f, 'rb').read()).hexdigest()[:8]})")
    r = subprocess.run([cp, "-c", "port=SWD", "-w", f, "0x08000000", "-v", "-rst"], capture_output=True, text=True)
    if "Download verified successfully" not in r.stdout:
        die("flash failed:\n" + r.stdout[-800:])
    time.sleep(3)
    x = look()
    show(x)
    if (x["board"], x["config"]) != (a.board, a.config):
        die(f"expected {a.board} {a.config}")
    print("  OK" + ("  (the flash turned the PTT off: press the button)" if a.board == "master" else ""))


def cmd_rec(a):
    height = "high" if a.high else "low"
    root = os.path.join(HERE, RUNS[height])
    x = look(7)
    if x["board"] != "slave":
        die("the MINIE is on the master; it belongs on the slave for a recording")
    if x["config"] == "?" or x["power"] != "-18":
        die(f"unexpected build: {x}")
    tag = f"C_{x['config']}_d{a.metres}" + (f"_{a.variant}" if a.variant else "")
    if glob.glob(os.path.join(root, f"*_slave_{tag}")):
        die(f"{tag} exists already in {RUNS[height]}: add --variant rep (then rep2, rep3 ...)")
    print(f"  {tag}, antennas {height}: hears {x['rx']:.0f}/s now, recording {a.seconds} s, don't move ...")
    os.makedirs(root, exist_ok=True)
    y = read(record(root, tag, a.seconds))
    print(f"\n  LOSS {y['loss']:.1f} %   signal {y['rssi']} dBm   {y['rx']:.1f} packets/s   {y['bad']} damaged")
    if y["reboot"]:
        print("  !! the slave restarted during this run: repeat it with --variant rep")
    if y["rx"] < 1:
        print("  !! nothing received. If the last point was fine, check the master's PTT before you believe this.")
    note = a.note if a.note is not None else input("  note (obstacles, people, exact place; Enter = none): ")
    log = os.path.join(HERE, "walk_log.csv")
    new = not os.path.exists(log)
    with open(log, "a", newline="") as f:
        w = csv.writer(f)
        if new:
            w.writerow(LOG)
        w.writerow([time.strftime("%Y-%m-%d %H:%M:%S"), RUNS[height], tag, f"{y['loss']:.2f}", f"{y['rx']:.2f}",
                    y["rssi"], y["bad"], y["build"], y["power"], note])


def cmd_list(a):
    log = os.path.join(HERE, "walk_log.csv")
    if not os.path.exists(log):
        die("no runs yet")
    for r in csv.DictReader(open(log)):
        print(f"  {r['time'][11:16]}  {r['folder'][10:]:4}  {r['tag']:26} {float(r['loss_pct']):6.1f} %  {r['rssi_median']:>5} dBm  {r['note']}")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("check").set_defaults(run=cmd_check)
    p = sub.add_parser("flash")
    p.add_argument("board", choices=list(CHIP))
    p.add_argument("config", choices=list(CONFIG.values()))
    p.set_defaults(run=cmd_flash)
    p = sub.add_parser("rec")
    p.add_argument("metres", type=int)
    p.add_argument("--high", action="store_true", help="antennas at 1 m instead of 0.3 m")
    p.add_argument("--variant", default="", help="rep, rep2, end, body ...")
    p.add_argument("--seconds", type=int, default=63, help="default 63: the first 3 s are not counted")
    p.add_argument("--note", help="skip the question at the end")
    p.set_defaults(run=cmd_rec)
    sub.add_parser("list").set_defaults(run=cmd_list)
    a = ap.parse_args()
    a.run(a)


if __name__ == "__main__":
    main()
