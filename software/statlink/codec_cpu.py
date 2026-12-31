#!/usr/bin/env python3
"""
codec_cpu.py -- CPU, stack, RAM and flash of the voice codecs on the G491.

    uv run python codec_cpu.py /dev/ttyACM1        record one pass, then analyse
    uv run python codec_cpu.py runs_codec/<run>    analyse a recorded run

Step 2 of the codec comparison (ROADMAP 4c). The master board runs
firmware/codec-bench, which times every encode and decode call with the cycle
counter, interrupts off, and prints one line per frame (format: its main.c). The
bench repeats for ever; this waits for a pass to begin and records that one.
The run folder keeps the lines as received (raw.txt). Writes figures/codec_cpu/.

Where each number comes from:
  time, stack, state   measured on the board. Time is the codec alone; in the
                       radio firmware interrupts come on top
  flash                linker: the size_* images of codec-bench, each with one
                       codec, minus the one with none. Read when a run is
                       recorded and kept in its flash.json
  check                the packets the board made are decoded again by the PC's
                       own libopus/libcodec2 and compared with what the board
                       decoded, so a fast but broken codec can't pass. The PC's
                       encoders get the same speech too, to see whether they can
                       stand in for the board's in a listening test
"""
import argparse
import ctypes as C
import glob
import json
import os
import re
import subprocess
import sys
import time
from collections import defaultdict
from functools import reduce

import numpy as np

from codec_air import Codec2, Opus, lag_ms
from plot_matrix import INK, INK2, SERIES, SURFACE, md_table, plt, save, style_axis, tight

HERE = os.path.dirname(os.path.abspath(__file__))
BUILD = os.path.join(HERE, "../../firmware/codec-bench/build")
SPEECH, NOISE, SILENCE, LOSS = range(4)
CLOCK, WAIT_STATES = 170_000_000, 4             # the master's
FIRMWARE_US = {"encode": 128.0, "decode": 11.7} # µ-law means in the radio
                                                # firmware, figures/sections
FREE_RAM = 112 * 1024 - 50428                   # master bf1a02e2, DECISIONS S11
HEAP_SPARE = 18432                              # of its FreeRTOS heap, never used


# --- record ----------------------------------------------------------------
def flash_sizes(build_type):
    """{variant: bytes of flash more than the image without a codec}."""
    size = {}
    for elf in glob.glob(os.path.join(BUILD, build_type, "size_*.elf")):
        text, data = subprocess.run(["arm-none-eabi-size", elf], capture_output=True,
                                    text=True, check=True).stdout.split("\n")[1].split()[:2]
        size[os.path.basename(elf)[5:-4]] = int(text) + int(data)
    if "none" not in size:
        sys.exit(f"no size_* images in {BUILD}/{build_type}: build codec-bench first")
    none = size.pop("none")
    return {k: v - none for k, v in sorted(size.items())}


def record(port, tag):
    import serial
    lines, started, quiet = [], False, time.monotonic()
    with serial.Serial(port, 1_000_000, timeout=0.5) as ser:
        ser.reset_input_buffer()
        ser.readline()                          # probably half a line
        print("waiting for a pass to begin (reset the board to start one now) ...",
              flush=True)
        while True:
            ln = ser.readline().decode("ascii", "replace")
            if re.match(r"[BCTPDSEX],.*\*[0-9a-f]{2}$", ln.strip()):
                quiet = time.monotonic()
            elif time.monotonic() - quiet > 10:
                sys.exit("10 s without bench data: right port? is codec-bench flashed?")
            if ln.startswith("X,"):
                sys.exit(f"the bench stopped: {ln.strip()}")
            if ln.startswith("B,"):
                started, lines = True, []
                print("recording", ln.strip(), flush=True)
            if started and ln:
                lines.append(ln)
                if ln.startswith("E,"):
                    break
    build_type = lines[0].split(",")[3]
    run = os.path.join("runs_codec", f"{time.strftime('%Y%m%d-%H%M%S')}_{tag}")
    os.makedirs(run)
    with open(f"{run}/raw.txt", "w", newline="") as fh:
        fh.writelines(lines)
    with open(f"{run}/flash.json", "w") as fh:
        json.dump(flash_sizes(build_type), fh, indent=2)
    print("saved", run)
    return run


# --- parse -----------------------------------------------------------------
def parse(run):
    head, cases = None, {}
    cost = defaultdict(list)                    # (case, signal): [(enc, dec, bytes)]
    summary, packets, audio = {}, defaultdict(list), defaultdict(list)
    ended = False
    with open(f"{run}/raw.txt") as fh:
        for nr, ln in enumerate(fh, 1):
            body, star, check = ln.strip().rpartition("*")
            if not star or reduce(lambda a, b: a ^ b, body.encode(), 0) != int(check, 16):
                sys.exit(f"raw.txt line {nr} is damaged: record again")
            kind, *f = body.split(",")
            if kind == "B":
                head = dict(git=f[1], type=f[2], clock=int(f[3]), acr=int(f[4]), gcc=f[5])
            elif kind == "C":
                cases[int(f[0])] = dict(name=f[1], n=int(f[2]), size=int(f[3]),
                                        dump=f[4] == "1", loss=f[5] == "1")
            elif kind == "T":
                key = int(f[0]), int(f[1])
                if int(f[2]) != len(cost[key]):
                    sys.exit(f"raw.txt line {nr}: a frame is missing, record again")
                cost[key].append(tuple(map(int, f[3:6])))
            elif kind == "P":
                packets[int(f[0])].append(bytes.fromhex(f[2]))
            elif kind == "D":
                audio[int(f[0])].append(np.frombuffer(bytes.fromhex(f[2]), "<i2"))
            elif kind == "S":
                v = list(map(int, f[:9]))
                summary[v[0], v[1]] = dict(frames=v[2], stack=v[3:6], state=v[6] + v[7],
                                           errors=v[8], crc=f[9])
            elif kind == "E":
                ended = True
            else:
                sys.exit(f"raw.txt line {nr}: {body}")
    want = {(c, s) for c in cases for s in range(4) if s != LOSS or cases[c]["loss"]}
    if not ended or set(summary) != want:
        sys.exit("raw.txt is not one complete pass")
    for key, s in summary.items():
        if len(cost[key]) != s["frames"]:
            sys.exit(f"case {key}: {len(cost[key])} frames of {s['frames']}")
        if s["errors"]:
            sys.exit(f"{cases[key[0]]['name']}, signal {key[1]}: {s['errors']} codec errors")
    for c, info in cases.items():
        info["cost"] = {s: np.array(cost[c, s]) for s in range(4) if (c, s) in summary}
        info["stack"] = [max(summary[k]["stack"][i] for k in summary if k[0] == c)
                         for i in range(3)]
        info["state"] = max(summary[k]["state"] for k in summary if k[0] == c)
        info["packets"], info["audio"] = packets[c], audio[c]
    return head, cases


# --- does it work? ---------------------------------------------------------
def pc_decode(case):
    """The board's packets through the PC's own library."""
    name, n, out = case["name"], case["n"], []
    pcm = (C.c_int16 * n)()
    if name.startswith("opus"):
        dec = Opus(n * 1000 // 8000, 16000)
        for p in case["packets"]:
            if dec.lib.opus_decode(dec.dec, p, len(p), pcm, n, 0) != n:
                sys.exit(f"{name}: the PC's libopus rejects a packet")
            out.append(np.array(pcm))
    else:
        dec = Codec2(name.split()[1])
        for p in case["packets"]:
            dec.lib.codec2_decode(dec.st, pcm, (C.c_ubyte * len(p))(*p))
            out.append(np.array(pcm))
    return np.concatenate(out)


def level_db(x):
    return 20 * np.log10(np.sqrt(np.mean(x.astype(float) ** 2)))


def checks(cases, speech):
    """Rows: board vs original speech, board vs PC decoding the same packets."""
    rows = []
    for c in cases.values():
        if not c["dump"]:
            continue
        got = np.concatenate(c["audio"])
        src = speech[:len(got)]
        lag, match = lag_ms(src, got)
        row = [c["name"], f"{lag:.1f}", f"{match:.3f}", f"{level_db(got) - level_db(src):+.1f}"]
        if c["name"].startswith("mulaw"):
            row += ["-"]
        else:
            pc = pc_decode(c)
            if np.array_equal(pc, got):
                row += ["bit-identical"]
            elif c["name"].startswith("opus"):  # same waveform expected
                snr = level_db(pc) - level_db(np.maximum(np.abs(pc - got.astype(float)), 1e-9))
                row += [f"SNR {snr:.0f} dB"]
            else:                               # random phases: only the envelope
                row += [f"envelope {lag_ms(pc, got)[1]:.3f}"]
        if match < 0.8:
            sys.exit(f"{c['name']}: decoded audio does not follow the speech ({match:.3f})")
        rows.append(row)
    return rows


def pc_encode(case, speech):
    """The PC's encoder with the board's settings: packets, their audio, lag in samples."""
    n, k = case["n"], len(case["packets"])
    frames = [(C.c_int16 * n)(*speech[i * n:(i + 1) * n].tolist()) for i in range(k)]
    words, packets, audio = case["name"].split(), [], []
    if words[0] == "codec2":
        enc = Codec2(words[1])
        buf = (C.c_ubyte * enc.size)()
        for f in frames:
            enc.lib.codec2_encode(enc.st, buf, f)
            packets.append(bytes(buf))
        return packets, None, 0                 # random phases: no waveform to compare
    vbr = "vbr" in words
    enc = Opus(n // 8, int(words[1][:-1]) * 1000,
               Opus.LOWDELAY if "lowdelay" in words else Opus.VOIP)
    for req, val in ((4006, int(vbr)), (4010, int(words[-1][1:]))):     # VBR, complexity
        if enc.lib.opus_encoder_ctl(enc.enc, C.c_int(req), C.c_int(val)) != 0:
            sys.exit(f"{case['name']}: the PC's Opus refused a setting")
    cap = case["size"]
    buf, pcm = (C.c_ubyte * cap)(), (C.c_int16 * n)()
    for f in frames:
        size = enc.lib.opus_encode(enc.enc, f, n, buf, cap)
        if size <= 0 or enc.lib.opus_decode(enc.dec, buf, size, pcm, n, 0) != n:
            sys.exit(f"{case['name']}: the PC's Opus failed")
        packets.append(bytes(buf[:size]))
        audio.append(np.array(pcm, dtype=np.int16))
    return packets, np.concatenate(audio), round(enc.lookahead_ms * 8)


def encoder_checks(cases, speech):
    """Rows: does the PC's encoder stand in for the board's in a listening test?"""
    def snr(audio, lag):
        ref = speech[:len(audio) - lag].astype(float)
        return level_db(ref) - level_db(audio[lag:] - ref)

    rows = []
    for c in cases.values():
        if not c["dump"] or c["name"].startswith("mulaw"):
            continue
        packets, audio, lag = pc_encode(c, speech)
        same = sum(a == b for a, b in zip(packets, c["packets"]))
        row = [c["name"], f"{same} of {len(packets)}"]
        if audio is None:
            row += ["-", "-"]
        else:
            got = np.concatenate(c["audio"])
            row += [f"{snr(got, lag):.1f}", f"{snr(audio, lag):.1f}"]
        rows.append(row)
    return rows


# --- results ---------------------------------------------------------------
def figures_of(c):
    us = {s: v[:, :2] / CLOCK * 1e6 for s, v in c["cost"].items()}
    size = c["cost"][SPEECH][:, 2]
    every = np.concatenate(list(us.values()))
    frame = c["n"] / 8.0 * 1000                 # µs
    enc, dec = us[SPEECH].mean(axis=0)
    return dict(name=c["name"], frame=frame, enc=enc, dec=dec,
                size=size.mean(), size_max=max(v[:, 2].max() for v in c["cost"].values()),
                late=100 * np.mean(every[:, 0] + every[:, 1] > frame),
                enc_max=every[:, 0].max(), dec_max=every[:, 1].max(),
                cpu=(100 * enc / frame, 100 * dec / frame),
                cpu_max=100 * every.max(axis=0).sum() / frame)


def flash_of(name, flash):
    kind, rate = name.split()[:2]
    return {"mulaw": 0, "opus": flash.get("opus")}.get(kind, flash.get(f"c2_{rate}"))


LABELS = {"mulaw full": "µ-law, 10 ms (now)",
          "opus 24k 20ms c0": "Opus 24k, 20 ms, c0",
          "opus 16k 20ms c0": "Opus 16k, 20 ms, c0", "opus 16k 20ms c5": "Opus 16k, 20 ms, c5",
          "opus 16k 20ms vbr c0": "Opus 16k VBR, 20 ms, c0",
          "opus 16k 20ms vbr c2": "Opus 16k VBR, 20 ms, c2",
          "opus 16k 20ms vbr c5": "Opus 16k VBR, 20 ms, c5",
          "opus 16k 10ms c0": "Opus 16k, 10 ms, c0",
          "opus 32k 10ms lowdelay c0": "Opus 32k low-delay, 10 ms, c0",
          "codec2 3200": "Codec2 3200, 20 ms", "codec2 2400": "Codec2 2400, 20 ms",
          "codec2 1300": "Codec2 1300, 40 ms", "codec2 700C": "Codec2 700C, 40 ms"}


def figure(res, cases, out):
    by = {r["name"]: (r, c) for r, c in zip(res, cases.values())}
    rows = [(label, *by[k]) for k, label in LABELS.items()]
    pos = np.arange(len(rows))
    fig, axes = plt.subplots(1, 2, figsize=(6.3, 4.4), sharey=True)

    enc = np.array([r["cpu"][0] for _, r, _ in rows])
    dec = np.array([r["cpu"][1] for _, r, _ in rows])
    worst = np.array([r["cpu_max"] for _, r, _ in rows])
    axes[0].barh(pos, enc, height=0.6, color=SERIES[0], edgecolor=SURFACE, label="Encode")
    axes[0].barh(pos, dec, left=enc, height=0.6, color=SERIES[1], edgecolor=SURFACE,
                 label="Decode")
    axes[0].plot(worst, pos, "|", color=INK, markersize=9, label="(Slowest frame)")
    for y, m, w in zip(pos, enc + dec, worst):
        axes[0].annotate(f"{m:.1f} ({w:.1f})", (max(m, w), y), xytext=(5, 0), va="center",
                         textcoords="offset points", fontsize=7, color=INK)
    state = np.array([c["state"] for _, _, c in rows]) / 1024
    stack = np.array([max(c["stack"]) for _, _, c in rows]) / 1024
    axes[1].barh(pos, state, height=0.6, color=SERIES[2], edgecolor=SURFACE, label="State")
    axes[1].barh(pos, stack, left=state, height=0.6, color=SERIES[3], edgecolor=SURFACE,
                 label="Stack")
    for y, v in zip(pos, state + stack):
        axes[1].annotate(f"{v:.1f}", (v, y), xytext=(3, 0), va="center",
                         textcoords="offset points", fontsize=7, color=INK)
    axes[0].set_yticks(pos, [label for label, _, _ in rows], color=INK2)
    axes[0].invert_yaxis()
    axes[0].set_xlim(0, 1.35 * worst.max())
    axes[1].set_xlim(0, 1.18 * (state + stack).max())
    axes[0].set_title("CPU, both directions, %", loc="left", color=INK, fontsize=9)
    axes[1].set_title("RAM, KB", loc="left", color=INK, fontsize=9)
    for ax in axes:
        style_axis(ax)
    tight(fig, rect=(0, 0.06, 1, 1))
    for ax, x0 in zip(axes, (0.45, 0.82)):
        fig.legend(*ax.get_legend_handles_labels(), frameon=False, ncol=3, fontsize=8,
                   labelcolor=INK2, loc="lower center", bbox_to_anchor=(x0, 0),
                   columnspacing=1.0, handlelength=1.0)
    save(fig, out, "codec_cpu")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("source", help="serial port to record from, or a run folder")
    ap.add_argument("--tag", default="g491", help="name of a new run")
    ap.add_argument("--out", default="figures/codec_cpu")
    ap.add_argument("--speech", help="hts1.raw, if codec-bench was not built here",
                    default=os.path.join(BUILD, "_deps/codec2-src/raw/hts1.raw"))
    a = ap.parse_args()
    run = a.source if os.path.isdir(a.source) else record(a.source, a.tag)

    head, cases = parse(run)
    speech = np.fromfile(a.speech, "<i2")
    ok = md_table(["codec", "lag ms", "envelope match", "level dB", "PC decodes the same packets"],
                  checks(cases, speech))
    enc = md_table(["codec", "same packets", "board SNR dB", "PC SNR dB"],
                   encoder_checks(cases, speech))
    stack = md_table(["codec", "stack: create", "encode", "decode", "state"],
                     [(c["name"], *c["stack"], c["state"]) for c in cases.values()])
    if head["clock"] == 0:                      # QEMU: no cycle counter
        print(ok, enc, stack, "emulator run: no times, nothing written", sep="\n\n")
        return
    if head["clock"] != CLOCK or head["acr"] & 0xF != WAIT_STATES:
        sys.exit(f"clock {head['clock']}, FLASH_ACR {head['acr']:#x}: not the master's settings")

    with open(f"{run}/flash.json") as fh:
        flash = json.load(fh)
    res = [figures_of(c) for c in cases.values()]
    full, comp = res[0], res[1]
    front = full["enc"] - comp["enc"]           # filters and decimation, per 10 ms
    times = md_table(
        ["codec", "bytes", "largest", "frame ms", "encode µs", "slowest", "decode µs",
         "slowest", "CPU encode %", "CPU decode %", "CPU both %", "slowest frame %",
         "frames too late %"],
        [(r["name"], f"{r['size']:.0f}", r["size_max"], f"{r['frame'] / 1000:.0f}",
          f"{r['enc']:.0f}", f"{r['enc_max']:.0f}",
          f"{r['dec']:.0f}", f"{r['dec_max']:.0f}", *(f"{v:.1f}" for v in r["cpu"]),
          f"{sum(r['cpu']):.1f}", f"{r['cpu_max']:.1f}", f"{r['late']:.1f}") for r in res])
    memory = md_table(
        ["codec", "flash", "state", "stack", "RAM: state + stack", "fits in free RAM"],
        [(label, "in the firmware" if key == "mulaw full" else flash_of(key, flash),
          c["state"], max(c["stack"]), c["state"] + max(c["stack"]),
          "yes" if c["state"] + max(c["stack"]) < FREE_RAM else "no")
         for key, label in LABELS.items() for c in cases.values() if c["name"] == key])
    text = f"""# Codecs on the STM32G491

Run `{os.path.basename(run.rstrip('/'))}`, codec-bench `{head['git']}`, {head['type']}, gcc \
{head['gcc']}, {head['clock'] / 1e6:.0f} MHz, {WAIT_STATES} flash wait states. Opus 1.6 (fixed \
point), Codec2 1.2.0 (float, CMSIS-DSP FFT), 8 kHz.

## Time

Mean over 6 s of speech; slowest frame over speech, white noise, silence and, for Opus, \
speech with 10 % of packets lost. Codec alone, interrupts off. c0…c8 is Opus's complexity; at \
8 kHz 4 = 5, 6 = 7 and 8 = 9 = 10. Constant bitrate, or `vbr`: variable, at most 80 B. Too late: \
encoding plus decoding took longer than the frame lasts, over all signals.

{times}

`mulaw full` is the firmware's whole audio path, `mulaw companding` the codec in it. The \
difference, {front:.0f} µs per 10 ms ({front / 100:.1f} % CPU), is the filtering before the \
encoder, which Opus or Codec2 would need on top of their figures.

Check against the radio firmware (means over the matrix): encode {full['enc']:.0f} µs here, \
{FIRMWARE_US['encode']:.0f} there; decode {full['dec']:.1f} here, {FIRMWARE_US['decode']} there.

## Memory

Bytes. Flash is what the codec adds to an image without one. The master has {FREE_RAM} B of \
RAM outside its linked sections, and {HEAP_SPARE} B of its FreeRTOS heap were never used. \
Stack is the codec's own; a task needs its frames and saved registers on top.

{memory}

### Stack per call

{stack}

## Does the output make sense

First 3 s of speech, decoded on the board. Level is output minus input.

{ok}

## Can the PC's encoder stand in for the board's

The same 3 s encoded by the PC's libraries (Opus in float there, fixed point on the board) \
with the same settings. SNR is against the original speech, so it compares the two encoders; \
it is not a quality score.

{enc}
"""
    os.makedirs(a.out, exist_ok=True)
    with open(f"{a.out}/codec_cpu.md", "w") as fh:
        fh.write(text)
    print(text)
    figure(res, cases, a.out)


if __name__ == "__main__":
    main()
