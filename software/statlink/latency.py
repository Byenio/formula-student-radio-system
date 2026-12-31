#!/usr/bin/env python3
"""
latency.py -- end-to-end voice latency from one microphone recording.

    uv run python latency.py record --tag lat_gfsk_up --duration 60
    uv run python latency.py analyse runs/*_lat_gfsk_up runs/*_lat_gfsk_down

Snap your fingers next to BOTH microphones (driver headset and PC). The PC mic
hears the snap directly, then again when the far end plays it back into the
same mic. The time between the two is the whole path, mouth to ear: mic, codec,
radio, USB, PC buffers, loudspeaker. One microphone and one clock, so there is
nothing to synchronise and no probe to connect.

    up    driver -> pit   driver PTT on, app mic closed, PC speaker by the PC mic
    down  pit -> driver   app mic open, driver PTT off, driver earpiece by the PC mic
    ctrl  no PTT          must find no echoes. Do it in every new room: a livelier
                          one may need a higher MIN_SIZE

One snap every 2-3 s. Distances of 10 cm add 0.3 ms, which is ignored.

record  writes runs/<timestamp>_<tag>/audio.wav + meta.json (pw-record; radio_station
        keeps running). *.wav is gitignored: commit with git add -f.
analyse prints and writes latency.md + latency.png/.svg, and snaps.csv per run.

How the delay is found: 400-3000 Hz band (what the radio passes), then the
envelope. A snap is a sharp rise after quiet. Its echo is the delay, between
MIN_MS and MAX_MS, where the largest copy of the snap's own shape fits. Copies
smaller than MIN_SIZE are taken for room reflections and count as "no echo": if
many snaps have none, turn the loudspeaker up. On synthetic recordings the delay
is right to 0.2 ms per snap, and a control without echoes gives none.
"""
import argparse
import csv
import json
import os
import statistics as st
import subprocess
import sys
import time
import wave

import numpy as np

from plot_matrix import INK2, SERIES, SURFACE, md_table, plt, save, style_axis

NAMES = {                           # row labels in the figure
    "lat_gfsk_up2": "driver → pit, GFSK\nPTT held",
    "lat_gfsk_up_rekey": "driver → pit, GFSK\nre-keyed",
    "lat_flrc_up_rekey": "driver → pit, FLRC\nre-keyed",
    "lat_gfsk_down_rekey": "pit → driver, GFSK\nre-keyed",
    "lat_flrc_down_rekey": "pit → driver, FLRC\nre-keyed",
}
CLEAR = 0.67                        # second-best copy must be below this x the best
BAND = (400.0, 3000.0)
MIN_MS, MAX_MS = 25.0, 500.0        # where an echo is searched
GAP_S = 0.55                        # nothing within this after a snap is a new snap
SNAP_OVER_NOISE = 30.0              # energy, x median
SNAP_MIN = 1000.0                   # and at least 3 % of full scale (0.5 ms RMS): the
                                    # TX buzz starting at key-on reaches about 500
MIN_SIZE = 0.1                      # smallest echo accepted, x the snap itself. From the
                                    # real control run (2026-12-22): see ctrl in the header


def envelope(path):
    with wave.open(path) as w:
        fs, ch = w.getframerate(), w.getnchannels()
        if w.getsampwidth() != 2:
            sys.exit(f"{path}: need 16-bit audio")
        x = np.frombuffer(w.readframes(w.getnframes()), "<i2").astype(float)[::ch]
    if len(x) < fs:
        sys.exit(f"{path}: shorter than 1 s")
    peak = float(np.abs(x).max())
    f = np.fft.rfftfreq(len(x), 1 / fs)
    spec = np.fft.rfft(x)
    spec[(f < BAND[0]) | (f > BAND[1])] = 0
    e = np.fft.irfft(spec, len(x)) ** 2
    k = int(fs * 0.0005)
    return np.convolve(e, np.ones(k) / k, "same"), fs, peak


def onset(env, peak_i, back):
    """First sample of the rise that reaches a quarter of the peak."""
    a = max(0, peak_i - back)
    return a + int(np.argmax(env[a:peak_i + 1] >= 0.25 * env[peak_i]))


def echoes(env, fs):
    """[(snap time s, delay ms or None)]"""
    ms = fs / 1000
    noise = max(float(np.median(env)), 1e-9)
    k = int(0.001 * fs)                 # amplitude, smoothed 1 ms
    amp = np.convolve(np.sqrt(np.maximum(env, 0)), np.ones(k) / k, "same")
    out, i, last = [], int(0.1 * fs), len(env) - int((MAX_MS + 30) * ms)
    loud = np.flatnonzero(env > max(SNAP_OVER_NOISE * noise, SNAP_MIN ** 2))
    while True:
        k = np.searchsorted(loud, i)
        if k >= len(loud) or loud[k] >= last:
            break
        s = loud[k]
        p = s + int(np.argmax(env[s:s + int(8 * ms)]))
        t0 = onset(env, p, int(8 * ms))
        # Slide the snap's own shape (5 ms before to 25 ms after its onset) over
        # what follows. "size" is how big a copy of the snap fits at each delay.
        # The real echo is the biggest copy: reflections are smaller, and so are
        # the repeats at 2x, 3x the delay (or the loop would howl).
        pre, post = int(5 * ms), int(25 * ms)
        tmpl = amp[t0 - pre:t0 + post] - amp[t0 - pre:t0 + post].mean()
        lo, hi = int(MIN_MS * ms), int(MAX_MS * ms)
        size = np.correlate(amp[t0 - pre + lo:t0 + post + hi], tmpl, "valid") / (tmpl @ tmpl)
        k = int(np.argmax(size))
        lag, best = lo + k, size[k]
        # The TX buzz repeats every 10 ms, so it fits equally well in many places.
        size[max(0, k - int(8 * ms)):k + int(8 * ms)] = 0
        clear = size.max() < CLEAR * best
        delay = lag / ms if best >= MIN_SIZE and clear else None
        out.append((t0 / fs, delay))
        i = t0 + int(GAP_S * fs)
    return out


def record(a):
    run = os.path.join(a.root, f"{time.strftime('%Y%m%d-%H%M%S')}_{a.tag}")
    src = a.source or subprocess.run(["pactl", "get-default-source"], text=True,
                                     capture_output=True, check=True).stdout.strip()
    sink = subprocess.run(["pactl", "get-default-sink"], text=True,
                          capture_output=True).stdout.strip()
    os.makedirs(run)
    wav = os.path.join(run, "audio.wav")
    started = time.strftime("%Y-%m-%dT%H:%M:%S")
    print(f"recording {a.duration:g} s from {src}: snap every 2-3 s", flush=True)
    p = subprocess.Popen(["pw-record", "-P", "{ node.dont-move=true }", "--target", src, "--rate", "48000",
                          "--channels", "1", "--format", "s16", wav])
    # EasyEffects moves recorders onto its own filtered output, whatever --target
    # says: its noise reduction removes the snaps. dont-move stops that; check it.
    time.sleep(1.0)
    links = subprocess.run(["pw-link", "-l"], text=True, capture_output=True).stdout
    got = {n.strip()[4:].rsplit(":", 1)[0] for port, n in
           zip(links.splitlines(), links.splitlines()[1:])
           if port.startswith("pw-record:input") and n.strip().startswith("|<-")}
    if got != {src}:
        p.kill()
        sys.exit(f"recording from {got or 'nothing'} instead of {src}: "
                 f"close EasyEffects and try again")
    try:
        p.wait(timeout=a.duration)
        sys.exit("pw-record stopped early")
    except subprocess.TimeoutExpired:
        p.send_signal(2)
        p.wait(timeout=5)
    with open(os.path.join(run, "meta.json"), "w") as fh:
        json.dump({"tag": a.tag, "started": started, "duration_s": a.duration,
                   "source": src, "default_sink": sink, "note": a.note,
                   "argv": sys.argv}, fh, indent=1)
    show(run)
    return run


def show(run):
    env, fs, peak = envelope(os.path.join(run, "audio.wav"))
    ev = echoes(env, fs)
    good = [d for _, d in ev if d is not None]
    print(f"{run}: peak {peak / 327.68:.0f} %, {len(ev)} snaps, {len(good)} echoes"
          + (f", median {st.median(good):.1f} ms ({min(good):.1f}…{max(good):.1f})"
             if good else ""))
    if ev and len(good) < 0.7 * len(ev) and "ctrl" not in run:
        print("  many snaps without an echo: play it louder or closer to the PC mic")
    if peak < 300:
        print("  almost silent: muted, or filtered?")
    with open(os.path.join(run, "snaps.csv"), "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["t_s", "delay_ms"])
        w.writerows([f"{t:.4f}", "" if d is None else f"{d:.2f}"] for t, d in ev)
    return ev, good


def analyse(a):
    rows, plots = [], []
    for run in a.runs:
        ev, good = show(run)
        tag = os.path.basename(os.path.normpath(run)).split("_", 1)[-1]
        r = [tag, len(ev), len(good)]
        if len(good) >= 4:
            q = st.quantiles(good, n=4)
            r += [f"{st.median(good):.1f}", f"{q[0]:.1f}…{q[2]:.1f}",
                  f"{min(good):.1f}…{max(good):.1f}"]
            plots.append((tag, good))
        else:
            r += ["-", "-", "-"]
        rows.append(r)
    table = md_table(["run", "snaps", "echoes", "median ms", "quartiles", "min…max"], rows)
    print("\n" + table)
    os.makedirs(a.out, exist_ok=True)
    with open(os.path.join(a.out, "latency.md"), "w") as fh:
        fh.write("# End-to-end voice latency (acoustic, mouth to ear)\n\n" + table + "\n")
    if plots:
        fig, ax = plt.subplots(figsize=(6.3, 0.5 * len(plots) + 1.2))
        for y, (tag, good) in enumerate(plots):
            ax.plot(good, [y] * len(good), "o", color=SERIES[0], alpha=0.45,
                    markersize=7, markeredgecolor=SURFACE)
            m = st.median(good)
            ax.plot([m, m], [y - 0.3, y + 0.3], color=INK2, linewidth=2)
            ax.annotate(f"{m:.0f} ms", (m, y - 0.32), ha="center", va="bottom",
                        fontsize=8, color=INK2)
        ax.set_yticks(range(len(plots)), [NAMES.get(t, t) for t, _ in plots])
        ax.set_ylim(len(plots) - 0.4, -0.75)
        ax.set_xlim(left=0)
        ax.set_xlabel("delay, ms (dots: snaps, line: median)")
        style_axis(ax)
        save(fig, a.out, "latency")
    print(f"wrote latency.md{' and latency.png/.svg' if plots else ''} to {a.out}/")


def main():
    ap = argparse.ArgumentParser(description="End-to-end voice latency by microphone")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("record")
    r.add_argument("--tag", required=True)
    r.add_argument("--duration", type=float, default=60.0)
    r.add_argument("--source", help="PipeWire source (default: the default source)")
    r.add_argument("--note", default="")
    r.add_argument("--root", default="runs")
    n = sub.add_parser("analyse")
    n.add_argument("runs", nargs="+")
    n.add_argument("--out", default="figures/latency")
    a = ap.parse_args()
    record(a) if a.cmd == "record" else analyse(a)


if __name__ == "__main__":
    main()
