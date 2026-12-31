#!/usr/bin/env python3
"""
canapka_live.py -- start canapka on the live telemetry from radio_station, on Linux

    cd software
    uv run --no-project --isolated --python 3.14 \\
        --with-requirements sw06_canapka/requirements.txt canapka_live.py
    ... canapka_live.py --net --view telemetry        (one view in its own window)

canapka itself is not changed. It opens one multicast group per CAN bus, all on
the same port. Linux by default hands a socket every group the PC has joined on
that port, so each CAN tab would show the messages of all four buses, and IDs
used on two buses would be decoded as the wrong message. Turning
IP_MULTICAST_ALL off gives each socket only the group it joined.

A view opened by canapka as a separate process is a plain canapka again,
without this setting: start it from here with --view instead.
"""
import os
import runpy
import socket
import sys

from can.interfaces.udp_multicast import bus as udp

IP_MULTICAST_ALL = 49       # linux/in.h; not in Python's socket module
APP = os.path.join(os.path.dirname(os.path.abspath(__file__)), "sw06_canapka")

if sys.platform == "linux":
    create = udp.GeneralPurposeUdpMulticastBus._create_socket

    def create_own_group_only(self, family):
        sock = create(self, family)
        if family == socket.AF_INET:
            sock.setsockopt(socket.IPPROTO_IP, IP_MULTICAST_ALL, 0)
        return sock

    udp.GeneralPurposeUdpMulticastBus._create_socket = create_own_group_only

if __name__ == "__main__":
    app = os.environ.get("CANAPKA_DIR", APP)
    if len(sys.argv) == 1:
        sys.argv.append("--live")
    sys.path.insert(0, app)
    sys.argv[0] = os.path.join(app, "main.py")
    runpy.run_path(sys.argv[0], run_name="__main__")
