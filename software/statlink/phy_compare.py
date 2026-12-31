#!/usr/bin/env python3
"""
phy_compare.py -- GFSK vs FLRC from the two halves of the matrix.

    uv run python phy_compare.py                 (runs_gfsk/ and runs_flrc/)

Writes figures/phy_compare/phy_compare.png/.svg/.md:
    left   packets lost on the air per direction and scenario (%)
    right  share of time the master is on the air (%)

plot_matrix.py uses per-second medians and whole percents, which hide losses
of about 1 %. Here everything is counted over the whole steady window (last
minus first sample).

Method notes:
  * Rates are per second of PC time, not board time. The slave runs on its
    internal oscillator, which is 0.39 % fast (every run since October 2026),
    so its own t_ms makes 100 packets/s look like 99.6 and fakes a loss.
  * The two boards were logged one after the other, so loss = 1 - received/s
    over sent/s, from two different runs. Differences of ~0.1-0.2 points mean
    nothing, and small negative losses are drawn as 0. seq gaps (master, voice
    only) are counted within one run and check the pit voice losses.
  * The GFSK half was recorded before the FLRC half, in a room with changing
    interference. That is part of the difference and can't be separated.
  * A scenario recorded twice uses the last run. LATE: runs where PTT was keyed
    late, with their own window start (see notes.txt in the run folders).
"""
import csv
import os

import plot_matrix as pm
import matrix
import matplotlib.pyplot as plt

SETS = [("GFSK 1 Mb/s", "runs_gfsk"), ("FLRC 650 kb/s", "runs_flrc")]
LATE = {("runs_gfsk", "master", "s3"): 40.0, ("runs_gfsk", "master", "s5"): 45.0}
OUT = os.path.join("figures", "phy_compare")
FLOWS = [  # label, scenario, sender, receiver
    ("S2 driver voice", "s2", "master", "slave"),
    ("S3 pit voice", "s3", "slave", "master"),
    ("S4 telemetry", "s4", "master", "slave"),
    ("S5 telemetry + driver voice", "s5", "master", "slave"),
    ("S6 pit voice", "s6", "slave", "master"),
    ("S6 telemetry", "s6", "master", "slave"),
]


def clock_ratio(rows):
    """Board seconds per PC second, from a straight-line fit over the run."""
    x = [float(r["host_time"]) for r in rows]
    y = [int(r["t_ms"]) / 1000.0 for r in rows]
    mx, my = sum(x) / len(x), sum(y) / len(y)
    return (sum((a - mx) * (b - my) for a, b in zip(x, y))
            / sum((a - mx) ** 2 for a in x))


def load(root):
    out = {}
    for name in sorted(os.listdir(root)):
        m = matrix.RUN_RE.search(name)
        if not m:
            continue
        board, scen, _ = m.groups()
        run = os.path.join(root, name)
        rows = matrix.load_samples(run)
        t0, t1 = int(rows[0]["t_ms"]), int(rows[-1]["t_ms"])
        lo = t0 + 1000 * LATE.get((root, board, scen), matrix.STEADY_START)
        hi = t1 - 1000 * matrix.TAIL
        w = [r for r in rows if lo <= int(r["t_ms"]) <= hi]
        a, b = w[0], w[-1]
        dt = (int(b["t_ms"]) - int(a["t_ms"])) / 1000.0 / clock_ratio(rows)
        d = {k: int(b[k]) - int(a[k]) for k in
             ("radio.tx", "radio.rx", "radio.crc_err", "radio.tx_timeouts",
              "radio.seq_gaps")}
        n = cyc = win = 0
        for p in csv.DictReader(open(os.path.join(run, "perf.csv"))):
            if p["section"] == "radio.airtime" and lo <= int(p["t_ms"]) <= hi:
                n += int(p["count"])
                cyc += int(p["sum_cycles"])
                win += int(p["window_cycles"])
        cpu = None
        if board == "master":
            idle = [float(t["cpu_pct"]) for t in
                    csv.DictReader(open(os.path.join(run, "tasks.csv")))
                    if t["task"] == "IDLE" and lo <= int(t["t_ms"]) <= hi]
            cpu = 100.0 - sum(idle) / len(idle)
        out[board, scen] = dict(
            run=name, dt=dt, tx=d["radio.tx"] / dt, rx=d["radio.rx"] / dt,
            crc=d["radio.crc_err"], gaps=d["radio.seq_gaps"], txto=d["radio.tx_timeouts"], cpu=cpu,
            air_us=cyc / n / 170.0 if n and board == "master" else None,
            air_pct=100.0 * cyc / win if n and board == "master" else None)
    return out


def main():
    os.makedirs(OUT, exist_ok=True)
    data = [load(root) for _, root in SETS]
    loss = [[100 * (1 - d[rx, s]["rx"] / d[tx, s]["tx"])
             for _, s, tx, rx in FLOWS] for d in data]
    airs = [("S2 driver voice", "s2"), ("S4 telemetry", "s4"),
            ("S5 telemetry + driver voice", "s5")]

    fig, axes = plt.subplots(1, 2, figsize=(7.2, 3.6), layout="constrained",
                             gridspec_kw=dict(width_ratios=[1.15, 1]))
    h = 0.36
    for i, ((lab, _), d) in enumerate(zip(SETS, data)):
        off = (i - 0.5) * (h + 0.03)
        for ax, names, vals, fmt in (
                (axes[0], FLOWS, loss[i], "{:.1f} %"),
                (axes[1], airs, [d["master", s]["air_pct"] for _, s in airs],
                 "{:.1f} %")):
            y = [k + off for k in range(len(names))]
            v = [max(0.0, x) for x in vals]
            ax.barh(y, v, height=h, color=pm.SERIES[i], label=lab)
            pad = 0.02 * (1.6 if ax is axes[0] else 32)
            for yy, x in zip(y, v):
                ax.text(x + pad, yy, fmt.format(x), va="center", fontsize=8,
                        color=pm.INK)
            ax.set_yticks(range(len(names)), [n[0] for n in names])
            pm.style_axis(ax)
    for ax, top, title in ((axes[0], 1.6, "Packets lost on the air (%)"),
                           (axes[1], 32, "Time the master is sending (%)")):
        ax.set_xlim(0, top)
        ax.invert_yaxis()
        ax.set_title(title, loc="left", color=pm.INK, fontsize=10)
    fig.legend(*axes[0].get_legend_handles_labels(), loc="outside lower center",
               ncol=2, frameon=False, fontsize=8, labelcolor=pm.INK2)
    pm.save(fig, OUT, "phy_compare")

    rows = []
    for k, (name, s, tx, rx) in enumerate(FLOWS):
        for i, (lab, _) in enumerate(SETS):
            d = data[i]
            rows.append((name, lab, f"{d[tx, s]['tx']:.2f}", f"{d[rx, s]['rx']:.2f}",
                         f"{loss[i][k]:.2f}", d[rx, s]["crc"],
                         d[rx, s]["gaps"] if rx == "master" else "-"))
    m = []
    for s in ("s1", "s2", "s3", "s4", "s5", "s6"):
        for i, (lab, _) in enumerate(SETS):
            x = data[i]["master", s]
            m.append((pm.SCEN[s], lab, f"{x['cpu']:.2f}",
                      f"{x['air_us']:.0f}" if x["air_us"] else "-",
                      f"{x['air_pct']:.1f}" if x["air_pct"] else "-", x["txto"]))
    with open(os.path.join(OUT, "phy_compare.md"), "w") as f:
        f.write("# GFSK vs FLRC\n\nTotals over the steady window. Loss compares "
                "two runs, so ~0.2 points is noise. Rates are in PC time.\nBad packets include false "
                "ones from background noise (FLRC: ~0.06/s with nobody sending)."
                "\n\n## Loss on the air\n\n")
        f.write(pm.md_table(["flow", "PHY", "sent/s", "received/s", "loss %",
                             "bad packets", "seq gaps"], rows))
        f.write("\n\n## Master\n\n")
        f.write(pm.md_table(["scenario", "PHY", "CPU %", "mean airtime us",
                             "on air %", "TX timeouts"], m) + "\n")
    print(open(os.path.join(OUT, "phy_compare.md")).read())


if __name__ == "__main__":
    main()
