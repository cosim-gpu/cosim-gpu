#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0

set -euo pipefail

if [ "$(getconf _NPROCESSORS_ONLN)" -lt 4 ]; then
    echo 'ionic_rdma requires at least four online guest CPUs' >&2
    exit 1
fi

modprobe ionic
modprobe ionic_rdma
udevadm settle
ulimit -l unlimited
found=0
for interface in /sys/class/net/*; do
    if [ ! -L "$interface/device/driver" ]; then
        continue
    fi
    driver="$(readlink -f "$interface/device/driver")"
    if [ "${driver##*/}" = ionic ]; then
        interface="${interface##*/}"
        # The simulator's RDMA backend does not carry Ethernet DAD probes.
        sysctl -qw "net.ipv6.conf.$interface.accept_dad=0"
        ip link set dev "$interface" addrgenmode eui64
        ip link set dev "$interface" up
        found=1
    fi
done
test "$found" = 1
ibv_devices
