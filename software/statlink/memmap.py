#!/usr/bin/env python3
"""
memmap.py -- flash and RAM per module, both boards, and the cost of the stats
layer.

    uv run python memmap.py --build   build stats on/off first (cmake)
    uv run python memmap.py           use the builds already there
    --preset Car --fw <checkout>/firmware --out figures/final   the final build

Reads the linker .map files of firmware/<board>/build/stats_on and stats_off
(RelWithDebInfo, bench defaults, only FW_STATS differs). Writes figures/memory/.

Flash = everything stored in flash, including the start values of .data.
RAM = .data + .bss + the C heap/main stack reservation. Alignment padding is
its own row, so the rows add up to arm-none-eabi-size, which is checked.
"""
import argparse
import os
import re
import subprocess
import sys
from collections import Counter

from plot_matrix import (INK, INK2, OTHER, SERIES, SURFACE, md_table, plt, save,
                         style_axis, tight)

FW = os.path.join(os.path.dirname(os.path.abspath(__file__)), "../../firmware")
OUT = "figures/memory"
REGION = {"master": (512 * 1024, 112 * 1024), "slave": (512 * 1024, 192 * 1024)}

STATS = "Stats layer"
HEAP = "FreeRTOS heap"
POOL = "USB memory pool"
RESERVED = "Main stack + C heap"
PAD = "Alignment padding"
STRINGS = "Text strings"
MODULES = [                                   # first match wins
    (r"/(perf|statlink|stats|stats_fields)\.c", STATS),
    (r"/e28\w*\.c", "Radio"),
    (r"/(audio|audio_codec|ptt)\.c", "Audio + PTT"),
    (r"/rs485\.c", "RS-485"),
    (r"/can_bus\.c", "CAN"),
    (r"/safety\.c", "Fault handling"),
    (r"/usb_link\.c", "USB frames"),
    (r"/USBX/|/usbx/", "USB stack (USBX)"),
    (r"/FreeRTOS/", "FreeRTOS"),
    (r"HAL_Driver", "ST HAL"),
    (r"/Core/", "Start-up, main, interrupts"),
    (r"\.a\(|/crt\w*\.o", "C library"),
]

def module(name, obj):
    if name == ".bss.ucHeap":
        return HEAP
    if name == ".bss.ux_device_byte_pool_buffer":
        return POOL
    if re.search(r"\.str\d+\.\d+$", name):
        return STRINGS
    for pat, mod in MODULES:
        if re.search(pat, obj):
            return mod
    sys.exit(f"no module for {name} {obj}")


def parse(path):
    """(flash, ram) Counters of bytes per module."""
    with open(path) as fh:
        text = fh.read().split("Linker script and memory map", 1)[1]
    text = re.sub(r"\n( ?\.[^\s]+|\._user_heap_stack)\n\s+(?=0x)", r"\n\1 ", text)
    flash, ram = Counter(), Counter()

    def add(sec, mod, n):
        if sec in (".data", ".bss", "._user_heap_stack"):
            ram[mod] += n
        if sec not in (".bss", "._user_heap_stack"):
            flash[mod] += n

    secs = []                                 # [name, start, size, pieces]
    for ln in map(str.rstrip, text.split("\n")):
        m = re.match(r"( ?)(\S+)\s+0x([0-9a-f]+)\s+0x([0-9a-f]+)(?:\s+(\S.*))?$", ln)
        if not m:
            if ln[:1] == ".":
                secs.append([ln, 0, 0, []])   # empty or debug section
            continue
        addr, size = int(m[3], 16), int(m[4], 16)
        if not m[1]:
            secs.append([m[2], addr, size, []])
        elif secs and secs[-1][2] and size:
            secs[-1][3].append((addr, m[2], m[5] or ""))
    for name, start, size, pieces in secs:
        if start < 0x08000000 or not size:
            continue
        # A piece ends where the next one starts. Its printed size can't be used:
        # merged strings all sit in the first object's piece, and the others keep
        # printing the size they had before merging.
        ends = [x[0] for x in pieces[1:]] + [start + size]
        add(name, PAD, (pieces[0][0] if pieces else start + size) - start)
        for (addr, piece, obj), end in zip(pieces, ends):
            add(name, RESERVED if name == "._user_heap_stack" else
                PAD if piece == "*fill*" else module(piece, "/" + obj), end - addr)
    return flash, ram


def load(board, kind):
    base = os.path.join(FW, board, "build", f"stats_{kind}", board)
    if not os.path.exists(base + ".map"):
        sys.exit(f"{base}.map missing: run with --build")
    flash, ram = parse(base + ".map")
    text, data, bss = map(int, subprocess.run(
        ["arm-none-eabi-size", base + ".elf"], capture_output=True, text=True,
        check=True).stdout.split("\n")[1].split()[:3])
    for what, got, want in (("flash", flash, text + data), ("RAM", ram, data + bss)):
        if sum(got.values()) != want:
            sys.exit(f"{board} {kind}: {what} adds up to {sum(got.values())}, "
                     f"arm-none-eabi-size says {want}")
    return flash, ram


def build(preset):
    for b in REGION:
        for kind, on in (("on", "ON"), ("off", "OFF")):
            cwd = os.path.join(FW, b)
            subprocess.run(["cmake", "--preset", preset, "-B",
                            f"build/stats_{kind}", f"-DFW_STATS={on}"],
                           cwd=cwd, check=True, stdout=subprocess.DEVNULL)
            subprocess.run(["cmake", "--build", f"build/stats_{kind}"], cwd=cwd,
                           check=True, stdout=subprocess.DEVNULL)


def identity(board):
    with open(os.path.join(FW, board, "build/stats_on/generated/build_info.h")) as fh:
        return re.search(r'FW_BUILD_GIT\s+"([^"]+)"', fh.read())[1]


def figure(data, out):
    fig, axes = plt.subplots(2, 2, figsize=(6.3, 6.4))
    for row, b in zip(axes, REGION):
        for ax, k, what in zip(row, (0, 1), ("flash", "RAM")):
            use = data[b, "on"][k]
            items = [(m, n) for m, n in use.most_common() if m != PAD and n >= 256]
            rest = sum(use.values()) - sum(n for _, n in items)
            if rest >= 100:                   # smaller: only in memory.md
                items.append(("Other", rest))
            kb = [n / 1024 for _, n in items]
            off = Counter(data[b, "off"][k])
            off["Other"] = sum(n for m, n in off.items() if m not in dict(items))
            base = [min(n, off[m]) / 1024 for m, n in items]
            col = [OTHER if m in (HEAP, POOL, RESERVED) else SERIES[0] for m, _ in items]
            ax.barh(range(len(items)), base, height=0.62, color=col)
            ax.barh(range(len(items)), [t - v for t, v in zip(kb, base)],
                    left=base, height=0.62, color=SERIES[1])
            for y, v in enumerate(kb):
                ax.annotate(f"{v:.1f}", (v, y), xytext=(3, 0), va="center",
                            textcoords="offset points", fontsize=7, color=INK)
            ax.set_yticks(range(len(items)), [m for m, _ in items], fontsize=7)
            ax.set_ylim(10.6, -0.6)            # same bar thickness everywhere
            ax.set_xlim(0, max(kb) * 1.2)
            ax.tick_params(axis="x", labelsize=7)
            tot = sum(use.values())
            ax.set_title(f"{b.capitalize()} {what}: {tot / 1024:.1f} of "
                         f"{REGION[b][k] // 1024} KB ({100 * tot / REGION[b][k]:.0f} %)",
                         loc="left", color=INK, fontsize=9)
            style_axis(ax)
    for ax in axes[1]:
        ax.set_xlabel("KB", fontsize=8)
    tight(fig, rect=(0, 0.04, 1, 1), w_pad=1.5)
    keys = [plt.Rectangle((0, 0), 1, 1, color=c) for c in (SERIES[0], SERIES[1], OTHER)]
    fig.legend(keys, ["firmware", "added by the stats layer",
                      "reserved space"], frameon=False, ncol=3, fontsize=8,
               labelcolor=INK2, loc="lower center")
    save(fig, out, "memory")


def main():
    global FW
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--build", action="store_true", help="run cmake first")
    ap.add_argument("--preset", default="RelWithDebInfo", choices=("RelWithDebInfo", "Car"))
    ap.add_argument("--fw", default=FW, help="firmware folder, of another checkout")
    ap.add_argument("--out", default=OUT)
    a = ap.parse_args()
    FW = os.path.abspath(a.fw)
    if a.build:
        build(a.preset)
    data = {(b, k): load(b, k) for b in REGION for k in ("on", "off")}
    os.makedirs(a.out, exist_ok=True)
    figure(data, a.out)

    parts = ["# Memory map", "", f"{'Car preset, FLRC, race settings' if a.preset == 'Car' else 'RelWithDebInfo, GFSK, bench defaults'}. Bytes. "
             "Rows add up to `arm-none-eabi-size`."]
    for b in REGION:
        on, off = data[b, "on"], data[b, "off"]
        mods = sorted(set(on[0]) | set(on[1]), key=lambda m: -(on[0][m] + on[1][m]))
        rows = [(m, on[0][m], on[1][m], on[0][m] - off[0][m], on[1][m] - off[1][m])
                for m in mods]
        rows.append(("**Total**", *(sum(r[i] for r in rows) for i in range(1, 5))))
        rows.append(("of the linker region", *(f"{100 * rows[-1][i + 1] / REGION[b][i]:.1f} %"
                                               for i in (0, 1)), "", ""))
        parts += ["", f"## {b.capitalize()} ({identity(b)})", "",
                  md_table(["module", "flash", "RAM", "stats: flash", "stats: RAM"], rows)]
    with open(f"{a.out}/memory.md", "w") as fh:
        fh.write("\n".join(parts) + "\n")
    print("\n".join(parts))


if __name__ == "__main__":
    main()
