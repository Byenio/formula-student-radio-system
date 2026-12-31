#!/usr/bin/env python3
"""
codec_air.py -- what a voice codec costs on this link: bitrate, airtime, delay.

    uv run python codec_air.py      (writes figures/codec/)

Step 1 of the codec comparison (ROADMAP 4c), no hardware and no speech needed.
Quality and loss behaviour are NOT here: they need recorded speech.

Where each number comes from:
  bytes per frame  the real libraries (system libopus and libcodec2, through
                   ctypes), one codec frame per radio packet
  on air           SX1280 datasheet Rev 3.3 packet formats (FLRC: 7.3.4) with the
                   settings in e28_radio.c. TX_EXTRA_MS on top is measured: it is
                   what radio.airtime read above the formula, the same on both PHYs
  telemetry        measured share of time on air, S4 (airtime.py)
  delay            frame length + lag. The lag is measured by running synthetic
                   voice-like signals through encoder and decoder: median of
                   SEEDS signals, with the range, because Codec2 rebuilds the
                   voice instead of the waveform and its lag moves with the
                   signal. Codec only: no airtime, CPU time or buffers

Duty cycle is the transmitter's on-time. EN 300 328 V2.2.2, 4.3.2.5.2 defines
medium utilisation as MU = (Pout / 100 mW) x duty cycle, so MU is NOT the duty
cycle: at 10 dBm e.i.r.p. it is a tenth of it. The MU limit (10 %) applies from
10 dBm e.i.r.p. up.
"""
import ctypes as C
import math
import os
from concurrent.futures import ProcessPoolExecutor

os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")  # the workers are the parallelism
import numpy as np

from plot_matrix import INK, INK2, SERIES, SURFACE, md_table, plt, save, style_axis, tight

FS = 8000
HEADER = 4                          # link header, bytes
TX_EXTRA_MS = 0.212                 # measured 0.980 (GFSK, fa885d3) and 1.800
                                    # (FLRC, db668cd0) minus the formula below
TELEM = {"GFSK": 4.0, "FLRC": 7.2}  # % of time on air, S4, measured
OUT = "figures/codec"
SEEDS = range(1, 9)


# --- radio -----------------------------------------------------------------
def on_air_ms(phy, payload):
    """Pure time on air of one packet with this many payload bytes."""
    n = HEADER + payload
    if phy == "GFSK":               # 1 Mb/s: preamble, sync, length, data, CRC
        return (32 + 40 + 8 + 8 * n + 16) / 1000
    n = max(n, 6)                   # FLRC minimum, the firmware pads to it
    coded = math.ceil((16 + 8 * n + 16 + 6) * 4 / 3)            # CR 3/4
    return (32 + 21 + 32 + coded) / 650


def duty(phy, payload, frame_ms):
    return 100 * (on_air_ms(phy, payload) + TX_EXTRA_MS) / frame_ms


# --- codecs ----------------------------------------------------------------
class MuLaw:
    """Payload and timing only: G.711 is sample by sample, so its lag is 0."""

    def __init__(self, frame_ms):
        self.n = FS * frame_ms // 1000

    def run(self, x):
        x = x.astype(float)                         # int16 would overflow below
        y = np.sign(x) * np.log1p(255 * np.abs(x) / 32768) / np.log(256)
        y = np.round(y * 127) / 127
        out = np.sign(y) * (256 ** np.abs(y) - 1) / 255 * 32768
        return out.astype(np.int16), {self.n}


class Opus:
    VOIP, LOWDELAY = 2048, 2051     # opus_defines.h
    lib = None

    def __init__(self, frame_ms, bitrate, app=VOIP):
        if Opus.lib is None:
            lib = Opus.lib = C.CDLL("libopus.so.0")
            lib.opus_get_version_string.restype = C.c_char_p
            lib.opus_encoder_create.restype = C.c_void_p
            lib.opus_decoder_create.restype = C.c_void_p
        self.n = FS * frame_ms // 1000
        err = C.c_int()
        self.enc = C.c_void_p(self.lib.opus_encoder_create(FS, 1, app, C.byref(err)))
        assert err.value == 0
        self.dec = C.c_void_p(self.lib.opus_decoder_create(FS, 1, C.byref(err)))
        assert err.value == 0
        for req, val in ((4002, bitrate), (4006, 0)):           # bitrate, VBR off
            assert self.lib.opus_encoder_ctl(self.enc, C.c_int(req), C.c_int(val)) == 0
        look = C.c_int32()
        assert self.lib.opus_encoder_ctl(self.enc, C.c_int(4027), C.byref(look)) == 0
        self.lookahead_ms = 1000 * look.value / FS              # what the library says

    def run(self, x):
        out, sizes = [], set()
        pkt, pcm = (C.c_ubyte * 1500)(), (C.c_int16 * self.n)()
        for i in range(0, len(x) - self.n + 1, self.n):
            frame = (C.c_int16 * self.n)(*x[i:i + self.n].tolist())
            size = self.lib.opus_encode(self.enc, frame, self.n, pkt, 1500)
            assert size > 0
            sizes.add(size)
            assert self.lib.opus_decode(self.dec, pkt, size, pcm, self.n, 0) == self.n
            out.append(np.array(pcm, dtype=np.int16))
        return np.concatenate(out), sizes


class Codec2:
    MODES = {"3200": 0, "2400": 1, "1300": 4, "700C": 8}        # codec2.h
    lib = None

    def __init__(self, mode):
        if Codec2.lib is None:
            Codec2.lib = C.CDLL("libcodec2.so.1.2")
            Codec2.lib.codec2_create.restype = C.c_void_p
        self.st = C.c_void_p(self.lib.codec2_create(self.MODES[mode]))
        assert self.st.value
        self.n = self.lib.codec2_samples_per_frame(self.st)
        self.size = self.lib.codec2_bytes_per_frame(self.st)

    def run(self, x):
        out = []
        bits, pcm = (C.c_ubyte * self.size)(), (C.c_int16 * self.n)()
        for i in range(0, len(x) - self.n + 1, self.n):
            frame = (C.c_int16 * self.n)(*x[i:i + self.n].tolist())
            self.lib.codec2_encode(self.st, bits, frame)
            self.lib.codec2_decode(self.st, pcm, bits)
            out.append(np.array(pcm, dtype=np.int16))
        return np.concatenate(out), {self.size}


# --- lag -------------------------------------------------------------------
def voice_like(seed, seconds=20):
    """Voiced syllables: gliding pitch, three formants, soft on and off."""
    rng = np.random.default_rng(seed)
    x = np.zeros(seconds * FS)
    i = FS // 4
    while i < len(x) - FS // 2:
        n = int(FS * rng.uniform(0.08, 0.25))
        t = np.arange(n) / FS
        phase = 2 * np.pi * np.cumsum(rng.uniform(95, 180) * (1 + rng.uniform(-1, 1) * t)) / FS
        formants = (rng.uniform(300, 800), rng.uniform(900, 2200), rng.uniform(2300, 3200))
        s = np.zeros(n)
        for k in range(1, 20):
            f = k * 140
            s += sum(g / (1 + ((f - c) / 120) ** 2)
                     for c, g in zip(formants, (1, .5, .25))) * np.sin(k * phase)
        x[i:i + n] += s * np.sin(np.pi * t * FS / n) ** 0.5 * rng.uniform(0.3, 1)
        i += n + int(FS * rng.uniform(0.04, 0.2))
    x += rng.normal(0, 1e-3, len(x))
    return (x / np.abs(x).max() * 12000).astype(np.int16)


def envelope(x):
    """10 ms power envelope, square root. Codec2 doesn't keep the waveform."""
    w = np.hanning(FS // 100 + 1)
    return np.sqrt(np.convolve(x.astype(float) ** 2, w / w.sum(), "same"))


def lag_ms(x, y):
    """(lag, correlation there): normalised cross-correlation, 0 to 100 ms."""
    n = min(len(x), len(y))
    a, b = envelope(x[:n]), envelope(y[:n])
    a, b = a - a.mean(), b - b.mean()
    k = np.arange(FS // 10)
    size = 2 ** math.ceil(math.log2(2 * n))
    dot = np.fft.irfft(np.conj(np.fft.rfft(a, size)) * np.fft.rfft(b, size), size)[k]
    ea, eb = np.cumsum(a * a), np.cumsum(b * b)     # energy of a[:n-k] and b[k:]
    c = dot / np.sqrt(ea[n - 1 - k] * (eb[-1] - np.where(k > 0, eb[k - 1], 0)))
    i = int(np.argmax(c))
    return 1000 * i / FS, c[i]


# --- table -----------------------------------------------------------------
CASES = [("µ-law, 10 ms (now)", MuLaw, (10,)),
         ("µ-law, 20 ms", MuLaw, (20,)),
         ("Opus 24k, 20 ms", Opus, (20, 24000)),
         ("Opus 16k, 20 ms", Opus, (20, 16000)),
         ("Opus 12k, 20 ms", Opus, (20, 12000)),
         ("Opus 16k, 10 ms", Opus, (10, 16000)),
         ("Opus 32k low-delay, 10 ms", Opus, (10, 32000, Opus.LOWDELAY)),
         ("Codec2 3200, 20 ms", Codec2, ("3200",)),
         ("Codec2 2400, 20 ms", Codec2, ("2400",)),
         ("Codec2 1300, 40 ms", Codec2, ("1300",)),
         ("Codec2 700C, 40 ms", Codec2, ("700C",))]


def measure(case):
    name, cls, args = case
    lags, matches, sizes = [], [], set()
    for seed in SEEDS:
        codec = cls(*args)                          # fresh state for every signal
        x = voice_like(seed)
        y, got = codec.run(x)
        lag, match = lag_ms(x, y)
        lags.append(lag)
        matches.append(match)
        sizes |= got
    size, = sizes                                   # constant bitrate or it raises
    frame = 1000 * codec.n / FS
    return dict(name=name, size=size, frame=frame, lag=float(np.median(lags)),
                lags=(min(lags), max(lags)), match=min(matches),
                look=getattr(codec, "lookahead_ms", None),
                kbps=8 * size / frame, air_kbps=8 * (size + HEADER) / frame,
                air={p: on_air_ms(p, size) for p in TELEM},
                duty={p: duty(p, size, frame) for p in TELEM})


if __name__ == "__main__":
    with ProcessPoolExecutor(max(1, min(len(CASES), (os.cpu_count() or 2) // 2))) as pool:
        rows = list(pool.map(measure, CASES))
    Opus(20, 16000)                                 # loads the library, for its version

    air = md_table(
        ["codec", "payload B", "codec kb/s", "with header kb/s", "packets/s",
         "GFSK ms/packet", "FLRC ms/packet", "GFSK on air %", "FLRC on air %",
         "GFSK +telem %", "FLRC +telem %"],
        [(r["name"], r["size"], f"{r['kbps']:.1f}", f"{r['air_kbps']:.1f}",
          f"{1000 / r['frame']:.0f}", f"{r['air']['GFSK']:.2f}", f"{r['air']['FLRC']:.2f}",
          *(f"{r['duty'][p]:.1f}" for p in TELEM),
          *(f"{r['duty'][p] + TELEM[p]:.1f}" for p in TELEM)) for r in rows])
    delay = md_table(
        ["codec", "frame ms", "lag ms (median)", "lag range", "worst envelope match",
         "lookahead ms (library)", "codec delay ms", "vs now ms", "speech lost per packet ms"],
        [(r["name"], f"{r['frame']:.0f}", f"{r['lag']:.1f}",
          f"{r['lags'][0]:.1f}…{r['lags'][1]:.1f}", f"{r['match']:.3f}",
          "-" if r["look"] is None else f"{r['look']:.1f}", f"{r['frame'] + r['lag']:.1f}",
          f"{r['frame'] + r['lag'] - rows[0]['frame'] - rows[0]['lag']:+.1f}",
          f"{r['frame']:.0f}") for r in rows])

    def mu(d, dbm):
        return 10 ** (dbm / 10) / 100 * d

    law = md_table(
        ["codec + telemetry, FLRC", "on air %", "MU at 10 dBm %", "MU at 20 dBm %",
         "MU reaches 10 % at dBm e.i.r.p."],
        [(r["name"], f"{d:.1f}", f"{mu(d, 10):.1f}", f"{mu(d, 20):.1f}",
          f"{10 * math.log10(1000 / d):.1f}" if d > 10 else "never (limit is 20)")
         for r in rows for d in [r["duty"]["FLRC"] + TELEM["FLRC"]]])

    os.makedirs(OUT, exist_ok=True)
    text = (f"# Codec cost on the link\n\n{Opus.lib.opus_get_version_string().decode()}, "
            "libcodec2.so.1.2, 8 kHz, constant bitrate, one codec frame per packet.\n\n"
            f"## Airtime\n\nms/packet is pure on-air (formula); the % columns add the measured "
            f"{TX_EXTRA_MS} ms per packet.\n\n{air}\n\n## Delay (codec only)\n\n{delay}\n\n"
            f"## EN 300 328 medium utilisation, worst PHY\n\n{law}\n")
    with open(f"{OUT}/codec_air.md", "w") as fh:
        fh.write(text)
    print(text)

    fig, axes = plt.subplots(1, 2, figsize=(6.3, 4.4), sharey=True,
                             gridspec_kw=dict(width_ratios=[1.25, 1]))
    pos = np.arange(len(rows))
    for i, p in enumerate(TELEM):
        vals = [r["duty"][p] for r in rows]
        axes[0].barh(pos + (i - 0.5) * 0.4, vals, height=0.36, color=SERIES[i],
                     edgecolor=SURFACE, label={"GFSK": "GFSK 1 Mb/s", "FLRC": "FLRC 650 kb/s"}[p])
        for y, v in zip(pos + (i - 0.5) * 0.4, vals):
            axes[0].annotate(f"{v:.1f}", (v, y), xytext=(2, 0), textcoords="offset points",
                             va="center", fontsize=7, color=INK)
    frame = np.array([r["frame"] for r in rows])
    lag = np.array([r["lag"] for r in rows])
    axes[1].barh(pos, frame, height=0.6, color=SERIES[2], edgecolor=SURFACE, label="Frame")
    axes[1].barh(pos, lag, left=frame, height=0.6, color=SERIES[3], edgecolor=SURFACE,
                 label="Codec lag")
    for y, v in zip(pos, frame + lag):
        axes[1].annotate(f"{math.floor(v + 0.5)}", (v, y), xytext=(2, 0), textcoords="offset points",
                         va="center", fontsize=7, color=INK)
    axes[0].set_yticks(pos, [r["name"] for r in rows], color=INK2)
    axes[0].invert_yaxis()
    axes[0].set_xlim(0, 21)
    axes[1].set_xlim(0, 1.15 * (frame + lag).max())
    axes[0].set_title("Voice, share of time on air, %", loc="left", color=INK, fontsize=9)
    axes[1].set_title("Codec delay, ms", loc="left", color=INK, fontsize=9)
    for ax in axes:
        style_axis(ax)
    tight(fig, rect=(0, 0.06, 1, 1))
    for ax, x0 in zip(axes, (0.45, 0.82)):
        fig.legend(*ax.get_legend_handles_labels(), frameon=False, ncol=2, fontsize=8,
                   labelcolor=INK2, loc="lower center", bbox_to_anchor=(x0, 0))
    save(fig, OUT, "codec_air")
