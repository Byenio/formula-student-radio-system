#!/usr/bin/env python3
"""
field.py -- FIELD_TEST test C: the distance walk.

    uv run python field.py runs/                        (all C_* slave runs)
    uv run python field.py runs/ --out figures/field --att 3

Input: slave runs (statlink.py or usb_rssi.py) tagged  C_<config>_d<metres>[_<variant>]
    config   gfsk, flrc, gfsk_hsoff, flrc_hsoff
    variant  none, rep/rep2/.../end = the same point again (pooled);
             anything else (e.g. body) = reported on its own, kept out of the fits
e.g. C_gfsk_d50, C_gfsk_d50_end, C_gfsk_hsoff_d180, C_flrc_d30_body

The master is fixed with driver PTT keyed: --tx-rate voice packets/s (S2: 100).

What it computes (see docs/FIELD_TEST.md section 3 and 4):
    loss per run = 1 - received / (tx-rate * time), with a 95 % interval
    path loss fit: RSSI = A - 10 n log10(d), on points with little loss only
    edge distance at 1 % and 10 % loss, interpolated in log distance
    RSSI at the edge vs the datasheet sensitivity
    e.i.r.p. from the edge (cross-check of test A), race edge
    GFSK vs FLRC and high-sensitivity on/off, in dB

Two things about the data that shape the method:
  * Time comes from host_time (the PC), not t_ms: the slave's own tick was
    0.4 % off in the fa885d3 S2 run, which is not small next to 1 % loss.
  * radio.rssi is the last VALID packet's. Where packets are being lost, only
    the strong ones report, so the median reads too high. Lossy points are
    therefore left out of the path loss fit.

Writes field.md, loss.png/.svg and rssi.png/.svg to --out.
"""
import argparse
import csv
import glob
import json
import math
import os
import re
import statistics as st
import sys
from collections import defaultdict

from plot_matrix import INK2, MUTED, SERIES, SURFACE, md_table, plt, save, style_axis

TAG = re.compile(r"_slave_C_(gfsk|flrc)(_hsoff)?_d(\d+)(?:_(\w+))?$")
REPEAT = re.compile(r"(rep\d*|end)$")
CONFIGS = ["gfsk", "flrc", "gfsk_hsoff", "flrc_hsoff"]      # fixed colour order
LABEL = {"gfsk": "GFSK 1 Mb/s", "flrc": "FLRC 650 kb/s",
         "gfsk_hsoff": "GFSK, high-sens. off", "flrc_hsoff": "FLRC, high-sens. off"}
# SX1280/1 datasheet Rev 3.3, Tables 6-5 and 6-7 (PER 1 %), DECISIONS R16. The
# datasheet has no high-sensitivity figure for FLRC, so -103 is used for both.
SENS = {"gfsk": -90.0, "gfsk_hsoff": -88.0, "flrc": -103.0, "flrc_hsoff": -103.0}
PHY_ID = {"gfsk": "0", "flrc": "3"}         # radio.phy
SETTLE_S = 3.0          # drop the start of each run
MIN_S = 20.0            # shorter runs cannot resolve 1 % loss
FIT_MAX_LOSS = 0.05     # points above this are left out of the path loss fit
EDGES = (0.01, 0.10)
FSPL_1M = 40.2          # free space, 1 m, 2.45 GHz
ANT_DBI = 2.0           # 2J0A02 datasheet


# --- one run ---------------------------------------------------------------
def wilson(lost, n, z=1.96):
    p = lost / n
    c = (p + z * z / (2 * n)) / (1 + z * z / n)
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / (1 + z * z / n)
    return max(0.0, c - h), min(1.0, c + h)


def load(run, tx_rate):
    """Return (result, None) or (None, reason it cannot be used)."""
    files = sorted(glob.glob(os.path.join(run, "samples_*.csv")))
    if not files:
        return None, "no samples"
    if len(files) > 1:
        return None, "several schemas in one run (reflashed while logging?)"
    with open(files[0]) as fh:
        rows = sorted(csv.DictReader(fh), key=lambda r: int(r["t_ms"]))
    if not rows:
        return None, "no samples"
    t = [float(r["host_time"]) for r in rows]
    rows = [(x - t[0], r) for x, r in zip(t, rows) if x - t[0] >= SETTLE_S]
    if len(rows) < 2 or rows[-1][0] - rows[0][0] < MIN_S:
        return None, f"shorter than {MIN_S:.0f} s after settling"

    rx = [int(r["radio.rx"]) for _, r in rows]
    if any(b < a for a, b in zip(rx, rx[1:])):
        return None, "radio.rx went backwards: the slave rebooted"
    dt = rows[-1][0] - rows[0][0]
    got = rx[-1] - rx[0]
    crc = int(rows[-1][1]["radio.crc_err"]) - int(rows[0][1]["radio.crc_err"])
    # Only samples where a packet arrived since the previous one: otherwise the
    # register still holds an old packet's value.
    rssi = [int(r["radio.rssi"]) for (_, r), a, b in zip(rows[1:], rx, rx[1:]) if b > a]
    q = st.quantiles(rssi, n=4) if len(rssi) >= 4 else None

    worst, i = 0.0, 0                       # worst 5 s stretch
    for j in range(len(rows)):
        while rows[j][0] - rows[i + 1][0] >= 5.0 if i + 1 < j else False:
            i += 1
        span = rows[j][0] - rows[i][0]
        if span >= 5.0:
            worst = max(worst, 1 - (rx[j] - rx[i]) / (tx_rate * span))

    build = None
    try:
        with open(os.path.join(run, "meta.json")) as fh:
            schemas = json.load(fh).get("schemas") or []
        build = schemas[-1].get("build") if schemas else None
    except (OSError, ValueError):
        pass
    last = rows[-1][1]
    return dict(got=got, sent=tx_rate * dt, dt=dt, crc=crc, rssi=rssi, q=q,
                worst=min(1.0, worst), build=build, phy=last.get("radio.phy"),
                rx_gain=last.get("radio.rx_gain"), run=os.path.basename(run)), None


def collect(root, tx_rate, warn):
    """{(config, distance, variant or None): [run, ...]}"""
    points = defaultdict(list)
    for d in sorted(glob.glob(os.path.join(root, "*_slave_C_*"))):
        name = os.path.basename(d)
        m = TAG.search(name)
        if not m:
            warn.append(f"{name}: tag not understood, ignored")
            continue
        r, why = load(d, tx_rate)
        if r is None:
            warn.append(f"{name}: {why}, ignored")
            continue
        phy, hsoff, dist, var = m.group(1), m.group(2) or "", int(m.group(3)), m.group(4)
        if dist == 0:
            warn.append(f"{name}: distance 0, ignored")
            continue
        if r["phy"] not in (None, PHY_ID[phy]):
            warn.append(f"{name}: tag says {phy}, board reports radio.phy "
                        f"{r['phy']}. Ignored")
            continue
        if r["rx_gain"] is not None and (r["rx_gain"] == "3") == bool(hsoff):
            warn.append(f"{name}: tag and radio.rx_gain {r['rx_gain']} disagree "
                        f"(3 = high-sensitivity on). Ignored")
            continue
        if r["got"] > 1.02 * r["sent"]:
            warn.append(f"{name}: {r['got'] / r['dt']:.0f} packets/s, more than "
                        f"{tx_rate:g}: telemetry running, or wrong --tx-rate? Ignored")
            continue
        if var and REPEAT.match(var):
            var = None
        points[(phy + hsoff, dist, var)].append(r)
    return points


def pool(runs):
    got, sent = sum(r["got"] for r in runs), sum(r["sent"] for r in runs)
    rssi = [x for r in runs for x in r["rssi"]]
    lost = min(sent, max(0.0, sent - got))
    q = st.quantiles(rssi, n=4) if len(rssi) >= 4 else None
    return dict(loss=lost / sent, ci=wilson(lost, sent),
                rssi=st.median(rssi) if rssi else None, q=q,
                crc_s=sum(r["crc"] for r in runs) / sum(r["dt"] for r in runs),
                worst=max(r["worst"] for r in runs), runs=runs)


# --- the numbers -----------------------------------------------------------
def fit_path(pts):
    """RSSI = A - 10 n log10(d) by least squares over {distance: point}."""
    use = [(math.log10(d), p["rssi"]) for d, p in sorted(pts.items())
           if p["rssi"] is not None and p["loss"] <= FIT_MAX_LOSS]
    if len(use) < 3:
        return None
    mx, my = st.mean(x for x, _ in use), st.mean(y for _, y in use)
    slope = (sum((x - mx) * (y - my) for x, y in use)
             / sum((x - mx) ** 2 for x, _ in use))
    a = my - slope * mx
    resid = math.sqrt(sum((y - a - slope * x) ** 2 for x, y in use)
                      / (len(use) - 2))
    if slope >= 0:
        return None
    return dict(A=a, n=-slope / 10, sd=resid, k=len(use),
                lo=10 ** use[0][0], hi=10 ** use[-1][0])


def edge(pts, thr):
    """Distance where loss first crosses thr. kind: at / over (never reached,
    d is a lower bound) / under (already lossy at the first point)."""
    ds = sorted(pts)
    i = next((k for k, d in enumerate(ds) if pts[d]["loss"] > thr), None)
    if i is None:
        return dict(kind="over", d=float(ds[-1]))
    if i == 0:
        return dict(kind="under", d=float(ds[0]))
    a, b = ds[i - 1], ds[i]
    la, lb = pts[a]["loss"], pts[b]["loss"]
    x = math.log10(a) + (thr - la) / (lb - la) * math.log10(b / a)
    back = [d for d in ds[i + 1:] if pts[d]["loss"] <= thr]
    return dict(kind="at", d=10 ** x, lo=a, hi=b, back=back)


def show_edge(e):
    if e["kind"] == "over":
        return f"> {e['d']:.0f} m"
    if e["kind"] == "under":
        return f"< {e['d']:.0f} m"
    return f"{e['d']:.0f} m ({e['lo']}…{e['hi']})"


def dist_at_loss(pts, target):
    """Invert the loss curve; None when target is outside the measured range."""
    ds = sorted(pts)
    for a, b in zip(ds, ds[1:]):
        la, lb = pts[a]["loss"], pts[b]["loss"]
        if la <= target <= lb and lb > la:
            return 10 ** (math.log10(a) + (target - la) / (lb - la)
                          * math.log10(b / a))
    return None


# --- figures ---------------------------------------------------------------
def dist_axis(ax, ds):
    ax.set_xscale("log")
    ticks = [x for x in (5, 10, 20, 50, 100, 200, 500, 1000, 2000)
             if min(ds) * 0.7 <= x <= max(ds) * 1.4]
    ax.set_xticks(ticks, [str(x) for x in ticks])
    ax.minorticks_off()
    ax.set_xlim(min(ds) * 0.85, max(ds) * 1.25)
    ax.set_xlabel("distance, m (log scale)")
    style_axis(ax, xgrid=True)
    style_axis(ax, xgrid=False)


def ref_line(ax, y, text):
    ax.axhline(y, color=INK2, linewidth=1.2, linestyle=(0, (6, 4)), zorder=1)
    ax.annotate(text, (0.01, y), xycoords=("axes fraction", "data"), xytext=(0, 3),
                textcoords="offset points", fontsize=7.5, color=INK2)


def fig_loss(data, out):
    fig, ax = plt.subplots(figsize=(6.3, 3.8))
    ds = [d for pts in data.values() for d in pts]
    ax.set_yscale("symlog", linthresh=1.0, linscale=0.6)
    for c, pts in data.items():
        col = SERIES[CONFIGS.index(c)]
        xs = sorted(pts)
        ys = [100 * pts[d]["loss"] for d in xs]
        err = [[max(0.0, y - 100 * pts[d]["ci"][0]) for d, y in zip(xs, ys)],
               [max(0.0, 100 * pts[d]["ci"][1] - y) for d, y in zip(xs, ys)]]
        ax.errorbar(xs, ys, yerr=err, color=col, linewidth=2, marker="o",
                    markersize=7, markeredgecolor=SURFACE, markeredgewidth=1.2,
                    elinewidth=1, label=LABEL[c], zorder=3)
    for thr in EDGES:
        ref_line(ax, 100 * thr, f"{100 * thr:.0f} % loss")
    ax.set_yticks([0, 1, 10, 100], ["0", "1", "10", "100 %"])
    ax.set_ylim(0, 130)
    dist_axis(ax, ds)
    ax.set_title("Voice packets lost vs distance (bars: 95 % interval)",
                 loc="left", fontsize=10)
    if len(data) > 1:
        ax.legend(frameon=False, fontsize=8, labelcolor=INK2, loc="upper left",
                  bbox_to_anchor=(0, -0.16), ncol=len(data))
    save(fig, out, "loss")


def fig_rssi(data, fits, out):
    fig, ax = plt.subplots(figsize=(6.3, 3.8))
    ds = [d for pts in data.values() for d in pts]
    hollow = False
    for c, pts in data.items():
        col = SERIES[CONFIGS.index(c)]
        ax.plot([], [], "o", markersize=7, color=col, markeredgecolor=SURFACE,
                label=LABEL[c])
        for d in sorted(pts):
            p = pts[d]
            if p["rssi"] is None:
                continue
            fitted = p["loss"] <= FIT_MAX_LOSS
            hollow |= not fitted
            if p["q"]:
                ax.plot([d, d], [p["q"][0], p["q"][2]], color=col, linewidth=1, zorder=2)
            ax.plot(d, p["rssi"], "o", markersize=7, zorder=3,
                    color=col if fitted else SURFACE,
                    markeredgecolor=SURFACE if fitted else col, markeredgewidth=1.2)
        f = fits.get(c)
        if f:
            ax.plot([f["lo"], f["hi"]],
                    [f["A"] - 10 * f["n"] * math.log10(x) for x in (f["lo"], f["hi"])],
                    color=col, linewidth=2, zorder=1)
    for c in data:
        if not c.endswith("_hsoff"):        # 2 dB apart: the labels would collide
            ref_line(ax, SENS[c], f"{LABEL[c]} sensitivity {SENS[c]:.0f} dBm (datasheet)")
    dist_axis(ax, ds)
    ax.set_ylabel("median RSSI, dBm")
    ax.set_title("Received level vs distance (bars: quartiles, lines: fit)",
                 loc="left", fontsize=10)
    if hollow:
        ax.text(1.0, -0.2, "hollow: over 5 % loss, reads high, not fitted",
                transform=ax.transAxes, ha="right", fontsize=7.5, color=MUTED)
    if len(data) > 1:
        ax.legend(frameon=False, fontsize=8, labelcolor=INK2, loc="upper right")
    save(fig, out, "rssi")


# --- report ----------------------------------------------------------------
def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    ap.add_argument("root", help="folder holding the C_* run folders (e.g. runs/)")
    ap.add_argument("--out", default="figures/field", help="output folder")
    ap.add_argument("--tx-rate", type=float, default=100.0,
                    help="packets/s the master sends (default 100, driver voice)")
    ap.add_argument("--att", type=float, default=0.0,
                    help="attenuator fitted on EACH board during the walk, dB")
    ap.add_argument("--race-att", type=float, default=3.0,
                    help="attenuator on each board on the car, dB (R22: 3)")
    a = ap.parse_args()

    warn, lines = [], []

    def out(s=""):
        print(s)
        lines.append(s)

    points = collect(a.root, a.tx_rate, warn)
    pooled = {k: pool(v) for k, v in points.items()}
    data = {c: {d: p for (cc, d, v), p in pooled.items() if cc == c and v is None}
            for c in CONFIGS}
    data = {c: pts for c, pts in data.items() if pts}
    if not data:
        for w in warn:
            print(w, file=sys.stderr)
        sys.exit(f"no usable *_slave_C_<config>_d<metres> runs in {a.root}")

    # Nothing received although a farther point works: PTT was not keyed. Left
    # in, it would become a false edge.
    for c, pts in data.items():
        for d in sorted(pts):
            if pts[d]["loss"] > 0.99 and any(pts[x]["loss"] < 0.5 for x in pts if x > d):
                warn.append(f"{LABEL[c]} {d} m: nothing received, but a farther point "
                            f"works. PTT not keyed? Left out")
                del pts[d]
    data = {c: pts for c, pts in data.items() if pts}

    builds = {r["build"] for p in pooled.values() for r in p["runs"] if r["build"]}
    if len(builds) > 1:
        warn.append(f"runs come from different commits: {', '.join(sorted(builds))}")
    if any("dirty" in b for b in builds):
        warn.append("some runs used a -dirty build")
    no_build = sum(r["build"] is None for p in pooled.values() for r in p["runs"])
    if no_build:
        warn.append(f"{no_build} run(s) logged over USB: build, PHY and rx_gain are "
                    f"taken from the tag, not confirmed by the board")

    out("# Test C: distance walk\n")
    out(f"Master fixed, {a.tx_rate:g} voice packets/s; attenuator during the walk: "
        f"{a.att:g} dB per board. Build: {', '.join(sorted(builds)) or 'not recorded'}.\n")
    rows = []
    for (c, d, v), p in sorted(pooled.items(), key=lambda kv: (
            CONFIGS.index(kv[0][0]), kv[0][2] or "", kv[0][1])):
        rs = [st.median(r["rssi"]) for r in p["runs"] if r["rssi"]]
        if len(rs) > 1 and max(rs) - min(rs) > 3:
            warn.append(f"{LABEL[c]} {d} m: repeats differ by {max(rs) - min(rs):.0f} dB "
                        f"in RSSI, something moved")
        rows.append([LABEL[c], d, v or "", len(p["runs"]), f"{100 * p['loss']:.2f}",
                     f"{100 * p['ci'][0]:.2f}…{100 * p['ci'][1]:.2f}",
                     f"{100 * p['worst']:.0f}",
                     "-" if p["rssi"] is None else f"{p['rssi']:.0f}",
                     f"{p['q'][0]:.0f}…{p['q'][2]:.0f}" if p["q"] else "-",
                     f"{p['crc_s']:.2f}"])
    out(md_table(["config", "m", "variant", "runs", "loss %", "95 %", "worst 5 s %",
                  "RSSI dBm", "quartiles", "CRC err/s"], rows))

    # -- fits and edges
    fits = {c: f for c, pts in data.items() if (f := fit_path(pts))}
    edges = {c: {t: edge(pts, t) for t in EDGES} for c, pts in data.items()}
    out("\n## Path loss and edge (measured)\n")
    out(f"RSSI = A - 10·n·log10(d), points with at most {100 * FIT_MAX_LOSS:.0f} % loss. "
        f"n = 2 is free space.\n")
    rows = []
    for c in data:
        f = fits.get(c)
        rows.append([LABEL[c]] + ([f"{f['n']:.2f}", f"{f['A']:.1f}", f"{f['sd']:.1f}", f["k"]]
                                  if f else ["-", "-", "-", "-"])
                    + [show_edge(edges[c][t]) for t in EDGES])
        for t, e in edges[c].items():
            if e.get("back"):
                warn.append(f"{LABEL[c]}: loss drops back below {100 * t:.0f} % at "
                            f"{', '.join(map(str, e['back']))} m, past the edge. Ground "
                            f"reflection or something in the way; the first crossing is used")
    out(md_table(["config", "n", "A dBm", "residual dB", "points", "edge 1 %",
                  "edge 10 %"], rows))
    out("\nEdge: first crossing, interpolated in log distance; in brackets, the two "
        "measured points around it.")

    # One exponent for every dB <-> distance conversion: same route, same antennas.
    ref = fits.get("gfsk") or fits.get("flrc") or next(iter(fits.values()), None)
    if ref is None:
        warn.append("no path loss fit (needs 3 distances with little loss): no "
                    "e.i.r.p., race edge or dB comparison")
    else:
        n = ref["n"]
        out("\n## Derived (estimates)\n")
        out(f"All conversions use n = {n:.2f} ({LABEL[next(c for c in fits if fits[c] is ref)]}).\n")
        rows = []
        for c in data:
            e = edges[c][0.01]
            if e["kind"] == "under":
                continue
            pre = "> " if e["kind"] == "over" else ""
            x = math.log10(e["d"])
            level = ref["A"] - 10 * n * x
            pl, fs = FSPL_1M + 10 * n * x, FSPL_1M + 20 * x
            eirp = [SENS[c] + p - ANT_DBI + a.att for p in (pl, fs)]
            race = e["d"] * 10 ** (-2 * (a.race_att - a.att) / (10 * n))
            off = f"{level - SENS[c]:+.0f}"
            rows.append([LABEL[c], f"{SENS[c]:.0f}", f"{level:.0f}",
                         ("< " if pre else "") + off,
                         f"{pre}{eirp[0]:.0f}", f"{pre}{eirp[1]:.0f}", f"{pre}{race:.0f} m"])
        out(md_table(["config", "sensitivity dBm (datasheet)", "RSSI at 1 % edge",
                      "offset dB", "e.i.r.p. dBm, fitted loss", "same, free space",
                      f"race edge, {a.race_att:g} dB/board"], rows))
        out("\n- e.i.r.p. = sensitivity + path loss at the 1 % edge - 2 dBi (+ the walk's "
            "attenuator). About ±6 dB: a cross-check of test A (R22: 9-10 dBm), not a "
            "replacement.")
        out("- Fitted loss assumes free space up to 1 m, then the fitted n.")
        out("- It reads LOW when the signal fades: 1 % loss then starts a few dB above the "
            "sensitivity (2.5 dB low on synthetic data with 2 dB of fading). So it can "
            "show that the R22 attenuator is too small, never that a smaller one is enough.")

        out("\n## Comparisons\n")
        said = False
        if "gfsk" in data and "flrc" in data:
            for t in EDGES:
                g, f = edges["gfsk"][t], edges["flrc"][t]
                if g["kind"] == "at" and f["kind"] in ("at", "over"):
                    s = "at least " if f["kind"] == "over" else ""
                    out(f"- FLRC vs GFSK at {100 * t:.0f} % loss: {s}{f['d'] / g['d']:.1f}× the "
                        f"distance = {s}**{10 * n * math.log10(f['d'] / g['d']):.1f} dB** "
                        f"(datasheet: 15 dB, or 13 dB against GFSK's high-sensitivity figure)")
                else:
                    out(f"- FLRC vs GFSK at {100 * t:.0f} % loss: no result, the GFSK edge "
                        f"was not reached or FLRC was already lossy at its first point")
                said = True
        for c in ("gfsk", "flrc"):
            off = data.get(c + "_hsoff", {})
            for d in sorted(set(off) & set(data.get(c, {}))):
                on_l, off_l = data[c][d]["loss"], off[d]["loss"]
                eq = dist_at_loss({x: p for x, p in data[c].items() if x >= d}, off_l)
                res = (f"**{10 * n * math.log10(eq / d):.1f} dB**" if eq else
                       "no dB figure (outside the measured loss curve)")
                out(f"- High sensitivity, {LABEL[c]}, {d} m: {100 * on_l:.1f} % loss on, "
                    f"{100 * off_l:.1f} % off → {res} (datasheet: up to 3 dB)")
                said = True
        for (c, d, v), p in sorted(pooled.items(), key=lambda kv: str(kv[0])):
            base = data.get(c, {}).get(d)
            if v and base and p["rssi"] is not None and base["rssi"] is not None:
                out(f"- '{v}', {LABEL[c]}, {d} m: RSSI {p['rssi'] - base['rssi']:+.0f} dB, "
                    f"loss {100 * base['loss']:.1f} → {100 * p['loss']:.1f} %")
                said = True
        if not said:
            out("- nothing to compare yet")

    if warn:
        out("\n## Warnings\n")
        for w in warn:
            out(f"- {w}")

    os.makedirs(a.out, exist_ok=True)
    with open(os.path.join(a.out, "field.md"), "w") as fh:
        fh.write("\n".join(lines) + "\n")
    fig_loss(data, a.out)
    fig_rssi(data, fits, a.out)
    print(f"\nwrote field.md, loss and rssi (.png/.svg) to {a.out}/")


if __name__ == "__main__":
    main()
