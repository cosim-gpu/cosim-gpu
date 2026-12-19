#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
set -euo pipefail
share="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
bash "$share/build.sh"
export NCCL_SOCKET_IFNAME="=lo"
op="${1:-collectives}"
if [[ $op == collectives ]]; then
    op=all
fi
if [[ ${COSIM_TEST_GPU_P2P:-0} != 1 && -z ${COSIM_TEST_IP:-} ]]; then
    export NCCL_IB_DISABLE=1
    exec timeout --kill-after=10 "$2" \
        /tmp/collectives "$op" "$COSIM_TEST_GPU_COUNT"
fi

total=${COSIM_TEST_GPU_TOTAL:-$COSIM_TEST_GPU_COUNT}
export NCCL_COMM_ID="${COSIM_TEST_ROOT_IP:-127.0.0.1}:18518"
export HSA_NO_SCRATCH_RECLAIM=1
if [[ ${COSIM_TEST_GPU_P2P:-0} == 1 ]]; then
    export NCCL_P2P_DISABLE=0 NCCL_P2P_LEVEL=SYS NCCL_SHM_DISABLE=1
fi
net_channel=""
if [[ -n ${COSIM_TEST_IP:-} ]]; then
    nic=$(ip -o link | awk -v mac="$COSIM_TEST_MAC" '
        $0 ~ mac { sub(/:$/, "", $2); print $2 }
    ')
    ip link set "$nic" up
    ip addr replace "$COSIM_TEST_IP/16" dev "$nic"
    export NCCL_HOSTID="$COSIM_TEST_IP" NCCL_SOCKET_IFNAME="=$nic"
    rdma_info=""
    if [[ -f "$share/context.json" ]]; then
        rdma_info=$(python3 - "$share/context.json" <<'PY'
import ipaddress
import json
import subprocess
import sys
import time
from pathlib import Path

raw = json.loads(Path(sys.argv[1]).read_text())
jobs = [j for j in raw if j.get("type") == "rdma"]
if not jobs:
    raise SystemExit(0)
hca = gid = None
for job in jobs:
    local = job["server"] if job.get("listen") else job["client"]
    peer = job["client"] if job.get("listen") else job["server"]
    target = ipaddress.IPv6Address(local["gid"])
    deadline = time.monotonic() + 60
    while True:
        found = None
        for path in Path("/sys/class/infiniband").glob("*/ports/1/gids/*"):
            if ipaddress.IPv6Address(path.read_text().strip()) == target:
                ndev_file = path.parents[1] / "gid_attrs/ndevs" / path.name
                ndev = ndev_file.read_text().strip()
                subprocess.run([
                    "ip", "-6", "neigh", "replace", peer["gid"],
                    "lladdr", peer["mac"], "nud", "permanent", "dev", ndev,
                ], check=True)
                found = (path.parents[3].name, path.name)
                break
        if found:
            hca, gid = hca or found[0], gid or found[1]
            break
        if time.monotonic() >= deadline:
            raise RuntimeError(f"timed out waiting for RDMA GID {target}")
        time.sleep(0.1)
print(hca, gid)
PY
)
    fi
    if [[ -n $rdma_info ]]; then
        read -r rdma_hca rdma_gid <<<"$rdma_info"
        export NCCL_NET=IB NCCL_NET_GDR_LEVEL=LOC
        export NCCL_IB_HCA="=$rdma_hca" NCCL_IB_GID_INDEX="$rdma_gid"
        net_channel="NET/IB"
    elif [[ ${COSIM_TEST_REQUIRE_RDMA:-0} == 1 ]]; then
        echo "Missing RDMA endpoint context for required NET/IB" >&2
        exit 1
    else
        export NCCL_IB_DISABLE=1 NCCL_NET=Socket
        net_channel="NET/Socket"
    fi
    echo "RCCL node $NCCL_HOSTID on $nic ($net_channel)," \
        "first rank $COSIM_TEST_GPU_OFFSET of $total"
else
    export NCCL_IB_DISABLE=1
fi
logs=$(mktemp -d)
pids=()
for ((gpu = 0; gpu < COSIM_TEST_GPU_COUNT; gpu++)); do
    rank=$((${COSIM_TEST_GPU_OFFSET:-0} + gpu))
    ROCR_VISIBLE_DEVICES=$gpu timeout --kill-after=10 "$2" \
        /tmp/collectives "$op" "$total" "$rank" >"$logs/$gpu" 2>&1 &
    pids+=("$!")
done

status=0
for gpu in "${!pids[@]}"; do
    wait "${pids[gpu]}" || status=1
    cat "$logs/$gpu"
done
((status == 0)) || exit 1

require_channel() {
    local channel=$1
    shift
    grep -Eq "Channel .* via $channel" "$@" || {
        echo "Missing RCCL $channel data channel" >&2
        exit 1
    }
}

if [[ -n $net_channel ]]; then
    require_channel "$net_channel" "$logs"/*
    if [[ ${COSIM_TEST_GPU_P2P:-0} == 1 ]]; then
        require_channel P2P/IPC "$logs"/*
    fi
else
    for log in "$logs"/*; do require_channel P2P/IPC "$log"; done
    if grep -Eq 'Channel .* via NET' "$logs"/*; then exit 1; fi
fi
if [[ ${COSIM_TEST_GPU_P2P:-0} == 1 ]] &&
    grep -Eq 'Channel .* via SHM' "$logs"/*; then
    echo "Unexpected RCCL SHM fallback" >&2
    exit 1
fi
echo "[PASS] RCCL collectives ($total GPUs)"
