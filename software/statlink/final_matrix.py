#!/usr/bin/env python3
"""
final_matrix.py -- the final build (Car preset) in S1-S6 and over one hour

    uv run python final_matrix.py                 (runs_final/ and runs_flrc/)

Writes to figures/final/:
    loss.png/.svg    packets lost on the air per flow, final build (%)
    final_matrix.md  exact losses and master CPU next to the FLRC matrix of
                     2026-12-29 (runs_flrc/, older firmware), and the one-hour
                     S6 run: loss and every radio recovery

Car to pit, losses are counted as in phy_compare.py: whole steady window, PC
time, two runs per flow, so ~0.2 points mean nothing. That fails for the pit's
voice: the PC's voice stream pauses for 0.1-0.2 s now and then, differently in
every run, so the slave's rate in one run is not what it sent in another. There
the loss comes from the gaps in the sequence numbers the master received, all
within one run. radio.seq_gaps counts gaps, not packets, and a gap can be longer
than one packet, so this is a lower limit (">=").
"""
import glob
import os

import matplotlib.pyplot as plt

import matrix
import phy_compare as pc
import plot_matrix as pm

OUT = os.path.join("figures", "final")
FINAL, BEFORE = "runs_final", "runs_flrc"


def flows(d):
    """[(loss %, is a lower limit)] per flow."""
    out = []
    for _, s, tx, rx in pc.FLOWS:
        r = d[rx, s]
        if rx == "master":
            n = r["rx"] * r["dt"]
            out.append((100 * r["gaps"] / (n + r["gaps"]), True))
        else:
            out.append((100 * (1 - r["rx"] / d[tx, s]["tx"]), False))
    return out


def text(loss):
    return f"{'≥ ' if loss[1] else ''}{max(0.0, loss[0]):.2f}"


def soak(run):
    """Loss over the run and (time, longest possible TX pause, records lost)."""
    rows = matrix.load_samples(run)
    t = [int(r["t_ms"]) / 1000 for r in rows]
    c = {k: [int(r[k]) for r in rows] for k in
         ("radio.tx", "radio.rx", "radio.seq_gaps", "radio.crc_err",
          "radio.recoveries", "rs485.queue_full")}
    d = {k: v[-1] - v[0] for k, v in c.items()}
    events = []
    for i in range(1, len(rows)):
        if c["radio.recoveries"][i] == c["radio.recoveries"][i - 1]:
            continue
        lo, hi = max(1, i - 10), min(len(rows) - 1, i + 10)
        # Packets go out every 20 ms, so a sample without a new one is a pause.
        # It started after the sample before the last one that still sent.
        idle = [j for j in range(lo, hi)
                if c["radio.tx"][j] == c["radio.tx"][j - 1]]
        pause = t[idle[-1] + 1] - t[idle[0] - 2] if idle else 0.0
        events.append((t[i] - t[0], pause,
                       c["rs485.queue_full"][hi] - c["rs485.queue_full"][lo]))
    return t[-1] - t[0], d, events


def main():
    os.makedirs(OUT, exist_ok=True)
    new, old = pc.load(FINAL), pc.load(BEFORE)
    ln, lo = flows(new), flows(old)

    fig, ax = plt.subplots(figsize=(6.3, 3.0), layout="constrained")
    ax.barh(range(len(ln)), [max(0.0, x) for x, _ in ln], height=0.55,
            color=pm.SERIES[0])
    for y, x in enumerate(ln):
        ax.text(max(0.0, x[0]) + 0.01, y, text(x) + " %", va="center",
                fontsize=8, color=pm.INK)
    ax.set_yticks(range(len(ln)), [f[0] for f in pc.FLOWS])
    ax.set_xlim(0, 0.5)
    ax.invert_yaxis()
    ax.set_title("Packets lost on the air, final build (%)", loc="left",
                 color=pm.INK, fontsize=10)
    pm.style_axis(ax)
    pm.save(fig, OUT, "loss")

    rows = [(name, f"{new[tx, s]['tx']:.2f}", f"{new[rx, s]['rx']:.2f}",
             text(ln[k]), text(lo[k]),
             new[rx, s]["gaps"] if rx == "master" else "-")
            for k, (name, s, tx, rx) in enumerate(pc.FLOWS)]
    cpu = [(pm.SCEN[s], f"{new['master', s]['cpu']:.2f}",
            f"{old['master', s]['cpu']:.2f}")
           for s in ("s1", "s2", "s3", "s4", "s5", "s6")]
    dur, d, ev = soak(glob.glob(os.path.join(FINAL, "*_soak_s6_1h"))[-1])
    lost = 100 * d["radio.seq_gaps"] / (d["radio.rx"] + d["radio.seq_gaps"])
    with open(os.path.join(OUT, "final_matrix.md"), "w") as f:
        f.write("# Final build, 2026-12-31\n\nCar to pit, loss compares two runs, "
                "so ~0.2 points is noise. Pit voice: from the sequence gaps "
                "within one run, a lower limit. Before = FLRC matrix of "
                "2026-12-29, older firmware.\n\n## Loss on the air\n\n")
        f.write(pm.md_table(["flow", "sent/s", "received/s", "loss %",
                             "before %", "seq gaps"], rows))
        f.write("\n\n## Master CPU, %\n\n")
        f.write(pm.md_table(["scenario", "final", "before"], cpu))
        f.write(f"\n\n## One hour of S6, master\n\n{dur:.0f} s, "
                f"{d['radio.tx']} packets sent, {d['radio.rx']} received, "
                f"{d['radio.seq_gaps']} gaps in the pit's voice "
                f"(loss at least {lost:.2f} %), {d['radio.crc_err']} damaged, "
                f"{d['radio.recoveries']} radio recoveries.\n\n")
        f.write(pm.md_table(["recovery at, s", "no sending for at most, s",
                             "RS-485 frames dropped"],
                            [(f"{a:.0f}", f"{b:.2f}", q) for a, b, q in ev]))
        f.write("\n")
    print(open(os.path.join(OUT, "final_matrix.md")).read())


if __name__ == "__main__":
    main()
