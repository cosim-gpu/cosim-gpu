#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0

"""Launch the RNIC with its native backend and a stable endpoint identity."""

import argparse
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import socket
import time


def transport(backend):
    if backend == "loopback":
        return None
    parts = backend.split(":")
    if len(parts) != 4 or parts[0] != "tcp":
        raise ValueError(f"unsupported RNIC backend: {backend}")
    if parts[1] not in ("manager", "worker"):
        raise ValueError(f"unsupported RNIC backend: {backend}")
    manager = parts[1] == "manager"
    if manager and parts[2] != "listen":
        raise ValueError(f"invalid RNIC manager backend: {backend}")
    address = "127.0.0.1" if manager else str(ipaddress.IPv4Address(parts[2]))
    port = int(parts[3])
    if not 1 <= port <= 65535:
        raise ValueError("RNIC TCP port must be between 1 and 65535")
    return address, port, manager


def wait_for_manager(address, timeout=30):
    deadline = time.monotonic() + timeout
    while True:
        try:
            with socket.create_connection(address, timeout=1):
                return
        except OSError:
            if time.monotonic() >= deadline:
                raise TimeoutError(f"RNIC manager at {address} did not start")
            time.sleep(0.1)


def guest_endpoint(endpoint, connection):
    # Stable per endpoint; the guest derives its link-local GID from this MAC.
    mac = b"\x02" + hashlib.sha256(endpoint.encode()).digest()[:5]
    eui = bytes([mac[0] ^ 2]) + mac[1:3] + b"\xff\xfe" + mac[3:]
    gid = ipaddress.IPv6Address(int.from_bytes(eui, "big") | (0xfe80 << 112))
    domain = connection[:2] if connection else ("loopback", endpoint)
    domain = hashlib.sha256(
        ("rocm-ernic:" + json.dumps(domain)).encode(),
    ).hexdigest()
    return {
        "type": "rdma", "domain": domain, "gid": str(gid), "mac": mac.hex(":"),
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--socket", required=True)
    parser.add_argument("--nic-profile", required=True)
    parser.add_argument("--endpoint", required=True)
    parser.add_argument("--stats-file", required=True)
    parser.add_argument("--guest-context", required=True)
    parser.add_argument("--backend", default="loopback")
    args, extra = parser.parse_known_args()
    connection = transport(args.backend)
    if connection is not None and not connection[2]:
        wait_for_manager(connection[:2])
    endpoint = guest_endpoint(args.endpoint, connection)
    Path(args.guest_context).write_text(
        json.dumps({"endpoints": [endpoint]}) + "\n",
    )
    binary = os.environ["COSIM_SIMULATOR_BINARY"]
    os.execve(binary, [
        binary, "--socket", args.socket, "--nic-profile", args.nic_profile,
        "--stats-file", args.stats_file,
        "--backend", args.backend, "--mac", endpoint["mac"], *extra,
    ], {**os.environ, "ERNIC_TCP_GUEST_GIDS": endpoint["gid"]})


if __name__ == "__main__":
    main()
