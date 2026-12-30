#!/usr/bin/env python3
"""
walk_results.py -- the distance walk of 2026-12-30, no arguments (R36, R37)

    uv run python walk_results.py

field.py expects a clear view and no loss close by; this walk had a hill, fences
and about 2 % loss even at 5 m, so an edge distance or a path loss fit would mean
nothing. What the walk can answer is which modulation loses less at the same
spot, so everything here is GFSK next to FLRC.

loss:   packets lost at every point, low and high antennas.
level:  the same loss against the received level.
stall:  one of the GFSK runs in which the slave heard nothing for 2 s.

Loss = 1 - received / sent; the master sends 100 voice packets/s. The slave's
clock drifts with temperature, so it is fitted to the laptop's for each run.
Ranges: 95 %, by resampling 1 s pieces (losses come in bursts).
Stall: no radio interrupt for 1.9 s or more, or until the run ended.
"""
import csv
import glob
import os
import random
import re
import statistics as st

import matplotlib.pyplot as plt

import plot_matrix as pm

OUT = os.path.join("figures", "walk")
SWAPPED = {"20261230-153715": "high", "20261230-153859": "low"}     # wrong flag, see runs_walk_low/notes.txt
COL = {"gfsk": pm.SERIES[0], "flrc": pm.SERIES[1]}
MARK = {"gfsk": "o", "flrc": "s"}
NAME = {"gfsk": "GFSK 1 Mb/s", "flrc": "FLRC 650 kb/s"}
HEIGHT = {"low": "Antennas about 10 cm above the ground", "high": "Antennas about 50 cm above the ground"}
STALL_S = 1.9


def slope(x, y):
    mx, my = st.mean(x), st.mean(y)
    return sum((a - mx) * (b - my) for a, b in zip(x, y)) / sum((a - mx) ** 2 for a in x)


def load(f):
    run = f.split(os.sep)[-2]
    phy, metres, var = re.search(r"_C_(gfsk|flrc)_d(\d+)(?:_(.+))?$", run).groups()
    rows = sorted(csv.DictReader(open(f)), key=lambda r: int(r["t_ms"]))
    clock = slope([float(r["host_time"]) for r in rows], [int(r["t_ms"]) / 1000 for r in rows])
    t0 = int(rows[0]["t_ms"])
    t = [(int(r["t_ms"]) - t0) / 1000 / clock for r in rows]
    irq = [int(r["radio.dio1"]) for r in rows]
    if {r["radio.phy"] for r in rows} != {{"gfsk": "0", "flrc": "3"}[phy]} or {r["radio.tx_power"] for r in rows} != {"-18"}:
        raise SystemExit(f"{run}: PHY or TX power isn't what the tag says")
    stall, i = [], 0
    while i < len(rows) - 1:
        j = i
        while j < len(rows) - 1 and irq[j + 1] == irq[i]:
            j += 1
        if t[j] - t[i] >= STALL_S - 0.02 or (j == len(rows) - 1 and t[j] - t[i] >= 1.5):
            stall.append((t[i], t[j]))
        i = max(j, i + 1)
    k = next(k for k, x in enumerate(t) if x >= 3)          # stalls are looked for from the start, loss counts from 3 s
    rows, t = rows[k:], t[k:]
    rx, bad, level = ([int(r["radio." + x]) for r in rows] for x in ("rx", "crc_err", "rssi"))
    sent, got = 100 * (t[-1] - t[0]), rx[-1] - rx[0]
    piece = [1 - (rx[k + 10] - rx[k]) / (100 * (t[k + 10] - t[k])) for k in range(0, len(rx) - 10, 10)]
    rnd = random.Random(1)
    boot = sorted(st.mean(rnd.choices(piece, k=len(piece))) for _ in range(4000))
    return dict(run=run, height=SWAPPED.get(run[:15], "low" if "walk_low" in f else "high"), phy=phy, d=int(metres),
                var=var or "", loss=100 * (1 - got / sent), lo=100 * boot[100], hi=100 * boot[3899],
                bad=100 * (bad[-1] - bad[0]) / sent, stall=stall,
                loss2=100 * (1 - got / (sent - 100 * sum(b - max(a, t[0]) for a, b in stall))),
                rssi=st.median(v for a, b, v in zip(rx, rx[1:], level[1:]) if b > a), t=t, rx=rx, crc=bad)


def fig_loss(runs):
    fig, axes = plt.subplots(2, 1, figsize=(7.2, 6.0), layout="constrained", sharex=True, sharey=True)
    for ax, h in zip(axes, HEIGHT):
        for x0, x1, text in ((0, 37, "clear"), (37, 100, "small hill"), (140, 220, "hill and fences")):
            if text != "clear":
                ax.axvspan(x0, x1, color=pm.GRID, alpha=0.45, linewidth=0, zorder=0)
            ax.text((x0 + x1) / 2, 103, text, ha="center", va="bottom", fontsize=7.5, color=pm.INK2)
        for p in NAME:
            q = [r for r in runs if r["height"] == h and r["phy"] == p]
            route = sorted((r["d"], st.mean(x["loss"] for x in q if x["d"] == r["d"])) for r in q if r["var"] != "sight")
            ax.plot([x for x, _ in route], [y for _, y in route], color=COL[p], linewidth=2, zorder=2)
            for r in q:
                sight = r["var"] == "sight"
                ax.errorbar(r["d"], r["loss"], yerr=[[max(0, r["loss"] - r["lo"])], [max(0, r["hi"] - r["loss"])]],
                            color=COL[p], elinewidth=1, marker=MARK[p], markersize=7, markeredgewidth=1.4,
                            markerfacecolor=pm.SURFACE if sight else COL[p], markeredgecolor=COL[p] if sight else pm.SURFACE,
                            zorder=3, clip_on=False)
        ax.set_title(HEIGHT[h], loc="left", color=pm.INK, fontsize=10, pad=14)
        ax.set_ylim(0, 102)
        ax.set_ylabel("packets lost (%)", fontsize=8)
        pm.style_axis(ax, xgrid=False)
        ax.grid(axis="y", color=pm.GRID, linewidth=0.6)
    axes[1].set_xlim(0, 220)
    axes[1].set_xticks([5, 25, 50, 80, 120, 150, 180, 210])
    axes[1].set_xlabel("distance (m)", fontsize=8)
    hand = [plt.Line2D([], [], color=COL[p], marker=MARK[p], markersize=7, linewidth=2, label=NAME[p]) for p in NAME]
    hand.append(plt.Line2D([], [], color=pm.INK2, marker="o", markersize=7, markerfacecolor=pm.SURFACE, linewidth=0,
                           label="another spot, with a (nearly) clear view"))
    fig.legend(handles=hand, loc="outside lower center", ncol=3, frameon=False, fontsize=8, labelcolor=pm.INK2)
    pm.save(fig, OUT, "loss")


def fig_level(runs):
    fig, ax = plt.subplots(figsize=(7.2, 3.6), layout="constrained")
    for p in NAME:
        q = [r for r in runs if r["phy"] == p]
        ax.scatter([r["rssi"] for r in q], [r["loss"] for r in q], s=48, color=COL[p], marker=MARK[p],
                   edgecolor=pm.SURFACE, linewidth=1, label=NAME[p], zorder=3, clip_on=False)
    pm.style_axis(ax, xgrid=False)
    ax.grid(axis="y", color=pm.GRID, linewidth=0.6)
    ax.set_xlim(-30, -94)
    ax.set_ylim(0, 102)
    ax.set_ylabel("packets lost (%)", fontsize=8)
    ax.set_xlabel("median level of the packets that arrived (dBm), weaker to the right", fontsize=8)
    fig.legend(*ax.get_legend_handles_labels(), loc="outside lower center", ncol=2, frameon=False, fontsize=8,
               labelcolor=pm.INK2)
    pm.save(fig, OUT, "level")


def fig_stall(runs):
    r = next(x for x in runs if x["phy"] == "gfsk" and x["d"] == 80 and x["height"] == "high")
    mid = [(a + b) / 2 for a, b in zip(r["t"], r["t"][1:])]
    fig, ax = plt.subplots(figsize=(7.2, 2.8), layout="constrained")
    ax.bar(mid, [b - a for a, b in zip(r["rx"], r["rx"][1:])], width=0.08, color=COL["gfsk"], label="received")
    ax.bar(mid, [b - a for a, b in zip(r["crc"], r["crc"][1:])], bottom=[b - a for a, b in zip(r["rx"], r["rx"][1:])],
           width=0.08, color=pm.SERIES[3], label="arrived damaged")
    a, b = r["stall"][0]
    ax.annotate(f"{b - a:.1f} s: nothing,\nnot even a\ndamaged packet", ((a + b) / 2, 5), ha="center", fontsize=8, color=pm.INK)
    ax.set_xlim(a - 3.6, b + 3.6)
    ax.set_ylim(0, 11)
    ax.set_title("GFSK, 80 m, packets in every 0.1 s (10 are sent)", loc="left", color=pm.INK, fontsize=10)
    ax.set_xlabel("time in the run (s)", fontsize=8)
    pm.style_axis(ax, xgrid=False)
    fig.legend(*ax.get_legend_handles_labels(), loc="outside lower center", ncol=2, frameon=False, fontsize=8,
               labelcolor=pm.INK2)
    pm.save(fig, OUT, "stall")


def main():
    os.makedirs(OUT, exist_ok=True)
    runs = [load(f) for f in sorted(glob.glob("runs_walk_*/*/samples*.csv"), key=lambda p: p.split(os.sep)[-2])]
    fig_loss(runs)
    fig_level(runs)
    fig_stall(runs)
    pairs, wins, wins2 = [], [], []
    for h in HEIGHT:
        for d in sorted({r["d"] for r in runs}):
            g, f = ([r for r in runs if (r["height"], r["d"], r["phy"]) == (h, d, p)] for p in NAME)
            m = lambda q, k: st.mean(r[k] for r in q)
            pairs.append((h, d, f"{m(g, 'loss'):.1f}", f"{m(g, 'loss2'):.1f}", f"{m(f, 'loss'):.1f}", f"{m(g, 'rssi'):.0f}", f"{m(f, 'rssi'):.0f}"))
            if d >= 50:
                wins.append(m(f, "loss") < m(g, "loss"))
                wins2.append(m(f, "loss") < m(g, "loss2"))
    with open(os.path.join(OUT, "walk.md"), "w") as o:
        o.write("# Distance walk, 2026-12-30\n\nRuns of one point averaged; GFSK 210 m with the swapped folders corrected.\n\n")
        o.write(pm.md_table(["antennas", "m", "GFSK loss %", "without stalls", "FLRC loss %", "GFSK dBm", "FLRC dBm"], pairs))
        o.write(f"\n\nFrom 50 m: FLRC lost less at {sum(wins)} of {len(wins)} points, {sum(wins2)} of {len(wins2)} with the GFSK stalls taken out.\n\n## Runs\n\n")
        o.write(pm.md_table(["run", "antennas", "loss %", "95 %", "arrived damaged %", "level dBm", "stall"],
                            [(r["run"], r["height"], f"{r['loss']:.2f}", f"{r['lo']:.1f} to {r['hi']:.1f}", f"{r['bad']:.2f}",
                              f"{r['rssi']:.0f}", ", ".join(f"{b - a:.1f} s at {a:.1f} s" for a, b in r["stall"]) or "-") for r in runs]) + "\n")
    print(open(os.path.join(OUT, "walk.md")).read())


if __name__ == "__main__":
    main()
