#!/usr/bin/env python3
"""
sweep.py -- FIELD_TEST test A: TX power sweep in the shielded room.

    uv run python sweep.py runs/            (all A_* slave runs in the folder)
    uv run python sweep.py runs/ --out figures/sweep

Input: slave runs tagged  A_p<setting>_<position>[_end],
e.g. A_p-18_pos1, A_p-15_pos1, ..., A_p0_pos1, A_p-18_pos1_end, A_p0_pos2, A_p-18_pos2.
The master was flashed with RADIO_TX_POWER_DBM=<setting> for each; the slave
is the receiver and reports radio.rssi (sync RSSI, whole dB).

What it computes (see docs/FIELD_TEST.md section 2a):
    median RSSI per setting and position, after a settle period
    delta = RSSI(0) - RSSI(-18) per position
    low-end slope (fit over settings <= -9): ~1 dB/dB means a linear PA
    compression per setting: how far below the slope-1 line through -18 it sits
    saturation check: delta at pos2 vs pos1 (should agree within ~1 dB)
    drift check: -18 at the start vs -18 at the end
    conducted output at -18 = P(0) - delta, P(0) = 26-27 dBm (E28 manual 4.2)
    e.i.r.p. = conducted + 2 dBi; attenuator for <= 10 dBm with margin

RSSI is relative here: the room's multipath and the E28's LNA set its absolute
value, but a change of TX setting moves it dB for dB as long as nothing moves.
"""
import argparse
import csv
import glob
import os
import re
import statistics as st
import sys

from plot_matrix import INK2, MUTED, SERIES, SURFACE, plt, save, style_axis, tight

TAG = re.compile(r"_slave_A_p(-?\d+)_(pos\w+?)(_end)?$")
SETTLE_S = 5.0          # drop the first seconds of each run (PTT, ST-LINK swap)
EXPECTED_RX = 100.0     # S2: ~100 voice packets/s from the master
P0_DBM = (26.0, 27.0)   # E28 manual v1.3 4.2: SX1281 at 0 dBm -> 26-27 dBm out
ANT_DBI = 2.0           # 2J0A02 datasheet
PLACE = {"pos1": "slave position 1", "pos2": "position 2, weaker signal",
         "pos3": "position 3, stronger signal"}
EIRP_LIMIT = 10.0       # EN 300 328 threshold we design to
MARGIN_DB = 2.0
STD_ATT = [0, 3, 6, 10, 13, 16, 20]


def load(run):
    files = sorted(glob.glob(os.path.join(run, "samples_*.csv")))
    if not files:
        return None
    rows = sorted(csv.DictReader(open(files[-1])), key=lambda r: int(r["t_ms"]))
    t0 = int(rows[0]["t_ms"])
    rows = [r for r in rows if int(r["t_ms"]) - t0 >= SETTLE_S * 1000]
    if len(rows) < 20:
        return None
    rssi = [int(r["radio.rssi"]) for r in rows if int(r["radio.rssi"]) != 0]
    dt = (int(rows[-1]["t_ms"]) - int(rows[0]["t_ms"])) / 1000
    rate = (int(rows[-1]["radio.rx"]) - int(rows[0]["radio.rx"])) / dt
    q = st.quantiles(rssi, n=4) if len(rssi) >= 4 else [None, None, None]
    return {"rssi": st.median(rssi) if rssi else None, "q1": q[0], "q3": q[2],
            "rate": rate, "tx_power": rows[-1].get("radio.tx_power"),
            "rx_gain": rows[-1].get("radio.rx_gain"), "n": len(rssi)}


def collect(root):
    runs = {}
    for d in sorted(glob.glob(os.path.join(root, "*"))):
        m = TAG.search(os.path.basename(d))
        if not m:
            continue
        r = load(d)
        if r is None:
            print(f"skip (too short or no samples): {d}", file=sys.stderr)
            continue
        setting, pos, end = int(m.group(1)), m.group(2), bool(m.group(3))
        r["run"] = os.path.basename(d)
        runs[(pos, setting, end)] = r
    return runs


def fit(xs, ys):
    mx, my = st.mean(xs), st.mean(ys)
    sxx = sum((x - mx) ** 2 for x in xs)
    slope = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / sxx
    return slope, my - slope * mx


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    ap.add_argument("root", help="folder holding the A_* run folders (e.g. runs/)")
    ap.add_argument("--out", default="figures/sweep", help="output folder")
    a = ap.parse_args()

    runs = collect(a.root)
    if not runs:
        sys.exit(f"no *_slave_A_p<setting>_<pos> runs in {a.root}")
    os.makedirs(a.out, exist_ok=True)
    lines, warn = [], []

    def out(s=""):
        print(s)
        lines.append(s)

    out("# Test A: TX power sweep (shielded room)\n")
    out("| position | setting [dBm] | median RSSI [dBm] | IQR | rx rate [/s] | "
        "board tx_power | rx_gain | run |")
    out("|---|---|---|---|---|---|---|---|")
    for (pos, s, end), r in sorted(runs.items()):
        iqr = f"{r['q1']}…{r['q3']}" if r["q1"] is not None else "-"
        out(f"| {pos}{' (end)' if end else ''} | {s} | {r['rssi']} | {iqr} | "
            f"{r['rate']:.1f} | {r['tx_power']} | {r['rx_gain']} | {r['run']} |")
        # The tag names the MASTER's setting; the slave is never reflashed in
        # test A, so its own tx_power must stay -18 and rx_gain 3.
        if r["tx_power"] not in (None, "-18") or r["rx_gain"] not in (None, "3"):
            warn.append(f"{r['run']}: slave reports tx_power {r['tx_power']}, "
                        f"rx_gain {r['rx_gain']} (expected -18 / 3: wrong slave build?)")
        if r["rate"] < 0.95 * EXPECTED_RX:
            warn.append(f"{r['run']}: rx {r['rate']:.1f}/s < 95 -- packets lost, "
                        f"RSSI near the edge or PTT not keyed")

    results = {}
    out("\n## Per position\n")
    for pos in sorted({k[0] for k in runs}):
        pts = {s: r["rssi"] for (p, s, e), r in runs.items() if p == pos and not e}
        if -18 not in pts or 0 not in pts:
            out(f"- {pos}: needs both -18 and 0 for delta (have {sorted(pts)})")
            continue
        delta = pts[0] - pts[-18]
        res = {"delta": delta, "pts": pts}
        end = runs.get((pos, -18, True))
        if end:
            drift = end["rssi"] - pts[-18]
            res["drift"] = drift
            if abs(drift) > 1.0:
                warn.append(f"{pos}: -18 drifted {drift:+.1f} dB start->end: "
                            f"something moved, redo the sweep")
        low = sorted(s for s in pts if s <= -9)
        if len(low) >= 3:
            res["slope"], _ = fit(low, [pts[s] for s in low])
        res["compression"] = {s: (pts[-18] + (s + 18)) - pts[s] for s in sorted(pts)}
        results[pos] = res
        out(f"- **{pos}**: delta = RSSI(0) - RSSI(-18) = **{delta:.1f} dB**"
            + (f", low-end slope {res['slope']:.2f} dB/dB" if "slope" in res else "")
            + (f", drift {res['drift']:+.1f} dB" if "drift" in res else ""))
        out("  - compression vs slope-1 line through -18 [dB]: "
            + ", ".join(f"{s}: {c:.1f}" for s, c in res["compression"].items()))

    if len(results) >= 2:
        ds = [r["delta"] for r in results.values()]
        spread = max(ds) - min(ds)
        out(f"\nSaturation check: delta spread across positions {spread:.1f} dB "
            f"({'OK, <= 1 dB' if spread <= 1.0 else 'DISAGREE: receiver saturation likely at the stronger position'})")
        if spread > 1.0:
            warn.append("positions disagree on delta; use the position with the "
                        "LARGER delta (less saturated) and say so")

    if results:
        # Positions agree -> no saturation, so take the SMALLEST delta: it gives
        # the higher output estimate, the conservative side for the legal limit.
        # Positions disagree -> the smaller deltas are saturated; take the largest.
        ds = [r["delta"] for r in results.values()]
        agree = max(ds) - min(ds) <= 1.0
        delta = min(ds) if agree else max(ds)
        why = ("smallest across agreeing positions: conservative for the limit"
               if agree else "largest across positions: least saturated")
        lo, hi = P0_DBM[0] - delta, P0_DBM[1] - delta
        eirp_hi = hi + ANT_DBI
        need = eirp_hi + 1.0 - EIRP_LIMIT + MARGIN_DB    # +1: RSSI linearity
        att = next((x for x in STD_ATT if x >= need), STD_ATT[-1])
        out("\n## Result (estimate)\n")
        out(f"- delta used: {delta:.1f} dB ({why})")
        out(f"- conducted output at -18: {lo:.1f} to {hi:.1f} dBm "
            f"(P(0) = 26-27 dBm, E28 manual 4.2), uncertainty about +-2 dB")
        out(f"- e.i.r.p. at -18 with {ANT_DBI:.0f} dBi: {lo + ANT_DBI:.1f} to "
            f"{eirp_hi:.1f} dBm")
        out(f"- attenuator for <= {EIRP_LIMIT:.0f} dBm e.i.r.p. "
            f"(+1 dB RSSI linearity, +{MARGIN_DB:.0f} dB margin): need {need:.1f} dB "
            f"-> standard **{att} dB** per board")

    if warn:
        out("\n## Warnings\n")
        for w in warn:
            out(f"- {w}")

    with open(os.path.join(a.out, "sweep.md"), "w") as f:
        f.write("\n".join(lines) + "\n")

    fig, ax = plt.subplots(figsize=(6.3, 3.6))
    for i, (pos, res) in enumerate(sorted(results.items())):
        xs, c = sorted(res["pts"]), SERIES[i]
        ax.plot([-18, 0], [res["pts"][-18], res["pts"][-18] + 18], ":", color=c, linewidth=1.4)
        ax.plot(xs, [res["pts"][x] for x in xs], "o-", color=c, linewidth=2, markersize=6,
                markeredgecolor=SURFACE, label=PLACE.get(pos, pos))
    ax.plot([], [], ":", color=MUTED, linewidth=1.4, label="1 dB per 1 dB")
    ax.set_xticks(range(-18, 1, 3))
    ax.set_xlabel("SX1281 power setting, dBm")
    ax.set_ylabel("received level, dBm (median)")
    style_axis(ax, xgrid=False)
    ax.legend(frameon=False, fontsize=8, labelcolor=INK2)
    tight(fig)
    save(fig, a.out, "sweep")
    print(f"\nwrote {a.out}/sweep.md and sweep.png")


if __name__ == "__main__":
    main()
