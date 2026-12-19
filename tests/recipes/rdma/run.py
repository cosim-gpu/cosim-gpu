#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0

"""Run rdma-core's checked RC ping-pong on advertised RDMA endpoints."""

import ipaddress
import json
import os
from pathlib import Path
import subprocess
import sys
import time


def control():
    mac = os.environ["COSIM_TEST_MAC"]
    address = os.environ["COSIM_TEST_IP"]
    for path in Path("/sys/class/net").glob("*/address"):
        if path.read_text().strip() == mac:
            name = path.parent.name
            subprocess.run(["ip", "link", "set", name, "up"], check=True)
            subprocess.run([
                "ip", "addr", "replace", address + "/16", "dev", name,
            ], check=True)
            return name
    raise RuntimeError(f"missing control interface {mac}")


def configure(endpoint, peer):
    while True:
        for path in Path("/sys/class/infiniband").glob("*/ports/1/gids/*"):
            if ipaddress.IPv6Address(
                path.read_text().strip(),
            ) == ipaddress.IPv6Address(endpoint["gid"]):
                interface = (
                    path.parents[1] / "gid_attrs/ndevs" / path.name
                ).read_text().strip()
                subprocess.run([
                    "ip", "-6", "neigh", "replace", peer["gid"],
                    "lladdr", peer["mac"],
                    "nud", "permanent", "dev", interface,
                ], check=True)
                return path.parents[3].name, path.name
        time.sleep(0.1)


def command(endpoint, peer, port):
    device, gid = configure(endpoint, peer)
    return [
        "ibv_rc_pingpong", "-d", device, "-g", gid, "-p", str(port),
        "-r", "16", "-n", "100", "-s", "4096", "-c",
    ]


def client(arguments, host, port):
    while True:
        result = subprocess.run(
            arguments + [host], capture_output=True, text=True,
        )
        # Retry only address exchange while the peer is starting.
        unavailable = (
            f"Couldn't connect to {host}:{port}" in result.stderr
            or "Couldn't read/write remote address" in result.stderr
        )
        if result.returncode and unavailable:
            time.sleep(0.1)
            continue
        print(result.stdout, end="", flush=True)
        print(result.stderr, end="", file=sys.stderr, flush=True)
        result.check_returncode()
        return


def main():
    control()
    jobs = json.loads((Path(sys.argv[1]) / "context.json").read_text())
    for job in jobs:
        left, right, port = job["server"], job["client"], job["port"]
        if job.get("listen"):
            subprocess.run(command(left, right, port), check=True)
        else:
            client(command(right, left, port), job["host"], port)
    print(f"[PASS] rdma: {len(jobs)} pairs verified by ibv_rc_pingpong -c")


if __name__ == "__main__":
    main()
