#!/usr/bin/env python3
"""
session_loss.py -- the runs of 2026-12-30, slave only, no arguments (R34, R35)

    uv run python session_loss.py

spi:      slave radio SPI 1.5 against 6 MHz on GFSK (runs_1e_gfsk, builds in
          turn). Each dot is 10 s of a run: packets that arrived damaged on x,
          packets lost on y. Damaged packets show how strong the interference
          was, so the builds can be compared at the same noise.
session:  loss of every 90 s run with the 6 MHz slave over the session, GFSK
          and FLRC (runs_1e_gfsk, runs_phy_ab). It shows how far the loss moves
          with the interference; it does not rank the two (R35).

Loss = 1 - received / sent. The slave was logged alone, so "sent" is the
master's rate from the matrix of 2026-12-29 (R31), and the slave's clock is
corrected by 0.39 % (R32). Good to about 0.2 points per run.
"""
import csv
import glob
import json
import os
import re
import statistics

import matplotlib.pyplot as plt

import plot_matrix as pm

OUT = os.path.join("figures", "session_loss")
SENT = {"s5": 150.26, "s6": 50.25}          # packets/s in PC time, R31
CLOCK = 1.0039                              # slave seconds per PC second, R32
NAME = {"s5": "Telemetry + driver voice (S5)", "s6": "Telemetry, pit speaking (S6)"}
OLD, NEW = "5af9162b", "a817329d"
PIECE = 10                                  # s


def loss(rows, scen):
    a, b = rows[0], rows[-1]
    t = (int(b["t_ms"]) - int(a["t_ms"])) / 1000 / CLOCK
    n = int(b["radio.rx"]) - int(a["radio.rx"])
    return 100 * (1 - n / t / SENT[scen]), int(b["radio.crc_err"]) - int(a["radio.crc_err"])


def load(root):
    out = []
    for run in sorted(glob.glob(os.path.join(root, "*_slave_s*"))):
        scen = re.search(r"_slave_(s\d)", run).group(1)
        build = json.load(open(os.path.join(run, "meta.json")))["schemas"][0]["build"][:8]
        rows = sorted(csv.DictReader(open(glob.glob(os.path.join(run, "samples*.csv"))[0])),
                      key=lambda r: int(r["t_ms"]))
        t0 = int(rows[0]["t_ms"])
        parts = []
        for k in range(0, 90, PIECE):
            w = [r for r in rows if k * 1000 <= int(r["t_ms"]) - t0 <= (k + PIECE) * 1000]
            if int(w[-1]["t_ms"]) - int(w[0]["t_ms"]) > 900 * PIECE:
                parts.append(loss(w, scen))
        total, bad = loss(rows, scen)
        hh, mm, ss = (int(os.path.basename(run)[k:k + 2]) for k in (9, 11, 13))
        out.append(dict(run=os.path.basename(run), scen=scen, build=build, total=total, bad=bad, parts=parts,
                        phy={"0": "GFSK", "3": "FLRC"}[rows[-1]["radio.phy"]], minute=60 * hh + mm + ss / 60))
    return out


def fig_spi(runs):
    fig, axes = plt.subplots(1, 2, figsize=(7.2, 3.3), layout="constrained", sharey=True)
    for ax, scen in zip(axes, ("s5", "s6")):
        for build, lab, col in ((OLD, "slave SPI 1.5 MHz (before)", pm.SERIES[1]), (NEW, "slave SPI 6 MHz (after)", pm.SERIES[0])):
            p = [q for r in runs if r["scen"] == scen and r["build"] == build for q in r["parts"]]
            ax.scatter([x for _, x in p], [max(0, y) for y, _ in p], s=38, color=col, edgecolor=pm.SURFACE,
                       linewidth=1, marker="s" if build == OLD else "o", label=lab, zorder=3)
        ax.set_title(NAME[scen], loc="left", color=pm.INK, fontsize=10)
        ax.set_xlabel("damaged packets in 10 s", fontsize=8)
        pm.style_axis(ax, xgrid=False)
        ax.grid(axis="y", color=pm.GRID, linewidth=0.6)
        ax.xaxis.set_major_locator(plt.MaxNLocator(integer=True))
    top = max(y for r in runs for y, _ in r["parts"])
    axes[0].set_ylim(0, 1.08 * top)                  # shared, so set it once both panels are drawn
    for ax in axes:
        ax.set_xlim(-0.6, 1.05 * max(x for r in runs for _, x in r["parts"]))
    axes[0].set_ylabel("packets lost in 10 s (%)", fontsize=8)
    fig.legend(*axes[0].get_legend_handles_labels(), loc="outside lower center", ncol=2, frameon=False,
               fontsize=8, labelcolor=pm.INK2)
    pm.save(fig, OUT, "spi")


def fig_session(runs):
    fig, ax = plt.subplots(figsize=(7.2, 3.1), layout="constrained")
    for phy, col in (("GFSK", pm.SERIES[0]), ("FLRC", pm.SERIES[1])):
        for scen, mark in (("s5", "o"), ("s6", "s")):
            p = [r for r in runs if r["phy"] == phy and r["scen"] == scen]
            ax.scatter([r["minute"] for r in p], [r["total"] for r in p], s=48, color=col, marker=mark,
                       edgecolor=pm.SURFACE, linewidth=1, label=f"{phy}, {scen.upper()}", zorder=3)
            for r in p:
                ax.annotate(f"{r['total']:.1f}", (r["minute"], r["total"]), xytext=(0, 6),
                            textcoords="offset points", ha="center", fontsize=7, color=pm.INK)
    ticks = range(11 * 60 + 25, 12 * 60 + 11, 5)
    ax.set_xticks(list(ticks), [f"{t // 60}:{t % 60:02d}" for t in ticks])
    pm.style_axis(ax, xgrid=False)
    ax.grid(axis="y", color=pm.GRID, linewidth=0.6)
    ax.set_ylim(0, 4.6)
    ax.set_title("Packets lost per 90 s run, same slave firmware (%)", loc="left", color=pm.INK, fontsize=10)
    ax.set_xlabel("2026-12-30", fontsize=8)
    fig.legend(*ax.get_legend_handles_labels(), loc="outside lower center", ncol=4, frameon=False,
               fontsize=8, labelcolor=pm.INK2)
    pm.save(fig, OUT, "session")


def main():
    os.makedirs(OUT, exist_ok=True)
    spi, phy = load("runs_1e_gfsk"), load("runs_phy_ab")
    fig_spi(spi)
    fig_session([r for r in spi if r["build"] == NEW] + phy)
    quiet = []
    for scen in ("s5", "s6"):
        for build, lab in ((OLD, "1.5 MHz"), (NEW, "6 MHz")):
            q = [y for r in spi if r["scen"] == scen and r["build"] == build for y, x in r["parts"] if x <= 1]
            quiet.append((NAME[scen], lab, len(q), *((f"{statistics.median(q):.2f}", f"{min(q):.2f} to {max(q):.2f}") if q else ("-", "-"))))
    with open(os.path.join(OUT, "session_loss.md"), "w") as f:
        f.write("# Loss on 2026-12-30: slave SPI clock, and GFSK / FLRC in one session\n\n"
                "Slave only, 90 s per run. Loss against the master's rate in R31, about 0.2 points per run.\n"
                "The GFSK and FLRC rows don't rank the PHYs: the interference changed during the session (R35).\n\n"
                "## Runs\n\n")
        f.write(pm.md_table(["run", "slave", "SPI", "PHY", "loss %", "damaged packets"],
                            [(r["run"], r["build"], "1.5 MHz" if r["build"] == OLD else "6 MHz", r["phy"],
                              f"{r['total']:.2f}", r["bad"]) for r in spi + phy]))
        f.write("\n\n## Slave SPI at low interference: 10 s pieces with at most one damaged packet (GFSK)\n\n")
        f.write(pm.md_table(["scenario", "SPI", "pieces", "median loss %", "range"], quiet) + "\n")
    print(open(os.path.join(OUT, "session_loss.md")).read())


if __name__ == "__main__":
    main()
