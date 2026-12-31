#!/usr/bin/env python3
# /// script
# requires-python = "==3.14.*"
# dependencies = ["numpy==2.6.0", "scipy==1.18.1", "matplotlib>=3.11.2", "pesq==0.0.4", "pystoi==0.4.1", "pyserial>=3.5"]
# [tool.uv]
# python-preference = "only-managed"
# ///
"""
codec_quality.py -- how the codecs sound, and what lost packets do to them (ROADMAP 4c step 3).

    uv run codec_quality.py [speech files or folders]     scores, figures/codec_quality/
    uv run codec_quality.py speech/ --listen DIR          a blind listening test instead
    uv run codec_quality.py --vote DIR --name NAME        play it and ask for the scores
    uv run codec_quality.py --votes DIR                   averages everybody's votes

Speech: WAV (any rate, first channel) or 8 kHz .raw. Without files: the test speech in the
Codec2 sources, which is good enough to try the script, not for the thesis.

The speech has to be clean: recordings without quiet pauses are refused, because PESQ needs
them. Every file is cut into pieces of 8 s at most, brought to -26 dBov and 8 kHz, encoded, has
packets taken away, and is decoded. The same seed takes away the same moments for every
codec, so they are compared on the same losses.

    random      every packet is lost with the same probability
    bursts      Gilbert model: the link is either fine or dead, dead for 60 ms on average.
                Loss is counted in time
    --trace     losses as they happened: voice packets missing in a telem_load.py run

Lost voice is replaced by
    µ-law       silence (the firmware today), or G.711 Appendix I (g711_plc.py)
    Opus        its own concealment
    Codec2      it has none: the last packet is repeated and fades by 20 % per 10 ms, as in
                Appendix I (our choice)

Scores, both against the clean 8 kHz speech:
    PESQ        ITU-T P.862 narrowband, as MOS-LQO (P.862.1): 1 bad, 4.55 the best possible.
                Codec2 is outside what P.862 was validated for (it rebuilds the voice instead
                of the waveform), so its scores may be unfair: the listening test decides
    ESTOI       intelligibility, 0 to 1

The encoders are the PC's. For Opus and Codec2 they stand in for the board's (codec_cpu.py).
"""
import argparse
import csv
import ctypes as C
import os
import subprocess
import sys
import tempfile
import wave
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")      # the workers are the parallelism
import numpy as np

from codec_air import FS, Codec2, Opus, lag_ms
from g711_plc import FADE, LATE, Plc
from plot_matrix import INK2, MUTED, SERIES, md_table, plt, save, style_axis, tight

DEMO = os.path.join(HERE, "../../firmware/codec-bench/build/_deps/codec2-src")
DEMO_FILES = ("raw/hts1.raw", "raw/kristoff.raw", "raw/ve9qrp.raw")
SLOT = FS // 100                            # losses are drawn per 10 ms
PIECE_S, REPEATS = 8, 4
RANDOM, BURST = (1, 2, 5, 10, 20), (2, 5, 10, 20)
BURST_MS = 60
PLAYER = "pw-play"
CAP = 80                                    # largest Opus packet, as in codec-bench
LEVEL = -26                                 # dBov
MAX_NOISE = -15                             # dB, quietest against loudest 10 ms (10th and 90th
                                            # percentile). Above it PESQ can't find the pauses,
                                            # lines the signals up wrong and scores at random


# --- codecs: run(x, lost) -> audio; lost(k) says whether packet k is missing ---
def mulaw_tables():
    """The firmware's own encoder and decoder as lookup tables."""
    from mulaw_snr import build
    with tempfile.TemporaryDirectory() as tmp:
        lib = build(tmp)
        enc = np.array([lib.AudioCodec_MuLawEncode(C.c_int16(v)) for v in range(-32768, 32768)])
        dec = np.array([lib.AudioCodec_MuLawDecode(C.c_uint8(v)) for v in range(256)], np.int16)
    return enc, dec


class MuLaw:
    n, tables = 80, None

    def __init__(self, conceal):
        MuLaw.tables = MuLaw.tables or mulaw_tables()
        self.conceal = conceal
        self.lag = LATE if conceal else 0

    def run(self, x, lost):
        enc, dec = self.tables
        y = dec[enc[x.astype(int) + 32768]].reshape(-1, self.n)
        gone = [lost(k) for k in range(len(y))]
        if not self.conceal:
            y[gone] = 0
            return y.ravel()
        plc = Plc()
        return np.concatenate([plc.lost() if g else plc.good(f) for f, g in zip(y, gone)])


class OpusLoss(Opus):
    def __init__(self, ms, rate, complexity, vbr=True):
        super().__init__(ms, rate)
        for req, val in ((4006, int(vbr)), (4010, complexity)):
            assert self.lib.opus_encoder_ctl(self.enc, C.c_int(req), C.c_int(val)) == 0
        self.cap = CAP if vbr else rate * ms // 8000
        self.lag = round(self.lookahead_ms * FS / 1000)

    def run(self, x, lost):
        out, pkt, pcm = [], (C.c_ubyte * self.cap)(), (C.c_int16 * self.n)()
        for k, i in enumerate(range(0, len(x), self.n)):
            size = self.lib.opus_encode(self.enc, (C.c_int16 * self.n)(*x[i:i + self.n].tolist()),
                                        self.n, pkt, self.cap)
            assert size > 0
            data, size = (None, 0) if lost(k) else (pkt, size)
            assert self.lib.opus_decode(self.dec, data, size, pcm, self.n, 0) == self.n
            out.append(np.array(pcm, np.int16))
        return np.concatenate(out)


class Codec2Loss(Codec2):
    lag = None                              # moves with the speaker: measured per piece

    def run(self, x, lost):
        out, new = [], (C.c_ubyte * self.size)()
        last, gone = None, 0                # samples since the last packet that arrived
        pcm = (C.c_int16 * self.n)()
        for k, i in enumerate(range(0, len(x), self.n)):
            self.lib.codec2_encode(self.st, new, (C.c_int16 * self.n)(*x[i:i + self.n].tolist()))
            if lost(k):
                gain = np.clip(1 - FADE * (gone + np.arange(self.n) - SLOT) / SLOT, 0, 1)
                gone += self.n
            else:
                last, gone, gain = bytes(new), 0, 1.0
            if last is None:                # nothing has arrived yet
                out.append(np.zeros(self.n, np.int16))
                continue
            self.lib.codec2_decode(self.st, pcm, (C.c_ubyte * self.size)(*last))
            out.append((np.array(pcm) * gain).astype(np.int16))
        return np.concatenate(out)


CODECS = {                                  # name: (class, arguments, in the listening test)
    "µ-law, silence (now)": (MuLaw, (False,), True),
    "µ-law, Appendix I": (MuLaw, (True,), True),
    "Opus 16k VBR 20 ms c0": (OpusLoss, (20, 16000, 0), True),
    "Opus 16k VBR 20 ms c2": (OpusLoss, (20, 16000, 2), True),
    "Opus 16k VBR 20 ms c5": (OpusLoss, (20, 16000, 5), True),
    "Opus 16k VBR 10 ms c5": (OpusLoss, (10, 16000, 5), False),
    "Opus 24k 20 ms c0": (OpusLoss, (20, 24000, 0, False), False),
    "Codec2 3200": (Codec2Loss, ("3200",), True),
    "Codec2 1300": (Codec2Loss, ("1300",), True),
    "Codec2 700C": (Codec2Loss, ("700C",), True),
}


# --- losses: True per 10 ms slot -------------------------------------------
def losses(kind, percent, slots, seed, trace=None):
    if percent == 0:
        return np.zeros(slots, bool)
    rng = np.random.default_rng(seed)
    if kind == "trace":
        return np.roll(trace, -rng.integers(len(trace)))[np.arange(slots) % len(trace)]
    if kind == "random":
        return rng.random(slots) < percent / 100
    leave = 10 / BURST_MS                   # per slot, so BURST_MS on average
    enter = leave * percent / (100 - percent)
    out, bad = np.empty(slots, bool), rng.random() < percent / 100
    for i, r in enumerate(rng.random(slots)):
        out[i] = bad
        bad = r >= leave if bad else r < enter
    return out


def load_trace(run):
    """Driver voice missing in a telem_load.py run, one entry per 10 ms."""
    from telem_load import load
    voice = load(run)[2]
    out = []
    for gap in (np.diff(voice[:, 1]).astype(int) - 1) % 256:
        out += [True] * gap + [False]
    if len(out) < 1000:
        sys.exit(f"{run}: under 10 s of voice")
    return np.array(out)


# --- speech ----------------------------------------------------------------
def read_speech(path):
    if path.endswith(".raw"):
        x, rate = np.fromfile(path, "<i2").astype(float), FS
    else:
        with wave.open(path) as w:
            if w.getsampwidth() != 2:
                sys.exit(f"{path}: needs 16-bit samples")
            rate = w.getframerate()
            x = np.frombuffer(w.readframes(w.getnframes()), "<i2")[::w.getnchannels()].astype(float)
    if rate != FS:
        from math import gcd
        from scipy.signal import resample_poly
        x = resample_poly(x, FS // gcd(FS, rate), rate // gcd(FS, rate))
    return x - x.mean()


def pieces(paths):
    """(name, int16 speech): 4 to 8 s each, whole 40 ms frames, the same level."""
    files = []
    for p in paths:
        files += sorted(os.path.join(p, f) for f in os.listdir(p)
                        if f.endswith((".wav", ".raw"))) if os.path.isdir(p) else [p]
    out = []
    for path in files:
        x = read_speech(path)
        count = max(1, round(len(x) / (PIECE_S * FS) + 0.2))
        size = min(len(x) // count, PIECE_S * FS) // 320 * 320
        for i in range(count):
            y = x[i * size:(i + 1) * size]
            if size < 4 * FS:
                print(f"{path}: under 4 s, left out", file=sys.stderr)
                break
            rms = np.sqrt((y[:size // SLOT * SLOT].reshape(-1, SLOT) ** 2).mean(1))
            noise = 20 * np.log10((np.percentile(rms, 10) + 1) / (np.percentile(rms, 90) + 1))
            if noise > MAX_NOISE:
                print(f"{path}, piece {i}: background only {-noise:.0f} dB below the speech, "
                      "left out", file=sys.stderr)
                continue
            active = np.sqrt((rms[rms > rms.max() / 20] ** 2).mean())   # without the pauses
            y = y * 32768 * 10 ** (LEVEL / 20) / active
            name = os.path.splitext(os.path.basename(path))[0]
            if len({os.path.dirname(f) for f in files}) > 1:    # the same name in two folders
                name = f"{os.path.basename(os.path.dirname(path))}/{name}"
            out.append((f"{name}_{i}", np.clip(np.round(y), -32768, 32767).astype(np.int16)))
    return out


# --- scoring ---------------------------------------------------------------
def play(codec, x, slots):
    cls, args, _ = CODECS[codec]
    c = cls(*args)
    step = c.n // SLOT
    y = c.run(x, lambda k: bool(slots[k * step]))
    return c, y


def shift(y, lag):
    return np.concatenate([y[lag:], np.zeros(lag, np.int16)])


def score(job):
    codec, name, x, conditions, trace, number, repeats = job
    from pesq import PesqError, pesq
    from pystoi import stoi
    c, clean = play(codec, x, np.zeros(len(x) // SLOT, bool))
    lag = c.lag if c.lag is not None else round(lag_ms(x, clean)[0] * FS / 1000)
    rows = []
    for kind, percent in conditions:
        for rep in range(repeats if percent else 1):
            slots = losses(kind, percent, len(x) // SLOT, (number, rep, round(percent)), trace)
            y = shift(play(codec, x, slots)[1] if percent else clean, lag)
            mos = pesq(FS, x, y, "nb", on_error=PesqError.RETURN_VALUES)
            rows.append((codec, name, kind, percent, 100 * slots[::c.n // SLOT].mean(),
                         mos if mos > 0 else np.nan, stoi(x, y, FS, extended=True)))
    return rows


# --- listening test --------------------------------------------------------
def write_wav(path, y):
    with wave.open(path, "wb") as w:
        w.setparams((1, 2, FS, 0, "NONE", ""))
        w.writeframes(y.astype("<i2").tobytes())


def listening(speech, out, count):
    """Clips under random names, and the key to them."""
    if os.path.exists(f"{out}/key.csv"):
        sys.exit(f"{out} already holds a listening test, not overwritten")
    os.makedirs(out, exist_ok=True)
    pick = [speech[i] for i in np.linspace(0, len(speech) - 1, min(count, len(speech))).astype(int)]
    clips = []
    for number, (name, x) in enumerate(pick):
        clips.append((name, "original", "none", 0, x))
        for codec, (_, _, wanted) in CODECS.items():
            if not wanted:
                continue
            for kind, percent in (("random", 0), ("random", 5), ("bursts", 10)):
                slots = losses(kind, percent, len(x) // SLOT, (number, 0, percent))
                y = play(codec, x, slots)[1].astype(float)
                if percent == 0:            # the same loudness for everyone
                    gain = np.sqrt((x.astype(float) ** 2).mean() / (y ** 2).mean())
                clips.append((name, codec, kind if percent else "none", percent,
                              np.clip(y * gain, -32768, 32767)))
    order = np.random.default_rng().permutation(len(clips))
    with open(f"{out}/key.csv", "w", newline="") as k:
        key = csv.writer(k)
        key.writerow(("clip", "speech", "codec", "loss", "percent"))
        for i, j in enumerate(order, 1):
            write_wav(f"{out}/{i:03d}.wav", clips[j][4])
            key.writerow((f"{i:03d}", *clips[j][:4]))
    seconds = sum(len(c[4]) for c in clips) / FS
    print(f"{out}: {len(clips)} clips, {seconds / 60:.0f} min. "
          "Vote with --vote, and don't open key.csv before.")


def vote(out, name):
    """Plays clip after clip, asks for a score, saves each one. Can be stopped and resumed."""
    sheet = f"{out}/votes_{name}.csv"
    clips = sorted(f[:-4] for f in os.listdir(out) if f.endswith(".wav"))
    clips = [clips[i] for i in np.random.default_rng(list(name.encode())).permutation(len(clips))]
    done = set()
    if os.path.exists(sheet):
        with open(sheet) as fh:
            done = {r[0] for r in list(csv.reader(fh))[1:]}
    else:
        with open(sheet, "w") as fh:
            fh.write("clip,score 1-5\n")
    print("How does it sound? 5 excellent, 4 good, 3 fair, 2 poor, 1 bad. "
          "Enter plays the clip again, q stops (start again to go on).")
    for clip in clips:
        if clip in done:
            continue
        answer = ""
        while answer not in ("1", "2", "3", "4", "5"):
            subprocess.run([PLAYER, f"{out}/{clip}.wav"], check=True)
            answer = input(f"{len(done) + 1}/{len(clips)}  score: ").strip()
            if answer == "q":
                return
        with open(sheet, "a") as fh:
            fh.write(f"{clip},{answer}\n")
        done.add(clip)
    print(f"done, thank you: {sheet}")


def votes(out):
    with open(f"{out}/key.csv") as fh:
        key = {r["clip"]: r for r in csv.DictReader(fh)}
    got = defaultdict(list)
    for sheet in sorted(f for f in os.listdir(out) if f.startswith("votes") and f.endswith(".csv")):
        with open(f"{out}/{sheet}") as fh:
            for clip, vote in list(csv.reader(fh))[1:]:
                if vote.strip():
                    r = key[clip]
                    got[r["codec"], f"{r['loss']} {r['percent']} %"].append(float(vote))
    if not got:
        sys.exit("no votes yet")
    print(md_table(["codec", "loss", "votes", "mean", "95 % ±"],
                   [(c, k, len(v), f"{np.mean(v):.2f}",
                     f"{1.96 * np.std(v, ddof=1) / len(v) ** 0.5:.2f}" if len(v) > 1 else "-")
                    for (c, k), v in sorted(got.items())]))


# --- output ----------------------------------------------------------------
def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("speech", nargs="*", help="WAV or .raw files, or folders of them")
    ap.add_argument("--repeats", type=int, default=REPEATS,
                    help=f"draws per loss rate and piece (default {REPEATS}; more for little speech)")
    ap.add_argument("--trace", help="telem_load.py run whose voice losses to replay")
    ap.add_argument("--listen", metavar="DIR", help="write a blind listening test")
    ap.add_argument("--clips", type=int, default=3, help="pieces of speech in it (default 3)")
    ap.add_argument("--vote", metavar="DIR", help="take a listening test")
    ap.add_argument("--name", help="who is voting, for --vote")
    ap.add_argument("--votes", metavar="DIR", help="average a filled-in listening test")
    ap.add_argument("--out", help="default figures/codec_quality, for the demo codec_quality_demo")
    a = ap.parse_args()
    if a.vote:
        if not a.name:
            ap.error("--vote needs --name")
        vote(a.vote, a.name)
        return
    if a.votes:
        votes(a.votes)
        return
    paths = [os.path.abspath(p) for p in a.speech]
    a.listen = a.listen and os.path.abspath(a.listen)
    a.out = os.path.abspath(a.out) if a.out else os.path.join(
        HERE, "figures", "codec_quality" if paths else "codec_quality_demo")
    trace = load_trace(a.trace) if a.trace else None
    os.chdir(HERE)                                      # mulaw_snr finds the firmware from here
    demo = not paths
    speech = pieces(paths or [os.path.join(DEMO, f) for f in DEMO_FILES])
    if not speech:
        sys.exit("no speech")
    if a.listen:
        listening(speech, a.listen, a.clips)
        return

    conditions = [("random", 0), *(("random", p) for p in RANDOM), *(("bursts", p) for p in BURST)]
    if trace is not None:
        conditions.append(("trace", round(100 * trace.mean(), 1)))
    jobs = [(codec, name, x, conditions, trace, i, a.repeats)
            for codec in CODECS for i, (name, x) in enumerate(speech)]
    with ProcessPoolExecutor(max(1, (os.cpu_count() or 2) // 2)) as pool:
        rows = [r for part in pool.map(score, jobs) for r in part]

    failed = sum(np.isnan(r[5]) for r in rows)
    if failed:
        print(f"PESQ failed on {failed} of {len(rows)}, left out of the means", file=sys.stderr)

    os.makedirs(a.out, exist_ok=True)
    with open(f"{a.out}/scores.csv", "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(("codec", "speech", "loss", "percent", "packets_lost_pct", "pesq", "estoi"))
        w.writerows((*r[:4], *(f"{v:.3f}" for v in r[4:])) for r in rows)

    cell = defaultdict(list)                            # one value per piece of speech
    for codec, name, kind, percent, _, p, s in rows:
        cell[codec, kind, percent, name].append((p, s))
    mean = {}
    for codec in CODECS:
        for kind, percent in conditions:
            v = np.array([np.nanmean(cell[codec, kind, percent, n], 0) for n, _ in speech])
            mean[codec, kind, percent] = (*np.nanmean(v, 0), np.nanmin(v[:, 0]))
    head = ["codec", "no loss", *(f"{k} {p} %" for k, p in conditions[1:])]
    tables = [md_table(head, [(c, *(f"{mean[c, k, p][i]:.{d}f}" for k, p in conditions))
                              for c in CODECS]) for i, d in ((0, 2), (1, 2), (2, 2))]
    text = f"""# Codec quality and packet loss

{len(speech)} pieces of speech, {sum(len(x) for _, x in speech) / FS:.0f} s in all\
{' (**the demo speech from the Codec2 sources, not for the thesis**)' if demo else ''}: \
{', '.join(n for n, _ in speech)}. Every loss rate drawn {a.repeats} times per piece. Bursts: \
{BURST_MS} ms on average.

## PESQ (MOS-LQO, 1 to 4.55), mean

{tables[0]}

Codec2 is outside what PESQ was validated for; the listening test decides about it.

## PESQ of the worst piece of speech

{tables[2]}

## ESTOI (intelligibility, 0 to 1), mean

{tables[1]}
"""
    with open(f"{a.out}/codec_quality.md", "w") as fh:
        fh.write(text)
    print(text)

    lines = (("µ-law, silence (now)", SERIES[0], "--"), ("µ-law, Appendix I", SERIES[0], "-"),
             ("Opus 16k VBR 20 ms c5", SERIES[1], "-"), ("Codec2 3200", SERIES[2], "-"),
             ("Codec2 1300", SERIES[2], "--"))
    fig, axes = plt.subplots(2, 2, figsize=(7.2, 5.4), sharex="col", sharey="row")
    for col, (kind, rates, title) in enumerate((("random", RANDOM, "single packets"),
                                                ("bursts", BURST, f"bursts, {BURST_MS} ms on average"))):
        for row, label in enumerate(("PESQ (MOS-LQO)", "ESTOI")):
            ax = axes[row, col]
            for codec, color, dash in lines:
                ax.plot((0, *rates), [mean[codec, "random", 0][row],
                                      *(mean[codec, kind, p][row] for p in rates)],
                        dash, marker="o", ms=3.5, lw=1.8, color=color, label=codec)
            style_axis(ax, xgrid=False)
            if col == 0:
                ax.set_ylabel(label)
            if row == 0:
                ax.set_title(title, fontsize=9, color=INK2)
                ax.set_ylim(1, 4.6)
            else:
                ax.set_xlabel("voice lost, %")
                ax.set_ylim(0, 1)
    fig.legend(*axes[0, 0].get_legend_handles_labels(), frameon=False, ncols=3, fontsize=8, handlelength=4,
               labelcolor=INK2, loc="upper center")
    tight(fig, rect=(0, 0, 1, 0.91))
    save(fig, a.out, "codec_quality")


if __name__ == "__main__":
    main()
