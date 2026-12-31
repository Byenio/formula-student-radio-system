#!/usr/bin/env python3
"""
air_timeline.py -- why pit voice and telemetry collided in S6, and why pacing
fixed it. A model, checked against measured delivery.

    uv run python air_timeline.py    (writes figures/air_timeline/)

Steps both boards' main loops through time as the code does it:
  car  telemetry first, then listen. The radio task wakes only on a radio
       interrupt or after 20 ms: RS-485 does not wake it. So while pit voice
       arrives, telemetry leaves right after a received frame.
  pit  sends a queued voice frame whenever it isn't transmitting; paced
       firmware also waits 9 ms (1 ms ticks) between downlink starts.
A packet arrives only if the other radio listened for its whole duration.

Measured durations (ms): SPI uploads and TX start -> TxDone from perf.csv of the
fa885d3 matrix; reading a voice packet from the radio task's CPU share in S3
(8.47 % at 100 packets/s). The pit's airtime is not measured: the car's value
for the same 84 B packet is used.
Estimates: REARM (~22 SPI bytes at the measured byte rate), the PC delivering
voice in pairs every 20 ms, and the jitter. sensitivity() varies them.

S5 is not drawn: the car is the only transmitter there, nothing can collide.
"""
import os
import random

import matrix
from plot_matrix import (INK, INK2, MUTED, SERIES, SURFACE, md_table, plt, save,
                         style_axis, tight)

OUT = "figures/air_timeline"
UP_VOICE, AIR_VOICE = 0.686, 0.980
UP_TELEM, AIR_TELEM = 0.741, 0.796
READ = 0.847
REARM = 0.15
TELEM_PERIOD = 1000 / 50.267        # measured rs485.frames
CHUNK, FRAMES = 20.0, 2             # PC: two 10 ms frames every 20 ms
JITTER = 1.0                        # +- ms on each chunk and telemetry frame
GAP = 9
DT = 0.01
CASES = [("original", dict(limit=True, paced=False), "datasets/original"),
         ("length fix", dict(limit=False, paced=False), "datasets/length_fix"),
         ("paced", dict(limit=False, paced=True), "runs")]


def arrivals(period, n, seconds, jitter, rng, phase):
    out, k = [], 0
    while phase + k * period < seconds * 1000:
        out += [phase + k * period + rng.uniform(-jitter, jitter)] * n
        k += 1
    return sorted(out)


def simulate(limit, paced, seconds=60, seed=1, rearm=REARM, jitter=JITTER,
             chunk=CHUNK, frames=FRAMES):
    """List of packets (who, tx start, tx end, received). limit = the original
    firmware's receive-length limit: the car never sees a voice packet."""
    rng = random.Random(seed)
    voice = arrivals(chunk, frames, seconds, jitter, rng, 5.0)
    telem = arrivals(TELEM_PERIOD, 1, seconds, jitter, rng, rng.uniform(5, 25))
    vi = ti = 0
    log = []
    # each radio: phase, when it ends, listening since (None = not listening)
    car = dict(phase="wait", end=20.0, on=0.0, tx=0.0, irq=False)
    pit = dict(phase="idle", end=0.0, on=0.0, tx=0.0, last=-1000)
    for step in range(int(seconds * 1000 / DT)):
        t = step * DT
        # --- pit
        if pit["phase"] == "idle":
            if vi < len(voice) and voice[vi] <= t and not (
                    paced and int(t) - pit["last"] < GAP):
                vi += 1
                pit.update(phase="upload", end=t + UP_VOICE, on=None, last=int(t))
        elif t >= pit["end"]:
            if pit["phase"] == "upload":
                pit.update(phase="tx", tx=t, end=t + AIR_VOICE)
            elif pit["phase"] == "tx":
                ok = not limit and car["on"] is not None and car["on"] <= pit["tx"]
                car["irq"] |= ok
                log.append(("pit", pit["tx"], t, ok))
                pit.update(phase="rearm", end=t + rearm)
            else:
                pit.update(phase="idle", on=t)
        # --- car
        ready = False
        if car["phase"] == "wait":
            if car["irq"]:
                car.update(phase="read", end=t + READ, irq=False)
            else:
                ready = t >= car["end"]
        elif t >= car["end"]:
            if car["phase"] == "upload":
                car.update(phase="tx", tx=t, end=t + AIR_TELEM)
            elif car["phase"] == "tx":
                ok = pit["on"] is not None and pit["on"] <= car["tx"]
                log.append(("car", car["tx"], t, ok))
                car.update(phase="rearm", end=t + rearm)
            else:
                ready = True
        if ready:                             # top of the car's loop
            if car["phase"] == "rearm":
                car["on"] = t
            if ti < len(telem) and telem[ti] <= t:
                while ti < len(telem) and telem[ti] <= t:
                    ti += 1                   # all waiting go in one packet
                car.update(phase="upload", end=t + UP_TELEM, on=None, irq=False)
            else:
                car.update(phase="wait", end=int(t) + 20)
    return log


def delivered(log):
    out = []
    for who in ("car", "pit"):
        p = [x[3] for x in log if x[0] == who]
        out.append(100 * sum(p) / len(p))
    return out


def measured(root):
    rate = {(r["board"], r["field"]): r["median"] for r in matrix.summarise(root)[0]
            if r["scenario"] == "s6"}
    up = 100 * rate["slave", "radio.rx"] / rate["master", "radio.tx"]
    down = 100 * rate["master", "radio.rx"] / rate["slave", "radio.tx"]
    return min(up, 100), min(down, 100)


def sensitivity():
    """Lowest and highest delivery per case over the estimated inputs."""
    var = [dict(rearm=r, jitter=j, seed=s) for r in (0.05, 0.15, 0.30)
           for j in (0.0, 1.0, 3.0) for s in (1, 2)]
    out = {}
    for name, fw, _ in CASES:
        d = [delivered(simulate(**fw, seconds=20, **v)) for v in var]
        out[name] = [(min(x[i] for x in d), max(x[i] for x in d)) for i in (0, 1)]
    return out


def figure(logs):
    fig, axes = plt.subplots(2, 1, figsize=(6.3, 3.9), sharex=True)
    titles = {"length fix": "Before pacing: the second voice frame and the telemetry "
                            "packet overlap",
              "paced": "Paced: telemetry fits between two voice frames"}
    for ax, name in zip(axes, titles):
        log = logs[name]
        # start the axis just before the first frame of a voice pair
        first = [a for w, a, _, _ in log if w == "pit" and a > 1000]
        t0 = next(a for a, b in zip(first[1:], first) if a - b > 9) - 1.7
        for who, a, b, ok in log:
            if not -1 < a - t0 < 50:
                continue
            y, c = (1, SERIES[0]) if who == "pit" else (0, SERIES[1])
            ax.barh(y, b - a, left=a - t0, height=0.5, zorder=3, linewidth=1.2,
                    color=c if ok else SURFACE, edgecolor=c)
            if not ok:
                ax.text((a + b) / 2 - t0, y + 0.31, "lost", ha="center", va="bottom",
                        fontsize=7, color=INK2)
        ax.set_yticks([1, 0], ["Pit: voice", "Car: telemetry"])
        ax.set_ylim(-0.5, 1.75)
        ax.set_xlim(0, 50)
        ax.set_title(titles[name], loc="left", color=INK, fontsize=9)
        style_axis(ax)
    axes[-1].set_xlabel("time, ms (model from measured durations)")
    tight(fig, rect=(0, 0.06, 1, 1))
    fig.legend([plt.Rectangle((0, 0), 1, 1, facecolor=f, edgecolor=MUTED)
                for f in (MUTED, SURFACE)], ["received", "lost"], frameon=False,
               ncol=2, fontsize=8, labelcolor=INK2, loc="lower center")
    save(fig, OUT, "air_timeline")


def main():
    os.makedirs(OUT, exist_ok=True)
    logs = {n: simulate(**fw) for n, fw, _ in CASES}
    sens = sensitivity()
    rows = []
    for name, _, root in CASES:
        mod, meas = delivered(logs[name]), measured(root)
        for i, d in enumerate(("telemetry, car → pit", "voice, pit → car")):
            lo, hi = sens[name][i]
            rows.append((name, d, f"{meas[i]:.0f} %", f"{mod[i]:.0f} %",
                         f"{lo:.0f}–{hi:.0f} %"))
    table = md_table(["firmware", "flow", "measured", "model",
                      "model, estimates varied"], rows)
    with open(f"{OUT}/air_timeline.md", "w") as fh:
        fh.write("# S6 on the air: model vs measured delivery\n\n" + table + "\n")
    print(table)
    figure(logs)


if __name__ == "__main__":
    main()
