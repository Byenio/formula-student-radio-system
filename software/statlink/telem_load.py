#!/usr/bin/env python3
"""
telem_load.py -- telemetry under load: does the radio keep up with bursts?

    uv run python telem_load.py record <ST-LINK port> <slave USB port>
    uv run python telem_load.py <run folder>

Records the packets the slave passes to the PC over its own USB port, and
statlink on whichever board the ST-LINK is on. radio_station must be closed.
Start with the sim in its steady state, then during the recording

    1. leave it alone for a minute (200 records/s)
    2. press the Nucleo's B1: burst mode, 1 s at 1000 records/s, 1 s at 5
    3. a minute later key the driver's PTT
    4. a minute later press B1 again: steady traffic with voice, as in S5

It stops by itself after two minutes of step 4. Nothing has to be timed: the
analysis reads each phase from the data. The sim puts a 16-bit counter and its
own clock in every CANLOG record, so offered rate, loss and queueing delay
come from the records themselves.

The run folder holds usb.bin (the byte stream), usb_times.csv (when each byte
offset arrived), meta.json and the statlink run.
"""
import argparse
import csv
import glob
import json
import os
import signal
import struct
import subprocess
import sys
import time

import numpy as np

from usb_rssi import frames

HERE = os.path.dirname(os.path.abspath(__file__))
DLC = (0, 1, 2, 3, 4, 5, 6, 7, 8, 12, 16, 20, 24, 32, 48, 64)
AUDIO, TELEM, PTT_FLAG = 0x1, 0x3, 0x01                 # link_proto.h
PHASES = {"steady": 60, "burst": 65, "burst + driver PTT": 65, "steady + driver PTT": 125}   # s


def records(payload):
    """CANLOG records of one packet: (counter or None, sim ms)."""
    i = 0
    while i < len(payload):
        n = DLC[payload[i] & 0x0F]
        end = i + 1 + n + (4 if payload[i] & 0x10 else 2) + 4
        if end > len(payload):
            raise ValueError("cut record")
        yield (payload[i + 1] | payload[i + 2] << 8 if n >= 2 else None,
               struct.unpack_from("<I", payload, end - 4)[0])
        i = end


def record(probe, slave, root, tag):
    import serial
    run = os.path.join(root, f"{time.strftime('%Y%m%d-%H%M%S')}_{tag}")
    os.makedirs(run)
    ser = serial.Serial(slave, 115200, timeout=0.05, exclusive=True)
    ser.reset_input_buffer()
    log = subprocess.Popen([sys.executable, os.path.join(HERE, "statlink.py"), probe, "--board",
                            "board", "--tag", tag, "--out", run, "--duration", "1800", "--quiet"])
    buf, offset, recent = bytearray(), 0, []
    spent, ptt, burst_at, heard = dict.fromkeys(PHASES, 0.0), False, 0.0, 0.0
    start = last = time.time()
    print(f"{run}: recording", flush=True)
    try:
        with open(f"{run}/usb.bin", "wb") as raw, open(f"{run}/usb_times.csv", "w") as times:
            times.write("offset,host_time\n")
            while time.time() - start < 1790:
                data = ser.read(max(1, ser.in_waiting))
                now = time.time()
                if not data:
                    continue
                raw.write(data)
                offset += len(data)
                times.write(f"{offset},{now:.4f}\n")
                buf += data
                for p in frames(buf):
                    if p[0] & 0x0F == TELEM:
                        recent.append((now, sum(1 for _ in records(p[4:]))))
                        ptt = bool(p[3] & PTT_FLAG)
                        if not heard:
                            print("telemetry arrives, steady phase started", flush=True)
                        heard = now
                recent = [r for r in recent if now - r[0] < 0.5]
                if sum(n for _, n in recent) > 250:         # 100 steady, 500 in a burst
                    burst_at = now
                phase = ("burst" if now - burst_at < 2.5 else "steady") + " + driver PTT" * ptt
                if heard:                                   # nothing counts before the sim runs
                    was, spent[phase] = spent[phase], spent[phase] + now - last
                else:
                    was = spent[phase]
                last = now
                if was < PHASES[phase] <= spent[phase]:
                    print(f"{phase}: {PHASES[phase]} s done", flush=True)
                    if all(spent[p] >= t for p, t in PHASES.items()):
                        break
    finally:
        log.send_signal(signal.SIGINT)          # it closes its files on Ctrl-C
        log.wait()
        ser.close()
    with open(f"{run}/meta.json", "w") as fh:
        json.dump({"tag": tag, "started": start, "ended": time.time(), "usb_bytes": offset}, fh)
    return run


# --- analysis --------------------------------------------------------------
def load(run):
    """Telemetry packets (arrival, seq, ptt, first record, records) and records
    (arrival, sim ms, counter unwrapped, or -1 for one too short to carry it),
    voice packets (arrival, seq, telemetry packets since the last voice one)."""
    buf, pkts, recs, high = bytearray(), [], [], None
    voice, telem_since = [], 0
    with open(f"{run}/usb.bin", "rb") as raw, open(f"{run}/usb_times.csv") as fh:
        pos = 0
        for row in csv.DictReader(fh):
            end = int(row["offset"])
            buf += raw.read(end - pos)
            pos, now = end, float(row["host_time"])
            for p in frames(buf):
                if p[0] & 0x0F == AUDIO:
                    voice.append((now, p[1], telem_since))
                    telem_since = 0
                if p[0] & 0x0F != TELEM:
                    continue
                telem_since += 1
                first = len(recs)
                for c, ms in records(p[4:]):
                    if c is not None:
                        high = c if high is None else high + ((c - high) & 0xFFFF)
                    recs.append((now, ms, -1 if c is None else high))
                pkts.append((now, p[1], p[3] & PTT_FLAG, first, len(recs) - first, len(p)))
    return np.array(pkts), np.array(recs), np.array(voice).reshape(-1, 3)


def phases(pkts, recs):
    """Phase name -> (first, last) arrival time; plus which records are in a burst."""
    ms = recs[:, 1].astype(int)
    bins = np.bincount(ms // 100)                   # records per 100 ms of sim time
    burst = bins[ms // 100] > 50                    # 20 steady, 100 in a burst
    ptt = pkts[pkts[:, 2] > 0, 0]
    b0 = recs[burst, 0][0] if burst.any() else np.inf
    p0 = ptt[0] if len(ptt) else np.inf
    end = recs[-1, 0]
    out = {"steady": (recs[0, 0], min(b0, p0, end) - 2),
           "burst": (b0, min(p0, end) - 0.5),
           "burst + driver PTT": (p0 + 0.5, end)}
    last = recs[burst, 0][-1] if burst.any() else np.inf
    if end - last > 5:                              # B1 pressed again
        out["burst + driver PTT"] = (p0 + 0.5, last)
        out["steady + driver PTT"] = (last + 1.5, end)
    return {k: v for k, v in out.items() if v[1] - v[0] > 5}, burst


def loss(recs):
    """(offered, lost) between the first and last record that carry the counter."""
    has = np.flatnonzero(recs[:, 2] >= 0)
    r = recs[has[0]:has[-1] + 1]
    offered = int(r[-1, 2] - r[0, 2]) + 1
    return offered, offered - len(r)


def board_side(run, t0, t1):
    """The statlink board's counters and times in one phase."""
    path, = (os.path.dirname(p) for p in glob.glob(f"{run}/*/meta.json"))
    with open(glob.glob(f"{path}/samples_*.csv")[0]) as fh:
        rows = [r for r in csv.DictReader(fh) if t0 <= float(r["host_time"]) <= t1]
    dt = float(rows[-1]["host_time"]) - float(rows[0]["host_time"])
    delta = lambda k: int(rows[-1][k]) - int(rows[0][k])
    with open(f"{path}/perf.csv") as fh:
        perf = [r for r in csv.DictReader(fh)
                if t0 <= float(r["host_time"]) <= t1 and int(r["count"])]
    phy = rows[0]["radio.phy"]
    if "sched.telem_sent" not in rows[0]:           # slave
        relay = [float(r["max_us"]) for r in perf if r["section"] == "relay"]
        return phy, {"slave CRC errors": delta("radio.crc_err"),
                     "slave USB queue full": delta("usb.tx_ring_full"),
                     "slave relay pass, longest µs": f"{max(relay):.0f}",
                     "typical longest µs": f"{np.median(relay):.0f}"}
    air = [float(r["util_pct"]) for r in perf if r["section"] == "radio.airtime"]
    with open(f"{path}/tasks.csv") as fh:
        idle = [float(r["cpu_pct"]) for r in csv.DictReader(fh)
                if r["task"] == "IDLE" and t0 <= float(r["host_time"]) <= t1]
    merged = delta("sched.telem_aggr")
    return phy, {"payloads merged": merged,
                 "merged %": f"{100 * merged / delta('rs485.frames'):.2f}",
                 "queue full": delta("rs485.queue_full"),
                 "RS-485 errors": delta("rs485.bad_crc") + delta("rs485.resyncs"),
                 "voice/s": f"{delta('sched.audio_sent') / dt:.1f}",
                 "on air %": f"{np.mean(air):.1f}", "peak on air %": f"{max(air):.1f}",
                 "master CPU %": f"{100 - np.mean(idle):.1f}"}


def analyse(run, out):
    import matplotlib.pyplot as plt
    from plot_matrix import INK, SERIES, md_table, save

    pkts, recs, voice = load(run)
    found, burst = phases(pkts, recs)
    # Two clocks: the sim's RC oscillator against the PC. The fastest record of
    # every 5 s defines zero delay; between those the drift is taken as linear.
    lag = recs[:, 0] * 1000 - recs[0, 0] * 1000 - recs[:, 1]
    group = ((recs[:, 0] - recs[0, 0]) // 5).astype(int)
    low = np.array([(recs[group == g, 0][0], lag[group == g].min()) for g in np.unique(group)])
    fit = np.polyfit(low[:, 0], low[:, 1], 1)
    rest = low[:, 1] - np.polyval(fit, low[:, 0])       # the oscillator also wanders
    lag -= np.polyval(fit, recs[:, 0]) + np.interp(recs[:, 0], low[:, 0], rest)

    link, board, voices = [], [], []
    for name, (t0, t1) in found.items():
        sel = (recs[:, 0] >= t0) & (recs[:, 0] <= t1)
        offered, lost = loss(recs[sel])
        span = t1 - t0
        p = pkts[(pkts[:, 0] >= t0) & (pkts[:, 0] <= t1)]
        gaps = int(((np.diff(p[:, 1]) - 1) % 256).sum())
        for part, s in ((("all", sel),) if name.startswith("steady") else
                        (("1000/s seconds", sel & burst), ("5/s seconds", sel & ~burst))):
            d = lag[s]
            link.append((name, part, int(s.sum()), f"{np.median(d):.0f}",
                         f"{np.percentile(d, 95):.0f}", f"{d.max():.0f}"))
        phy, m = board_side(run, t0, t1)
        v = voice[(voice[:, 0] >= t0) & (voice[:, 0] <= t1)]
        if len(v) > 100:
            miss = (np.diff(v[:, 1]) - 1) % 256
            near = v[1:, 2] > 0
            single = p[1:, 4] <= 2                  # a quiet second's packet
            tgap = (np.diff(p[:, 1]) - 1) % 256
            quiet = single | (p[:-1, 4] <= 2)
            # telemetry records within 150 ms of each voice packet: 300 in a burst
            around = (np.searchsorted(recs[:, 0], v[1:, 0] + .15)
                      - np.searchsorted(recs[:, 0], v[1:, 0] - .15))
            split = ""
            if name.startswith("burst"):
                hi, lo = (100 * miss[s].sum() / (miss[s].sum() + s.sum())
                          for s in (around > 200, around < 20))
                split = f": {hi:.1f} % during bursts, {lo:.1f} % between them"
            voices.append(f"{name}: **{int(miss.sum())} of {int(miss.sum()) + len(v)} voice packets "
                      f"lost ({100 * miss.sum() / (miss.sum() + len(v)):.1f} %)**{split}. Of "
                      f"{int((miss > 0).sum())} gaps, {int((miss[near] > 0).sum())} have telemetry "
                      f"in them. Telemetry packets with one or two records: {int(tgap[quiet].sum())} "
                      f"lost, {int(single.sum())} received; longer ones: "
                      f"{int(tgap[~quiet].sum())} lost, {int((~single).sum())} received.")
        board.append((name, f"{span:.0f}", offered, lost, f"{100 * lost / offered:.2f}",
                      len(p), gaps, f"{p[:, 4].mean():.1f}", *m.values()))
    head = ["phase", "s", "records offered", "lost", "lost %", "air packets", "packets lost",
            "records/packet", *m]
    voices = "\n\n".join(voices) or "No voice in this run."
    text = f"""# Telemetry under load

Run `{os.path.basename(run.rstrip('/'))}`, radio.phy {phy} (0 GFSK, 3 FLRC).

{md_table(head, board)}

{voices}

Records and losses are counted at the PC from the sim's own counter, so they cover the whole \
way: RS-485, master, air, slave, USB. The columns after records/packet come from statlink. Merged: RS-485 \
payloads added to an air packet that already had one. Peak on air: highest statlink window.

Delay from the record's timestamp in the sim to its arrival at the PC, above the fastest \
record (the clocks are not synchronised, so there is no absolute value). It includes the \
sim's own batching, up to 20 ms.

{md_table(["phase", "part", "records", "median ms", "95 % ms", "longest ms"], link)}
"""
    os.makedirs(out, exist_ok=True)
    with open(f"{out}/telem_load.md", "w") as fh:
        fh.write(text)
    print(text)

    name = next((n for n in reversed(found) if n.startswith("burst")), None)
    if name is None:
        return
    t0, t1 = found[name]
    sel = (recs[:, 0] >= t0) & (recs[:, 0] <= t1)
    start = recs[sel & burst, 1][0] + 1500
    fig, ax = plt.subplots(2, 1, figsize=(7.2, 4.6), sharex=True, layout="constrained")
    x = np.arange(start, start + 6000, 100)
    made = [((recs[:, 1] >= a) & (recs[:, 1] < a + 100)).sum() * 10 for a in x]
    # arrival on the sim's clock: timestamp plus the delay above the fastest record
    at = recs[:, 1] + lag
    came = [((at >= a) & (at < a + 100)).sum() * 10 for a in x]
    ax[0].step((x - start) / 1000, made, where="post", color=INK, lw=1, label="sent by the sim")
    ax[0].step((x - start) / 1000, came, where="post", color=SERIES[0], lw=1.8,
               label="received by the PC")
    ax[0].set_ylabel("records/s")
    ax[0].legend(frameon=False, loc="lower left", bbox_to_anchor=(0, 1), ncols=2)
    # voice packets on the sim's clock, through the nearest telemetry record
    v = voice[(voice[:, 0] >= t0) & (voice[:, 0] <= t1), 0]
    v = np.interp(v, recs[:, 0], np.maximum.accumulate(at))
    wide = np.arange(start, start + 6000, 200)
    got = [((v >= a) & (v < a + 200)).sum() * 5 for a in wide]
    ax[1].axhline(100, color=INK, lw=1)
    ax[1].step((wide - start) / 1000, got, where="post", color=SERIES[1], lw=1.8)
    ax[1].set_ylabel("voice packets/s")
    ax[1].set_xlabel(f"time, s ({name})")
    for a in ax:
        a.spines[["top", "right"]].set_visible(False)
        a.set_ylim(bottom=0)
    save(fig, out, "telem_load")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("what", help="'record', or a run folder to analyse")
    ap.add_argument("ports", nargs="*", help="record: ST-LINK port, slave USB port")
    ap.add_argument("--tag", default="load")
    ap.add_argument("--root", default="runs_load")
    ap.add_argument("--out", default="figures/telem_load")
    a = ap.parse_args()
    if a.what == "record":
        if len(a.ports) != 2:
            ap.error("record needs the ST-LINK port and the slave's USB port")
        a.what = record(*a.ports, a.root, a.tag)
    analyse(a.what, a.out)
