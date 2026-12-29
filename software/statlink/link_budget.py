#!/usr/bin/env python3
"""
link_budget.py -- link budget of the race fit, GFSK vs FLRC (DECISIONS R28).

    uv run python link_budget.py [--distance 200] [--out figures/link_budget]

COMPUTED, not measured: no range test exists yet. After the distance walk,
field.py gives the real edge and path loss exponent; compare them with the
"bare antennas" rows here.

Where the numbers come from:
    conducted power at setting -18   measured relatively, test A (R22), +-2 dB
    antenna gain, sensitivity        datasheets (same constants as field.py)
    attenuator                       R22; it sits in the receive path too
    path loss                        model: free space (n = 2), and n = 3 from
                                     1 m on as a guess for near the ground
    fade margin                      estimate
Both directions are the same: identical radio, antenna and attenuator.

Left out: interference (Wi-Fi at events), body and car shadowing, antenna
orientation. The datasheet's sensitivity is for 10-byte packets; our 84-byte
voice packets need roughly 1 dB more for the same 1 % loss (estimate).
"""
import argparse
import os

import numpy as np

from field import ANT_DBI, FSPL_1M, SENS
from plot_matrix import INK, INK2, MUTED, SERIES, md_table, plt, save, style_axis

SETTING = -18.0         # SX1281 output, dBm
CONDUCTED = 7.5         # dBm at the module's connector: 26.5 (manual) - 19 (R22)
ATT = 3.0               # dB per board
FADE = 15.0             # dB kept in hand
LAP_MAX_M = 500         # FS Rules D 7.1.2: ~1 km lap, so no two points are farther
MODELS = [("free space, n = 2", 2.0, "-"), ("near ground, n = 3", 3.0, (0, (5, 3)))]
PHYS = [("GFSK 1 Mb/s", SENS["gfsk"], SERIES[0]),
        ("FLRC 650 kb/s", SENS["flrc"], SERIES[1])]


def path_loss(d, n):
    return FSPL_1M + 10 * n * np.log10(d)


def received(d, n, att):
    """dBm at the receiving module's connector."""
    return CONDUCTED - att + ANT_DBI - path_loss(d, n) + ANT_DBI - att


def reach(sens, n, att, margin):
    """Distance at which exactly `margin` dB are left."""
    return 10 ** ((received(1, n, att) - sens - margin) / (10 * n))


def steps(d):
    return [("power amplifier", CONDUCTED - SETTING),
            ("attenuator, sender", -ATT), ("antenna, sender", ANT_DBI),
            (f"free space, {d:g} m", -path_loss(d, 2.0)),
            ("antenna, receiver", ANT_DBI), ("attenuator, receiver", -ATT)]


def fig_waterfall(d, out):
    fig, ax = plt.subplots(figsize=(6.3, 3.5))
    names, y, level = ["SX1281 output"], 0, SETTING
    ax.plot([level], [0], "o", color=INK, markersize=6)
    ax.text(level + 2.5, 0, f"−{-level:.0f} dBm", va="center", fontsize=8, color=INK)
    for name, step in steps(d):
        y += 1
        names.append(name)
        ax.plot([level, level], [y - 0.75, y - 0.25], color=MUTED, linewidth=0.8, zorder=1)
        lo, hi = sorted((level, level + step))
        ax.barh(y, hi - lo, left=lo, height=0.5, color=INK2 if step > 0 else MUTED)
        level += step
        note = f"{step:+.1f} dB".replace("-", "−")
        if name.startswith("antenna, sender"):
            note += f"  (e.i.r.p. {level:.1f} dBm)"
        ax.text(hi + 2, y, note, va="center", fontsize=8, color=INK)
    y += 1
    names.append("level at the receiver")
    ax.plot([level, level], [y - 0.75, y + 0.75], color=MUTED, linewidth=0.8, zorder=1)
    ax.plot([level], [y], "o", color=INK, markersize=6)
    ax.text(level + 2.5, y, f"{level:.1f} dBm".replace("-", "−"), va="center",
            fontsize=8, color=INK)
    for name, sens, colour in PHYS:
        y += 1
        names.append(f"margin, {name}")
        ax.barh(y, level - sens, left=sens, height=0.5, color=colour)
        ax.text(level + 2, y, f"{level - sens:.1f} dB above {sens:.0f} dBm".replace("-", "−"),
                va="center", fontsize=8, color=INK)
    ax.set_yticks(range(len(names)), names, fontsize=8)
    ax.invert_yaxis()
    ax.set_xlim(-108, 60)
    ax.set_xticks(range(-100, 21, 20), [str(v).replace("-", "−") for v in range(-100, 21, 20)])
    ax.set_xlabel("signal level, dBm", loc="left")
    style_axis(ax)
    fig.tight_layout()
    save(fig, out, "waterfall")


def fig_margin(out):
    d = np.geomspace(10, 3000, 400)
    fig, ax = plt.subplots(figsize=(6.3, 3.4))
    ax.axvspan(10, LAP_MAX_M, color=MUTED, alpha=0.10, linewidth=0)
    for name, sens, colour in PHYS:
        for model, n, dash in MODELS:
            ax.plot(d, received(d, n, ATT) - sens, color=colour, linestyle=dash,
                    linewidth=2, label=f"{name}, {model}")
    ax.axhline(0, color=INK, linewidth=1)
    ax.axhline(FADE, color=INK2, linewidth=1, linestyle=(0, (2, 2)))
    ax.text(10.6, -3.4, "0 dB = 1 % packet loss", fontsize=8, color=INK2)
    ax.text(2900, FADE + 0.8, f"{FADE:.0f} dB kept for fading", ha="right", fontsize=8,
            color=INK2)
    ax.text(LAP_MAX_M * 0.96, 46, "farthest apart on a 1 km lap: 500 m", ha="right",
            fontsize=8, color=INK2)
    ax.set_xscale("log")
    ax.set_xlim(10, 3000)
    ax.set_ylim(-10, 50)
    ax.set_xticks([10, 30, 100, 300, 1000, 3000], ["10", "30", "100", "300", "1000", "3000"])
    ax.set_xlabel("distance, m")
    ax.set_ylabel("margin, dB")
    style_axis(ax, xgrid=False)
    ax.tick_params(which="minor", length=0)
    ax.legend(frameon=False, fontsize=8, labelcolor=INK2, loc="lower center",
              bbox_to_anchor=(0.5, 1.0), ncol=2)
    fig.tight_layout()
    save(fig, out, "margin")


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--distance", type=float, default=200, help="for the waterfall, m")
    ap.add_argument("--out", default="figures/link_budget")
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    fig_waterfall(a.distance, a.out)
    fig_margin(a.out)

    level, rows = SETTING, [("SX1281 output", "", f"{SETTING:.1f}")]
    for name, step in steps(a.distance):
        level += step
        rows.append((name, f"{step:+.1f}", f"{level:.1f}"))
    assert abs(level - received(a.distance, 2.0, ATT)) < 1e-9
    rows += [(f"margin, {n} ({s:.0f} dBm)", f"{level - s:.1f}", "") for n, s, _ in PHYS]
    t1 = md_table(["stage", "dB", "level, dBm"], rows)
    t2 = md_table(["fit", "PHY", "path loss model", "1 % loss at, m",
                   f"with {FADE:.0f} dB in hand, m"],
                  [(fit, p, m, f"{reach(s, n, att, 0):.0f}", f"{reach(s, n, att, FADE):.0f}")
                   for fit, att in ((f"race, {ATT:.0f} dB per board", ATT),
                                    ("bare antennas (the walk)", 0.0))
                   for p, s, _ in PHYS for m, n, _ in MODELS])
    text = "\n\n".join([
        "# Link budget", f"Computed. Waterfall at {a.distance:g} m in free space; the "
        "distance is an assumption.", t1, "## Reach", t2,
        "The conducted power is known to ±2 dB, which alone moves every distance by "
        "×/÷ 1.26 (n = 2) or 1.17 (n = 3)."]) + "\n"
    with open(os.path.join(a.out, "link_budget.md"), "w") as fh:
        fh.write(text)
    print(text)


if __name__ == "__main__":
    main()
