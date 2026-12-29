#!/usr/bin/env python3
"""
mulaw_snr.py -- how cleanly u-law carries loud and quiet voice (DECISIONS A12).

    uv run python mulaw_snr.py      (writes figures/mulaw_snr/)

Runs on the PC, no board: audio_codec.c is compiled with gcc and fed sine tones.
    theory       textbook formula for the ideal u-law curve and a sine
    codec only   AudioCodec_MuLawEncode/Decode on 16-bit samples
    whole path   12-bit ADC steps, FIR, high-pass, u-law, 12-bit DAC steps
SNR = tone power over everything that isn't the tone. 0 dB = a tone that just
fills the ADC. Real noise (preamp, buzz) is NOT in here, so this is the ceiling.

The tones avoid simple fractions of 8 kHz. At exactly 1 kHz there are only 8
different samples, and the result depends on where they happen to fall.
"""
import ctypes as C
import os
import subprocess
import tempfile

import numpy as np

from plot_matrix import INK, INK2, MUTED, SERIES, md_table, plt, save, style_axis

CORE = "../../firmware/master/Core"
OUT = "figures/mulaw_snr"
FULL = 2047                                         # ADC counts, peak
TONES = [617.3, 811.7, 1013.9, 1291.1, 1583.3]      # flat part of the pass band
LEVELS = np.arange(-60, 0.1, 1.0)


def build(tmp):
    so = f"{tmp}/codec.so"
    subprocess.run(["gcc", "-O2", "-shared", "-fPIC", f"-I{CORE}/Inc",
                    f"{CORE}/Src/audio_codec.c", "-o", so], check=True)
    lib = C.CDLL(so)
    lib.AudioCodec_MuLawDecode.restype = C.c_int16
    lib.AudioCodec_MuLawEncode.restype = C.c_uint8
    return lib


def snr(y, f, fs=8000):
    """dB, after fitting the tone (and any DC) by least squares."""
    t = np.arange(len(y)) / fs
    m = np.column_stack([np.sin(2 * np.pi * f * t), np.cos(2 * np.pi * f * t), np.ones(len(y))])
    k = np.linalg.lstsq(m, y, rcond=None)[0]
    rest = y - m @ k
    return 10 * np.log10((k[0] ** 2 + k[1] ** 2) / 2 / np.mean(rest ** 2))


def codec_only(lib, f, level, n=8000):
    x = np.round(FULL * 16 * 10 ** (level / 20) * np.sin(2 * np.pi * f * np.arange(n) / 8000))
    return snr(np.array([lib.AudioCodec_MuLawDecode(C.c_uint8(lib.AudioCodec_MuLawEncode(
        C.c_int16(int(v))))) for v in x], float), f)


def whole_path(lib, f, level, seconds=1.1):
    n = np.arange(int(16000 * seconds) // 160 * 160)
    x = np.round(2048 + FULL * 10 ** (level / 20) * np.sin(2 * np.pi * f * n / 16000))
    x = x.astype(np.uint16)
    u, d = np.empty(len(x) // 2, np.uint8), np.empty(len(x), np.uint16)
    for k in range(0, len(x), 160):
        lib.AudioCodec_EncodeFrame(x[k:].ctypes.data_as(C.c_void_p), 160,
                                   u[k // 2:].ctypes.data_as(C.c_void_p), 80)
        lib.AudioCodec_DecodeFrame(u[k // 2:].ctypes.data_as(C.c_void_p), 80,
                                   d[k:].ctypes.data_as(C.c_void_p), 160)
    return snr(d[::2][800:].astype(float), f)       # each value is played twice


def theory(level, mu=255.0):
    a = 10 ** (level / 20)                          # peak, relative to full scale
    return 10 * np.log10(3 * 256 ** 2 / np.log(1 + mu) ** 2
                         / (1 + 8 / (np.pi * mu * a) + 2 / (mu * a) ** 2))


def main():
    os.makedirs(OUT, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        lib = build(tmp)
        codec = np.array([[codec_only(lib, f, v) for f in TONES] for v in LEVELS])
        path = np.array([[whole_path(lib, f, v) for f in TONES] for v in LEVELS])
        khz = [(v, codec_only(lib, 1000.0, v)) for v in (0, -1, -2, -3, -6, -12)]
    c, p = codec.mean(1), path.mean(1)

    fig, ax = plt.subplots(figsize=(6.3, 3.3))
    ax.plot(LEVELS, theory(LEVELS), color=MUTED, linewidth=1.6, linestyle=(0, (5, 3)),
            label="theory, ideal µ-law")
    ax.plot(LEVELS, c, color=SERIES[0], linewidth=2, label="our µ-law code alone")
    ax.plot(LEVELS, p, color=SERIES[1], linewidth=2,
            label="whole digital path (12-bit ADC and DAC, filters)")
    ax.set_xlim(-60, 0)
    ax.set_ylim(0, 45)
    ax.set_xlabel("tone level, dB below a full ADC")
    ax.set_ylabel("signal to noise, dB")
    style_axis(ax, xgrid=False)
    ax.legend(frameon=False, fontsize=8, labelcolor=INK2, loc="lower right")
    fig.tight_layout()
    save(fig, OUT, "mulaw_snr")

    pick = [0, -3, -6, -11, -20, -30, -40, -50, -60]
    at = {round(v): i for i, v in enumerate(LEVELS)}
    t1 = md_table(["level, dB", "theory, dB", "codec alone, dB", "whole path, dB",
                   "spread over tones, dB"],
                  [(v, f"{theory(v):.1f}", f"{c[at[v]]:.1f}", f"{p[at[v]]:.1f}",
                    f"{path[at[v]].min():.1f}…{path[at[v]].max():.1f}") for v in pick])
    t2 = md_table(["level, dB", "codec alone at exactly 1 kHz, dB"],
                  [(v, f"{s:.1f}") for v, s in khz])
    text = ("# µ-law signal to noise vs level\n\nReal firmware code on a PC, mean of "
            f"{len(TONES)} tones, {TONES[0]:.0f}–{TONES[-1]:.0f} Hz. No analogue noise.\n\n"
            + t1 + "\n\n## Why a 1 kHz tone misleads\n\n" + t2 + "\n")
    with open(f"{OUT}/mulaw_snr.md", "w") as fh:
        fh.write(text)
    print(text)


if __name__ == "__main__":
    main()
