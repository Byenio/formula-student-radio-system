#!/usr/bin/env python3
"""
airtime.py -- time on air of the car's transmitter, GFSK vs FLRC, and the EN 300 328 limits.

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

import numpy as np

from plot_matrix import INK, INK2, MUTED, SERIES, SURFACE, md_table, plt, save, style_axis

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


# --- the same airtime against EN 300 328 --------------------------------------
# V2.2.2, equipment without frequency hopping: <= 20 dBm e.i.r.p. (4.3.2.2),
# <= 10 dBm in any 1 MHz (4.3.2.3), and from 10 dBm up medium utilisation
# MU = (P / 100 mW) x time on air <= 10 % (4.3.2.5). Below 10 dBm no airtime rule
# applies, so the limits are drawn over power AND time on air, never as a "10 %
# line" on an airtime axis.
TITLE = "Car transmitter against EN 300 328"
SETTINGS = [("race fit", 6.5, 2.0), ("bare\nantenna", 9.5, 2.0), ("full\npower", 28.5, 0.5)]
#            e.i.r.p., +-  : R22 (relative measurement), last one E28 manual + 2 dBi


def share_in_1mhz(rate, index, bt=0.5, osr=16, bits=1 << 17):
    """Simulated: largest part of a GFSK/GMSK signal's power inside any 1 MHz."""
    x = np.repeat(np.random.default_rng(1).integers(0, 2, bits) * 2.0 - 1, osr)
    t = np.arange(-3 * osr, 3 * osr + 1) / osr
    g = np.exp(-t * t * (2 * np.pi * bt) ** 2 / (2 * np.log(2)))
    z = np.exp(1j * np.cumsum(np.pi * index / osr * np.convolve(x, g / g.sum(), "same")))
    n, w = 4096, np.hanning(4096)
    p = sum(abs(np.fft.fft(z[k:k + n] * w)) ** 2 for k in range(0, len(z) - n, n // 2))
    p = np.fft.fftshift(p) / p.sum()
    return np.convolve(p, np.ones(round(n / (rate * osr))), "valid").max()


air = {(p, s): data[p, s][1] for p, _ in PHY for s, _ in SCEN}
for p, pat in PHY:                  # both at once: measured on GFSK, summed on FLRC
    both = air[p, "s2_drvptt"] + air[p, "s4_telem"]
    air[p, "s5"] = airtime(pat.format("s5_telem_drvptt"))[1] if p.startswith("GFSK") else both
    if p.startswith("GFSK"):
        assert abs(air[p, "s5"] - both) < 0.2, "the sum is not a fair estimate"
KINDS = [("s4_telem", "telemetry", "^"), ("s2_drvptt", "driver voice", "o"),
         ("s5", "both", "s")]
psd = {PHY[0][0]: 10 - 10 * np.log10(share_in_1mhz(1.0, 1.0)),
       PHY[1][0]: 10 - 10 * np.log10(share_in_1mhz(0.65, 0.5))}

fig, ax = plt.subplots(figsize=(6.3, 3.9))
x = np.linspace(10, 20, 50)
ax.fill_between(x, 1000 / 10 ** (x / 10), 100, color=MUTED, alpha=0.22, linewidth=0)
ax.axvspan(20, 32, color=MUTED, alpha=0.22, linewidth=0)
for i, (p, _) in enumerate(PHY):
    ax.axvline(psd[p], color=SERIES[i], linewidth=1.2, linestyle=(0, (4, 3)))
    for s, _, mark in KINDS:
        est = p.startswith("FLRC") and s == "s5"
        for _, e, d in SETTINGS:
            ax.errorbar(e, air[p, s], xerr=d, fmt=mark, color=SERIES[i], markersize=6,
                        elinewidth=0.8, markerfacecolor=SURFACE if est else SERIES[i])
for lab, e, _ in SETTINGS:
    ax.text(e, 3.1, lab, ha="center", va="top", fontsize=8, color=INK,
            bbox=dict(facecolor=SURFACE, edgecolor="none", pad=1) if e < 20 else None)
ax.text(5, 62, "below 10 dBm:\nno airtime limit", ha="center", fontsize=8, color=INK2)
ax.text(16.4, 58, "medium utilisation\nover 10 %", ha="center", fontsize=8, color=INK2)
ax.text(26, 62, "over 20 dBm", ha="center", fontsize=8, color=INK2)
ax.text(12, 1.12, f"density limit:\nFLRC {psd[PHY[1][0]]:.1f} dBm\nGFSK {psd[PHY[0][0]]:.1f} dBm",
        fontsize=8, color=INK2)
ax.set_yscale("log")
ax.set_ylim(1, 100)
ax.set_yticks([1, 3, 10, 30, 100], ["1", "3", "10", "30", "100"])
ax.set_xlim(0, 32)
ax.set_xlabel("radiated power, dBm e.i.r.p.")
ax.set_ylabel("time on air, %")
style_axis(ax, xgrid=False)
ax.tick_params(which="minor", length=0)
keys = [plt.Line2D([], [], color=SERIES[i], linewidth=3, label=p) for i, (p, _) in enumerate(PHY)]
keys += [plt.Line2D([], [], color=INK2, marker=m, linestyle="", label=n) for _, n, m in KINDS]
# hollow: summed, not measured (say so in the caption)
ax.legend(handles=keys, frameon=False, fontsize=8, labelcolor=INK2, ncol=5,
          loc="lower center", bbox_to_anchor=(0.47, 1.0), columnspacing=1.2, handletextpad=0.5)
fig.tight_layout()
save(fig, "figures/airtime", "limits")

mu = md_table(["setting", "e.i.r.p., dBm", "PHY", "sending", "on air, %", "MU, %", "MU limit",
               "density limit, dBm"],
              [(lab.replace("\n", " "), f"{e:g} ± {d:g}", p, n, f"{air[p, s]:.1f}",
                f"{10 ** (e / 10) / 100 * air[p, s]:.1f}",
                "none below 10 dBm" if e < 10 else "10 %", f"{psd[p]:.1f}")
               for lab, e, d in SETTINGS for p, _ in PHY for s, n, _ in KINDS])
with open("figures/airtime/limits.md", "w") as fh:
    fh.write(f"# {TITLE}\n\nFLRC 'both' is the sum of the two measured shares (no such run). "
             "The density limit is 10 dBm per MHz turned into total power with a simulated "
             "spectrum.\n\n" + mu + "\n")
print(mu)
