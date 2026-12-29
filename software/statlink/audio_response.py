#!/usr/bin/env python3
"""
audio_response.py -- frequency response of the voice path, both directions.

    uv run python audio_response.py    (writes figures/audio_response/)

Computed, not measured on the board. Part values: master schematic p.6, nominal,
except R121 = 4k7, the rework recorded in DECISIONS H12 (schematic: 1k). It may
be 10k by now: not read off the board yet. The band hardly depends on it.
Digital filters: coefficients from audio_codec.c. That file is also compiled for
the PC (gcc) and fed tones; those points are the markers in the figure.

Driver -> pit: C122/R117 high-pass, preamp (R120 || C123 over R121 + C124),
R118/C121 low-pass, ADC at 16 kHz, FIR, every second sample, 300 Hz high-pass.
Pit -> driver: 8 kHz samples held by the DAC (sinc), R123/C129 low-pass, output
capacitor C128 into R124 + the 32 ohm headset (high-pass).

Left out: microphone, headset response, PC sound card, op-amp bandwidth, and
C128 losing capacitance under its DC bias, which would move that high-pass up.

0 dB is the flat gain: preamp 1 + R120/R121, everything else 1.
Above 4 kHz the driver's curve shows how strongly a tone gets in; it comes out
folded to 8 kHz - f.
"""
import ctypes as C
import os
import re
import subprocess
import tempfile

import numpy as np

from plot_matrix import INK, INK2, MUTED, SERIES, SURFACE, md_table, plt, save, style_axis

CORE = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                    "../../firmware/master/Core")
OUT = "figures/audio_response"
R117, C122 = 100e3, 10e-9
R120, C123 = 47e3, 1e-9
R121, C124 = 4.7e3, 470e-9
R118, C121 = 330, 100e-9
R123, C129 = 1e3, 47e-9
R124, R125, C128, HEADSET = 10, 10e3, 22e-6, 32


def db(h):
    return 20 * np.log10(np.maximum(np.abs(h), 1e-6))


def lowpass(f, r, c):
    return 1 / (1 + 2j * np.pi * f * r * c)


# --- analogue ----------------------------------------------------------------
def mic_analog(f, r121=R121):
    s = 2j * np.pi * f
    couple = s * R117 * C122 / (1 + s * R117 * C122)
    zf = R120 / (1 + s * R120 * C123)
    preamp = 1 + zf / (r121 + 1 / (s * C124))
    return couple * preamp / (1 + R120 / r121) * lowpass(f, R118, C121)


# --- digital, coefficients read from the firmware ------------------------------
def coefficients():
    with open(f"{CORE}/Src/audio_codec.c") as fh:
        src = fh.read()
    taps = [int(x) for x in re.search(r"decim_taps\[DECIM_TAPS\] =\s*\{([^}]*)\}",
                                      src)[1].split(",")]
    hp = [int(re.search(rf"#define HP_{n}\s+\(?(-?\d+)", src)[1])
          for n in ("B0", "B1", "B2", "A1", "A2")]
    return np.array(taps) / 2**15, np.array(hp) / 2**14


TAPS, HP = coefficients()


def fir(f):
    z = np.exp(-2j * np.pi * np.asarray(f)[..., None] / 16000)
    return (TAPS * z ** np.arange(len(TAPS))).sum(-1)


def highpass(f):
    z = np.exp(-2j * np.pi * np.asarray(f) / 8000)      # folds above 4 kHz itself
    b0, b1, b2, a1, a2 = HP
    return (b0 + b1 * z + b2 * z**2) / (1 + a1 * z + a2 * z**2)


def hold(f):
    return np.sinc(np.asarray(f) / 8000)


def driver(f, r121=R121):
    return mic_analog(f, r121) * fir(f) * highpass(f)


def output_cap(f):
    s = 2j * np.pi * np.asarray(f)
    load = 1 / (1 / R125 + 1 / (R124 + HEADSET))
    return s * load * C128 / (1 + s * load * C128)


def pit(f):
    return hold(f) * lowpass(f, R123, C129) * output_cap(f)


# --- the real codec, compiled for the PC ----------------------------------------
def through_firmware(freqs, seconds=1.0, amp=1500):
    """Gain in dB of AudioCodec_EncodeFrame for each input tone."""
    out = []
    with tempfile.TemporaryDirectory() as tmp:
        so = f"{tmp}/codec.so"
        subprocess.run(["gcc", "-O2", "-shared", "-fPIC", f"-I{CORE}/Inc",
                        f"{CORE}/Src/audio_codec.c", "-o", so], check=True)
        lib = C.CDLL(so)
        lib.AudioCodec_MuLawDecode.restype = C.c_int16
        table = np.array([lib.AudioCodec_MuLawDecode(C.c_uint8(u)) for u in range(256)])
        for f in freqs:
            n = np.arange(int(16000 * seconds))
            x = np.round(2048 + amp * np.sin(2 * np.pi * f * n / 16000)).astype(np.uint16)
            y = np.empty(len(x) // 2, np.uint8)
            for k in range(0, len(x), 160):
                lib.AudioCodec_EncodeFrame(x[k:].ctypes.data_as(C.c_void_p), 160,
                                           y[k // 2:].ctypes.data_as(C.c_void_p), 80)
            pcm = table[y][800:] / 16                    # drop 100 ms of start-up
            t = np.arange(len(pcm)) / 8000
            fo = f if f <= 4000 else 8000 - f
            tone = 2 * abs(np.mean(pcm * np.exp(-2j * np.pi * fo * t)))
            out.append(20 * np.log10(tone / amp))
    return np.array(out)


# --- output ---------------------------------------------------------------------
def band(h, f):
    """(-3 dB below the curve's own maximum) low edge, high edge, peak frequency."""
    d = db(h(f))
    ok = f[d >= d.max() - 3]
    return ok[0], ok[-1], f[d.argmax()]


def figure(marks):
    f = np.geomspace(50, 8000, 800)
    fig, axes = plt.subplots(2, 1, figsize=(6.3, 6.2), sharex=True)
    panels = [
        ("Driver → pit: microphone input to codec",
         [("mic preamp and low-pass (analogue)", mic_analog(f)),
          ("FIR before decimation", fir(f)), ("300 Hz high-pass", np.where(f <= 4000, highpass(f), np.nan))],
         driver(f)),
        ("Pit → driver: decoded samples to headset output",
         [("DAC hold at 8 kHz", hold(f)),
          ("speaker low-pass (analogue)", lowpass(f, R123, C129)),
          ("output capacitor into 32 Ω", output_cap(f))], pit(f))]
    for ax, (title, parts, total) in zip(axes, panels):
        ax.axvspan(300, 3400, color=MUTED, alpha=0.10, linewidth=0)
        for (lab, h), c in zip(parts, SERIES):
            ax.plot(f, db(h), color=c, linewidth=1.6, label=lab)
        ax.plot(f, db(total), color=INK, linewidth=2.4, label="whole path")
        ax.axvline(4000, color=INK2, linewidth=1, linestyle=(0, (4, 3)))
        ax.set_ylim(-50, 4)
        ax.set_ylabel("gain, dB")
        ax.set_title(title, loc="left", color=INK, fontsize=10)
        style_axis(ax, xgrid=False)
        ax.tick_params(which="minor", length=0)
    fm, gm = marks
    axes[0].plot(fm, gm, "o", color=SURFACE, markeredgecolor=INK2, markersize=5,
                 zorder=5, label="FIR + high-pass, firmware code run on a PC")
    for ax in axes:
        ax.legend(frameon=False, fontsize=8, labelcolor=INK2, loc="lower center",
                  bbox_to_anchor=(0.46, 0.0))
    axes[1].text(1010, 1.2, "telephone band 300–3400 Hz", ha="center", fontsize=8,
                 color=INK2)
    axes[0].text(5500, -28, "comes out\nfolded to\n8 kHz − f", fontsize=7, color=INK2)
    axes[1].text(3850, -48, "copies of the voice\n(images) above 4 kHz", fontsize=7,
                 color=INK2, ha="right")
    axes[1].set_xscale("log")
    axes[1].set_xlim(50, 8000)
    axes[1].set_xticks([50, 100, 300, 1000, 3400, 8000],
                       ["50", "100", "300", "1000", "3400", "8000"])
    axes[1].tick_params(axis="x", pad=6)
    axes[1].set_xlabel("frequency, Hz")
    fig.tight_layout()
    save(fig, OUT, "audio_response")


def main():
    os.makedirs(OUT, exist_ok=True)
    fm = np.array([100, 200, 300, 500, 1000, 2000, 3000, 3400, 3800, 5000, 6000.])
    gm = through_firmware(fm)
    calc = db(fir(fm) * highpass(fm))
    figure((fm, gm))

    pts = np.array([100, 200, 300, 500, 1000, 2000, 3000, 3400, 4000.])
    cell = lambda h: [f"{x:.1f}" for x in db(h)]
    t1 = md_table(["stage, dB at"] + [f"{p:.0f} Hz" for p in pts], [
        ["mic analogue"] + cell(mic_analog(pts)),
        ["FIR"] + cell(fir(pts)),
        ["300 Hz high-pass"] + cell(highpass(pts)),
        ["**driver → pit**"] + cell(driver(pts)),
        ["DAC hold"] + cell(hold(pts)),
        ["speaker low-pass"] + cell(lowpass(pts, R123, C129)),
        ["output capacitor"] + cell(output_cap(pts)),
        ["**pit → driver**"] + cell(pit(pts))])
    t2 = md_table(["tone, Hz", "computed, dB", "firmware code, dB"],
                  [(f"{a:.0f}", f"{b:.1f}", f"{c:.1f}") for a, b, c in zip(fm, calc, gm)])
    ff = np.geomspace(20, 4000, 20000)
    rows = [("driver → pit, R121 = " + n, f"{1 + R120 / r:.1f}",
             *(f"{x:.0f}" for x in band(lambda q: driver(q, r), ff)))
            for n, r in (("1k (schematic)", 1e3), ("4k7 (rework, H12)", 4.7e3),
                         ("10k (possibly fitted)", 10e3),
                         ("22k (suggested, H12)", 22e3))]
    rows.append(("pit → driver", "1.0", *(f"{x:.0f}" for x in band(pit, ff))))
    t3 = md_table(["path", "preamp gain", "-3 dB from, Hz", "to, Hz", "peak at, Hz"], rows)
    ref = db(driver(np.array([1000.])))[0]
    al = np.array([4600, 5000, 6000, 7000.])
    t4 = md_table(["tone in, Hz", "comes out at, Hz", "level vs 1 kHz, dB"],
                  [(f"{a:.0f}", f"{8000 - a:.0f}", f"{b - ref:.0f}")
                   for a, b in zip(al, db(driver(al)))])
    im = np.array([1000, 2000, 3000, 3400.])
    t5 = md_table(["tone, Hz", "image at, Hz", "image vs tone, dB"],
                  [(f"{a:.0f}", f"{8000 - a:.0f}", f"{b:.0f}")
                   for a, b in zip(im, db(pit(8000 - im)) - db(pit(im)))])
    text = "\n\n".join([
        "# Voice path frequency response", "Computed from nominal part values and the "
        "firmware's coefficients; R121 = 4k7. 0 dB is the flat gain.", t1,
        "## Bandwidth (−3 dB below each curve's own peak)", t3,
        "## Digital part, checked with the real code", t2,
        "## Aliasing in the driver's path", t4,
        "## Images in the pit's voice (DAC hold)", t5]) + "\n"
    with open(f"{OUT}/audio_response.md", "w") as fh:
        fh.write(text)
    print(text)


if __name__ == "__main__":
    main()
