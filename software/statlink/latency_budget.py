#!/usr/bin/env python3
"""
latency_budget.py -- where the voice delay goes, next to the measured total (R30).

    uv run python latency_budget.py      (writes figures/latency_budget/)

Bars: the average of each step, from the sources named in STEPS. Measured: the
re-keyed snaps of latency.py, GFSK and FLRC pooled (no PHY difference, R24).
What the steps don't explain is drawn as "not explained", not spread over them.

The PC sound card figure is what PortAudio reported on this PC for the app's own
settings (8 kHz, "high" latency, blocks of 160 out / 80 in; read 2026-12-29, the
measurement was on 2026-12-22 with the same defaults). It is the size of the
buffer: a playing stream keeps it full, a recording stream may not, so for the
microphone it is an upper bound.
"""
import csv
import os
import statistics as st

from plot_matrix import INK, INK2, MUTED, SERIES, SURFACE, md_table, plt, save, style_axis, tight

OUT = "figures/latency_budget"
CARD = 40.0                         # ms, PortAudio stream.latency, in and out
LOOP = "radio_station main.py: 5 ms reading the port + 5 ms timer"
# kind, step, shortest, longest (ms), where from
STEPS = {
    "driver → pit": [
        ("radio", "collect a 10 ms voice frame", 10, 10, "firmware, AUDIO frame"),
        ("radio", "encode, SPI, on air, SPI on the slave", 2.6, 2.6,
         "measured sections: 0.14 + 0.81 + 0.98 (GFSK) + ~0.7"),
        ("radio", "USB to the PC", 0, 1, "estimate, 1 ms USB frames"),
        ("app", "app looks for data every 10 ms", 0, 10, LOOP),
        ("app", "wait for 6 frames before playing", 50, 50, "Player prebuffer"),
        ("app", "wait for the next 20 ms block", 0, 20, "Player blocksize"),
        ("card", "PC sound card buffer", CARD, CARD, "PortAudio report"),
    ],
    "pit → driver": [
        ("card", "PC sound card buffer, with the 10 ms frame", CARD, CARD,
         "PortAudio report, upper bound"),
        ("app", "app looks for data every 10 ms", 0, 10, LOOP),
        ("radio", "USB to the slave", 0, 1, "estimate, 1 ms USB frames"),
        ("radio", "SPI, on air, SPI on the master", 2.5, 2.5,
         "measured sections: 0.69 + 0.98 (GFSK) + 0.85"),
        ("radio", "wait for the next playback frame", 0, 10, "firmware, AUDIO frame"),
        ("radio", "the half of the buffer now playing", 10, 10, "firmware, ping-pong DMA"),
    ],
}
KIND = {"radio": ("both radio boards and the air", SERIES[0]),
        "app": ("PC app", SERIES[1]), "card": ("PC sound card", SERIES[2])}
RUNS = {"driver → pit": ("20261222-163345_lat_gfsk_up_rekey", "20261222-172235_lat_flrc_up_rekey"),
        "pit → driver": ("20261222-163826_lat_gfsk_down_rekey", "20261222-172523_lat_flrc_down_rekey")}
NOT_SNAPS = {("20261222-163826_lat_gfsk_down_rekey", 19.53),    # quiet sounds, see
             ("20261222-172523_lat_flrc_down_rekey", 7.37)}     # notes_20261222_latency.txt


def measured(way):
    out, dropped = [], 0
    for run in RUNS[way]:
        with open(f"runs/{run}/snaps.csv") as fh:
            for r in csv.DictReader(fh):
                if not r["delay_ms"]:
                    continue
                if any(run == n and abs(float(r["t_s"]) - t) < 0.02 for n, t in NOT_SNAPS):
                    dropped += 1
                else:
                    out.append(float(r["delay_ms"]))
    assert dropped == sum(n in RUNS[way] for n, _ in NOT_SNAPS)
    return out


def main():
    os.makedirs(OUT, exist_ok=True)
    fig, ax = plt.subplots(figsize=(6.3, 2.9))
    rows, sums = [], []
    for y, (way, steps) in enumerate(STEPS.items()):
        m = measured(way)
        mean = {k: sum((a + b) / 2 for kind, _, a, b, _ in steps if kind == k) for k in KIND}
        left = 0
        for k, (label, colour) in KIND.items():
            ax.barh(y, mean[k], left=left, height=0.42, color=colour, edgecolor=SURFACE,
                    label=label if y == 0 else None)
            if mean[k] > 5:                         # smaller ones: see the table
                ax.text(left + mean[k] / 2, y, f"{mean[k]:.0f}", ha="center", va="center",
                        fontsize=8, color=SURFACE if k == "radio" else INK)
            left += mean[k]
        mid = st.mean(m)
        ax.barh(y, mid - left, left=left, height=0.42, color=MUTED, alpha=0.3,
                edgecolor=SURFACE, label="not explained" if y == 0 else None)
        ax.text((left + mid) / 2, y, f"{mid - left:.0f}", ha="center", va="center",
                fontsize=8, color=INK)
        ax.plot([min(m), max(m)], [y + 0.36] * 2, color=INK, linewidth=1.4)
        ax.plot([mid], [y + 0.36], "o", color=INK, markersize=5,
                label="measured, mean and range" if y == 0 else None)
        ax.text(max(m) + 2, y + 0.36, f"{mid:.0f} ms", va="center", fontsize=8, color=INK)
        for kind, name, a, b, src in steps:
            rows.append((way, KIND[kind][0], name, f"{(a + b) / 2:.1f}",
                         f"{a:g}…{b:g}" if a != b else "fixed", src))
        lo, hi = sum(s[2] for s in steps), sum(s[3] for s in steps)
        sums.append((way, f"{left:.0f}", f"{lo:.0f}…{hi:.0f}", len(m), f"{mid:.0f}",
                     f"{st.median(m):.0f}", f"{min(m):.0f}…{max(m):.0f}", f"{mid - left:.0f}",
                     f"{100 * mean['radio'] / mid:.0f} %"))
    ax.set_yticks(range(len(STEPS)), list(STEPS), fontsize=9)
    ax.set_ylim(1.6, -0.45)
    ax.set_xlim(0, 170)
    ax.set_xlabel("delay, ms")
    style_axis(ax)
    ax.legend(frameon=False, fontsize=8, labelcolor=INK2, ncol=3, loc="lower center",
              bbox_to_anchor=(0.45, 1.0), columnspacing=1.4)
    tight(fig)
    save(fig, OUT, "latency_budget")
    text = "\n\n".join([
        "# Voice delay, step by step", "Averages. Computed from the sources named; only the "
        "totals below are measured.",
        md_table(["direction", "where", "step", "ms", "range", "source"], rows),
        "## Against the measurement",
        md_table(["direction", "sum, ms", "possible", "snaps", "measured mean", "median", "range",
                  "not explained", "boards' share"], sums)]) + "\n"
    with open(f"{OUT}/latency_budget.md", "w") as fh:
        fh.write(text)
    print(text)


if __name__ == "__main__":
    main()
