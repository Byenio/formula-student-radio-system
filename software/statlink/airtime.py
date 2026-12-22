#!/usr/bin/env python3
"""
airtime.py -- time on air of the car's transmitter, GFSK vs FLRC.

    uv run python airtime.py         (writes figures/airtime/)

From the master's radio.airtime section (start of TX to TxDone, so ~0.2 ms above
the pure on-air time). The slave has no such section: pit voice isn't included.
GFSK: final matrix fa885d3, 240 s runs. FLRC: bench check db668cd0, 60 s runs.
Same steady window rule for both: 20 s after the start to 5 s before the end.
"""
import csv
import glob
import os
import sys

from plot_matrix import INK, INK2, SERIES, SURFACE, md_table, plt, save, style_axis

SCEN = [("s2_drvptt", "Driver voice"), ("s4_telem", "Telemetry")]
PHY = [("GFSK 1 Mb/s", "runs/20261030-*_master_{}"),
       ("FLRC 650 kb/s", "runs/20261222-*_master_flrc_{}")]


def airtime(pattern):
    """(mean ms per packet, % of time on air)"""
    run, = glob.glob(pattern)
    with open(os.path.join(run, "perf.csv")) as fh:
        rows = [r for r in csv.DictReader(fh)]
    t0, t1 = int(rows[0]["t_ms"]), int(rows[-1]["t_ms"])
    p = [r for r in rows if r["section"] == "radio.airtime"
         and t0 + 20000 <= int(r["t_ms"]) <= t1 - 5000]
    if not p:
        sys.exit(f"{run}: no radio.airtime")
    n = sum(int(r["count"]) for r in p)
    us = sum(float(r["mean_us"]) * int(r["count"]) for r in p)
    return us / n / 1000, 100 * us / 1e6 / (((t1 - 5000) - (t0 + 20000)) / 1000), n


data = {(p, s): airtime(pat.format(s)) for p, pat in PHY for s, _ in SCEN}
table = md_table(["scenario", "PHY", "packets", "ms per packet", "on air, %"],
                 [(lab.replace("\n", " "), p, data[p, s][2], f"{data[p, s][0]:.2f}",
                   f"{data[p, s][1]:.1f}") for s, lab in SCEN for p, _ in PHY])
os.makedirs("figures/airtime", exist_ok=True)
with open("figures/airtime/airtime.md", "w") as fh:
    fh.write("# Time on air, car transmitter\n\n" + table + "\n")
print(table)

fig, axes = plt.subplots(1, 2, figsize=(6.3, 2.9))
for ax, k, title, fmt in ((axes[0], 0, "Time on air per packet, ms", "{:.2f}"),
                          (axes[1], 1, "Share of time on air, %", "{:.1f}")):
    for i, (p, _) in enumerate(PHY):
        xs = [j + (i - 0.5) * 0.36 for j in range(len(SCEN))]
        ys = [data[p, s][k] for s, _ in SCEN]
        ax.bar(xs, ys, width=0.33, color=SERIES[i], edgecolor=SURFACE, label=p)
        for x, y in zip(xs, ys):
            ax.annotate(fmt.format(y), (x, y), xytext=(0, 2), textcoords="offset points",
                        ha="center", fontsize=8, color=INK)
    ax.set_xticks(range(len(SCEN)), [lab for _, lab in SCEN], color=INK2)
    ax.set_title(title, loc="left", color=INK, fontsize=10)
    style_axis(ax, xgrid=False)
axes[0].set_ylim(0, 2.2)
axes[1].set_ylim(0, 22)
fig.tight_layout(rect=(0, 0.07, 1, 1))
fig.legend(*axes[0].get_legend_handles_labels(), frameon=False, ncol=2, fontsize=8,
           labelcolor=INK2, loc="lower center")
save(fig, "figures/airtime", "airtime")
