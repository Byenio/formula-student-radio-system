#!/usr/bin/env python3
"""
sections.py -- timed sections on both boards, and where the master's CPU goes.

    uv run python sections.py        (writes figures/sections/)

Final matrix fa885d3 in runs/, all six scenarios, steady window (20 s after the
start to 5 s before the end). The CPU-per-task figure itself is cpu_master from
plot_matrix.py; this adds the sections and the share of the radio task that is
radio.send (blocking SPI upload + TX command).

A section is ELAPSED time: interrupts and higher-priority tasks that ran in
between are included. CPU per task is FreeRTOS run time, where an interrupt is
charged to the task it interrupted, mostly IDLE.

FLRC: 5af9162b, 240 s runs (runs_flrc/, DECISIONS R31), newer firmware than the matrix.
"""
import csv
import glob
import os
import sys
from collections import defaultdict

import matrix
from plot_matrix import (AXIS, INK, INK2, SCEN, SERIES, SURFACE, cpu, load,
                         md_table, plt, save, style_axis)

OUT = "figures/sections"
HZ = {"master": 170e6, "slave": 96e6}
ROWS = {
    "master": [("audio.wake", "ADC interrupt → audio task"),
               ("audio.decode", "µ-law decode + upsampling"),
               ("audio.encode", "FIR + µ-law encode"),
               ("audio.frame", "whole audio frame"),
               ("rs485.drain", "RS-485 parsing"),
               ("radio.send", "SPI upload + TX command"),
               ("radio.airtime", "TX start → TxDone (waiting)"),
               ("stats.self", "stats report")],
    "slave": [("usbx", "USB stack"),
              ("usblink", "USB frames"),
              ("relay", "radio relay"),
              ("loop", "whole main-loop pass"),
              ("radio.send", "SPI upload + TX command"),
              ("stats.self", "stats report")],
}


def sections(root):
    """{(board, section): dict(n, min, mean, max)} in us, all scenarios pooled."""
    acc = defaultdict(lambda: [0, 1 << 32, 0, 0])
    for run in sorted(glob.glob(os.path.join(root, "*"))):
        m = matrix.RUN_RE.search(os.path.basename(run))
        if not m:
            continue
        board = m.group(1)
        with open(os.path.join(run, "perf.csv")) as fh:
            rows = list(csv.DictReader(fh))
        ts = [int(r["t_ms"]) for r in rows]
        lo = min(ts) + matrix.STEADY_START * 1000
        hi = max(ts) - matrix.TAIL * 1000
        for r, t in zip(rows, ts):
            n = int(r["count"])
            if not n or not lo <= t <= hi:
                continue
            a = acc[board, r["section"]]
            a[0] += n
            a[1] = min(a[1], int(r["min_cycles"]))
            a[2] += int(r["sum_cycles"])
            a[3] = max(a[3], int(r["max_cycles"]))
    if not acc:
        sys.exit(f"no matrix runs under {root}")
    return {k: dict(n=a[0], min=a[1] * 1e6 / HZ[k[0]],
                    mean=a[2] / a[0] * 1e6 / HZ[k[0]],
                    max=a[3] * 1e6 / HZ[k[0]]) for k, a in acc.items()}


def num(us):
    return f"{us:.0f}" if us >= 100 else f"{us:.1f}"


def figure(sec):
    n = [len(ROWS[b]) for b in ROWS]
    fig, axes = plt.subplots(2, 1, figsize=(6.3, 0.34 * sum(n) + 1.7),
                             sharex=True, gridspec_kw=dict(height_ratios=n))
    for ax, (board, rows) in zip(axes, ROWS.items()):
        for y, (s, _) in enumerate(rows):
            v = sec[board, s]
            ax.plot([v["min"], v["max"]], [y, y], color=AXIS, linewidth=2,
                    zorder=2, solid_capstyle="round")
            ax.plot(v["mean"], y, "o", color=SERIES[0], markersize=7, zorder=3,
                    markeredgecolor=SURFACE, markeredgewidth=1)
            ax.plot(v["max"], y, "|", color=SERIES[1], markersize=12, zorder=4,
                    markeredgewidth=2.5)
            ax.annotate(num(v["max"]), (v["max"], y), xytext=(7, 0),
                        textcoords="offset points", va="center", fontsize=8,
                        color=INK)
        ax.set_yticks(range(len(rows)), [lab for _, lab in rows])
        ax.set_ylim(len(rows) - 0.4, -0.6)
        ax.set_xscale("log")
        ax.set_xlim(0.5, 25000)
        ax.axvline(10000, color=INK2, linewidth=1, linestyle=(0, (4, 3)))
        ax.set_title({"master": "Master, 170 MHz", "slave": "Slave, 96 MHz"}[board],
                     loc="left", color=INK, fontsize=10)
        style_axis(ax)
        ax.tick_params(which="minor", length=0)
    axes[0].text(9000, -0.35, "10 ms audio frame", ha="right", va="center",
                 fontsize=8, color=INK2)
    axes[1].set_xticks([1, 10, 100, 1000, 10000],
                       ["1 µs", "10 µs", "100 µs", "1 ms", "10 ms"])
    fig.tight_layout(rect=(0, 0.045, 1, 1))
    fig.legend(axes[0].lines[1:3], ["mean", "longest (value shown, µs)"],
               frameon=False, ncol=2,
               fontsize=8, labelcolor=INK2, loc="lower center")
    save(fig, OUT, "sections")


def flrc_cpu():
    """{scenario: (radio %, total %)} from the FLRC half of the matrix."""
    out = {}
    for run in sorted(glob.glob("runs_flrc/*_master_s*")):
        s = os.path.basename(run).split("_master_")[1][:2]
        with open(os.path.join(run, "tasks.csv")) as fh:
            rows = list(csv.DictReader(fh))
        ts = [int(r["t_ms"]) for r in rows]
        lo, hi = min(ts) + matrix.STEADY_START * 1000, max(ts) - matrix.TAIL * 1000
        by = defaultdict(list)
        for r, t in zip(rows, ts):
            if lo <= t <= hi:
                by[r["task"]].append(float(r["cpu_pct"]))
        mean = {k: sum(v) / len(v) for k, v in by.items()}
        out[s] = (mean["e28Task"], 100 - mean["IDLE"])
    return out


def main():
    os.makedirs(OUT, exist_ok=True)
    sec = sections("runs")
    figure(sec)

    t1 = md_table(["board", "section", "what", "runs", "min µs", "mean µs", "max µs"],
                  [(b, s, lab, v["n"], num(v["min"]), num(v["mean"]), num(v["max"]))
                   for b, rows in ROWS.items() for s, lab in rows
                   for v in [sec[b, s]]])

    d = load("runs")
    c, f = cpu(d), flrc_cpu()
    send = {p["scenario"]: p for p in d["perf"]
            if p["board"] == "master" and p["section"] == "radio.send"}
    rows = []
    for s, lab in SCEN.items():
        radio, total = c[s]["e28Task"], c[s]["total"]
        up = float(send[s]["util_pct"]) if s in send else 0.0
        fr = f.get(s)
        rows.append((lab, f"{total:.1f}", f"{radio:.2f}", f"{up:.2f}",
                     f"{100 * up / radio:.0f} %" if up else "-",
                     f"{fr[1]:.1f}" if fr else "-", f"{fr[0]:.2f}" if fr else "-"))
    t2 = md_table(["scenario", "CPU %", "radio task %", "radio.send %",
                   "send / radio task", "FLRC CPU %", "FLRC radio task %"], rows)

    with open(f"{OUT}/sections.md", "w") as fh:
        fh.write("# Timed sections and master CPU\n\nMatrix fa885d3, six scenarios "
                 "pooled, steady window. Elapsed time, preemption included.\n\n"
                 + t1 + "\n\n## Master CPU and the SPI upload\n\nGFSK: fa885d3, "
                 "240 s runs. FLRC: 5af9162b, 240 s runs.\n\n" + t2 + "\n")
    print(t1, "\n\n", t2, sep="")


if __name__ == "__main__":
    main()
