#!/usr/bin/env python3
"""
usb_rssi.py -- log the slave's RSSI over its own USB port, no ST-LINK needed.

    uv run python usb_rssi.py /dev/serial/by-id/<slave CDC> --tag A_p-18_pos1 --duration 60

The slave sends LINK_STATS to the PC every 500 ms (relay_send_keepalive() in
e28_radio.c): last RSSI in whole dBm, and the low 16 bits of radio.rx and
crc_err. This leaves the ST-LINK free to stay on the master.

radio_station must be closed: it owns the same port.

Writes runs/<timestamp>_slave_<tag>/ with raw.bin (the USB byte stream),
samples_usb.csv (same column names as statlink, so sweep.py reads it) and
meta.json. The link has no schema frame, so the slave's firmware build is not
recorded here; note it separately.
"""
import argparse
import csv
import json
import os
import statistics as st
import struct
import sys
import time

import serial

SYNC = b"\xaa\x55"
HEADER_LEN = 4
MAX_PAYLOAD = 251
PKT_AUDIO, PKT_CONTROL, CTRL_LINK_STATS = 0x1, 0x5, 0x03


def crc16(data):
    crc = 0xFFFF
    for b in data:
        crc ^= b << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) & 0xFFFF if crc & 0x8000 else (crc << 1) & 0xFFFF
    return crc


def frames(buf):
    """Pop complete, CRC-valid packets off the front of buf (link_proto.h)."""
    while True:
        i = buf.find(SYNC)
        if i < 0:
            del buf[:-1]
            return
        del buf[:i]
        if len(buf) < 2 + HEADER_LEN:
            return
        n = buf[4]
        if n > MAX_PAYLOAD:
            del buf[:1]
            continue
        end = 2 + HEADER_LEN + n
        if len(buf) < end + 2:
            return
        body = bytes(buf[2:end])
        if struct.unpack_from("<H", buf, end)[0] == crc16(body):
            del buf[:end + 2]
            yield body
        else:
            del buf[:1]


def main():
    ap = argparse.ArgumentParser(description="Log the slave's RSSI over USB")
    ap.add_argument("port")
    ap.add_argument("--tag", required=True)
    ap.add_argument("--duration", type=float, default=60.0)
    ap.add_argument("--root", default="runs")
    a = ap.parse_args()

    ser = serial.Serial(a.port, 115200, timeout=0.05, exclusive=True)
    ser.reset_input_buffer()
    started = time.strftime("%Y-%m-%dT%H:%M:%S")
    run = os.path.join(a.root, f"{time.strftime('%Y%m%d-%H%M%S')}_slave_{a.tag}")
    os.makedirs(run)

    buf, rows = bytearray(), []
    rx = crc = 0
    last = None
    audio = gaps = 0
    seq = None
    t0 = time.monotonic()
    with open(os.path.join(run, "raw.bin"), "wb") as raw:
        while (now := time.monotonic()) - t0 < a.duration:
            data = ser.read(4096)
            raw.write(data)
            buf += data
            for p in frames(buf):
                kind = p[0] & 0x0F
                if kind == PKT_AUDIO:
                    if seq is not None:
                        gaps += (p[1] - seq - 1) & 0xFF
                    seq = p[1]
                    audio += 1
                elif kind == PKT_CONTROL and len(p) >= 12 and p[4] == CTRL_LINK_STATS:
                    r16, c16 = struct.unpack_from(">HH", p, 6)
                    if last is not None:              # 16-bit counters wrap
                        rx += (r16 - last[0]) & 0xFFFF
                        crc += (c16 - last[1]) & 0xFFFF
                    last = (r16, c16)
                    rows.append({"host_time": f"{time.time():.3f}",
                                 "t_ms": int((now - t0) * 1000),
                                 "radio.rx": rx, "radio.crc_err": crc,
                                 "radio.rssi": struct.unpack_from("b", p, 5)[0],
                                 "usb.audio": audio, "usb.audio_gaps": gaps})
    ser.close()

    with open(os.path.join(run, "meta.json"), "w") as f:
        json.dump({"tag": a.tag, "board": "slave", "source": "usb LINK_STATS",
                   "started": started, "ended": time.strftime("%Y-%m-%dT%H:%M:%S"),
                   "port": a.port, "argv": sys.argv, "link_stats": len(rows)}, f, indent=1)
    if len(rows) < 2:
        sys.exit(f"{run}: only {len(rows)} LINK_STATS received -- wrong port, "
                 f"or the slave isn't running")
    with open(os.path.join(run, "samples_usb.csv"), "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=rows[0].keys())
        w.writeheader()
        w.writerows(rows)

    dt = (rows[-1]["t_ms"] - rows[0]["t_ms"]) / 1000
    v = [r["radio.rssi"] for r in rows]
    print(f"{run}\n  rx {rx / dt:.1f}/s  rssi median {st.median(v)} "
          f"(min {min(v)}, max {max(v)}, stdev {st.pstdev(v):.1f})  "
          f"audio gaps {gaps}  samples {len(rows)}")


if __name__ == "__main__":
    main()
