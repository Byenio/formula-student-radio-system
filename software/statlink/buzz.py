#!/usr/bin/env python3
"""
buzz.py -- TX buzz on the driver's mic input, from runs already recorded.

    uv run python buzz.py            (writes figures/buzz/: buzz.md and buzz.png/.svg)

audio.pkpk is the peak-to-peak level of the master's last 10 ms of microphone
samples, in ADC counts (4095 = 3.3 V), before the codec and its filters. Nobody
talks in these runs, so whatever is there is noise. Idle and transmitting
levels are compared inside one run where possible (S2: PTT keyed at ~10 s).
Telemetry sends 50 packets/s, so only some 10 ms windows contain a transmission:
its median mixes both, and its 95th percentile is the transmitting level.
"""
import csv
import glob
import math
import os
import statistics as st

from plot_matrix import INK, INK2, SERIES, SURFACE, md_table, plt, save, style_axis

RUNS = [                            # label, run, window [s]
    ("S1 idle, GFSK", "runs/20261030-132604_master_s1_idle", (20, 235)),
    ("S2 before PTT, GFSK", "runs/20261030-133536_master_s2_drvptt", (0, 8)),
    ("S2 driver PTT, GFSK", "runs/20261030-133536_master_s2_drvptt", (20, 235)),
    ("S3 pit PTT (receiving), GFSK", "runs/20261030-134557_master_s3_pitptt", (20, 235)),
    ("S4 telemetry, GFSK", "runs/20261030-135548_master_s4_telem", (20, 235)),
    ("S1 idle, FLRC", "runs/20261222-142431_master_flrc_s1_idle", (15, 57)),
    ("S2 driver PTT, FLRC", "runs/20261222-142643_master_flrc_s2_drvptt", (15, 57)),
] + [(f"Test A, driver PTT, setting {p}", f"runs/*_master_A_p{p}_pos1_master", (5, 27))
     for p in (-18, -15, -12, -9, -6, -3, 0)]


def level(pattern, window):
    run, = glob.glob(pattern)
    with open(sorted(glob.glob(os.path.join(run, "samples_*.csv")))[-1]) as fh:
        rows = sorted(csv.DictReader(fh), key=lambda r: int(r["t_ms"]))
    t0 = int(rows[0]["t_ms"])
    rows = [r for r in rows if window[0] <= (int(r["t_ms"]) - t0) / 1000 <= window[1]]
    v = [int(r["audio.pkpk"]) for r in rows]
    dt = (int(rows[-1]["t_ms"]) - int(rows[0]["t_ms"])) / 1000
    tx = (int(rows[-1]["radio.tx"]) - int(rows[0]["radio.tx"])) / dt
    return tx, st.median(v), st.quantiles(v, n=20)[-1], rows[0].get("radio.tx_power", "-")


res = [(label, *level(p, w)) for label, p, w in RUNS]
idle = next(r[2] for r in res if r[0] == "S2 before PTT, GFSK")
table = md_table(["run", "tx/s", "TX setting", "median, counts", "95th pct", "median, mV",
                  "vs idle, dB"],
                 [(n, f"{tx:.0f}", p, f"{m:.0f}", f"{hi:.0f}", f"{m * 3300 / 4095:.0f}",
                   f"{20 * math.log10(m / idle):+.0f}") for n, tx, m, hi, p in res])
os.makedirs("figures/buzz", exist_ok=True)
with open("figures/buzz/buzz.md", "w") as fh:
    fh.write("# TX buzz on the mic input (current PCB)\n\n" + table + "\n\n"
             "Idle reference: the first 8 s of the GFSK S2 run, before PTT.\n")
print(table)

# Mic noise against the TX setting (test A), with the idle level for reference.
sweep = [(int(p), m * 3300 / 4095) for n, tx, m, hi, p in res if n.startswith("Test A")]
fig, ax = plt.subplots(figsize=(6.3, 3.0))
ax.plot(*zip(*sweep), "-o", color=SERIES[0], linewidth=2, markersize=8,
        markeredgecolor=SURFACE, markeredgewidth=1.5)
for x, y in (sweep[0], sweep[-1]):
    ax.annotate(f"{y:.0f} mV", (x, y), xytext=(0, 8), textcoords="offset points",
                ha="center", fontsize=8, color=INK)
ref = idle * 3300 / 4095
ax.axhline(ref, color=INK2, linewidth=1.2, linestyle=(0, (6, 4)))
ax.annotate(f"not transmitting: {ref:.0f} mV (another run)", (-9, ref), xytext=(0, 4),
            textcoords="offset points", ha="center", fontsize=8, color=INK2)
ax.set_ylim(0, 340)
ax.set_xticks([x for x, _ in sweep])
ax.set_xlabel("TX setting of the radio chip, dBm (the car uses -18)")
ax.set_title("Noise on the driver's mic input while transmitting, mV peak-to-peak",
             loc="left", color=INK, fontsize=10)
style_axis(ax, xgrid=False)
save(fig, "figures/buzz", "buzz")
