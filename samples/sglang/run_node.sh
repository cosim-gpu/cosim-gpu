#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Guest-side runner for SGLang 0.5.19 on MI455X (single-node or 2x2 RDMA).
#
# Usage:
#   run_node.sh single [--model-path DIR] [--max-new-tokens N]
#   run_node.sh pp2-tp2 <0|1> [--model-path DIR] [--max-new-tokens N]

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SGLANG_MOUNT="${SGLANG_MOUNT:-/mnt/sglang}"
SGLANG_DEV="${SGLANG_DEV:-/dev/disk/by-label/sglang-rocm}"
MODEL_PATH="/mnt/cosim-ci/model"
MAX_NEW_TOKENS=24
PORT="${SGLANG_PORT:-30000}"

usage() {
    cat <<'EOF'
Usage:
  run_node.sh single [--model-path DIR] [--max-new-tokens N]
  run_node.sh pp2-tp2 <0|1> [--model-path DIR] [--max-new-tokens N]
EOF
}

if [ $# -lt 1 ]; then
    usage >&2
    exit 2
fi

MODE="$1"
shift
RANK=0
if [ "$MODE" = "pp2-tp2" ]; then
    if [ $# -lt 1 ]; then
        echo "pp2-tp2 requires node rank (0 or 1)" >&2
        exit 2
    fi
    RANK="$1"
    shift
    case "$RANK" in
        0|1) ;;
        *) echo "Invalid rank '$RANK' (expected 0 or 1)" >&2; exit 2 ;;
    esac
elif [ "$MODE" != "single" ]; then
    usage >&2
    exit 2
fi

while [ $# -gt 0 ]; do
    case "$1" in
        --model-path) MODEL_PATH="${2:?missing --model-path}"; shift ;;
        --max-new-tokens)
            MAX_NEW_TOKENS="${2:?missing --max-new-tokens}"; shift ;;
        -h|--help) usage; exit 0 ;;
        *) echo "Unknown argument: $1" >&2; exit 2 ;;
    esac
    shift
done

case "$MAX_NEW_TOKENS" in
    ''|*[!0-9]*)
        echo "Invalid --max-new-tokens '$MAX_NEW_TOKENS'" >&2
        exit 2
        ;;
esac

mount_sglang_disk() {
    mkdir -p "$SGLANG_MOUNT" /tmp/triton_cache /tmp/cache
    if ! mountpoint -q "$SGLANG_MOUNT"; then
        if [ ! -e "$SGLANG_DEV" ]; then
            echo "SGLang data disk not found: $SGLANG_DEV" >&2
            exit 1
        fi
        mount -t ext4 -o ro "$SGLANG_DEV" "$SGLANG_MOUNT"
    fi
}

export_common_env() {
    export PATH="$SGLANG_MOUNT/venv/bin:$SGLANG_MOUNT/python/bin:$PATH"
    export PYTHONPATH="$SCRIPT_DIR/stubs${PYTHONPATH:+:$PYTHONPATH}"
    export TRITON_CACHE_DIR=/tmp/triton_cache
    export XDG_CACHE_HOME=/tmp/cache
    export HF_HUB_OFFLINE=1
    export TRANSFORMERS_OFFLINE=1
    export SGLANG_USE_MODELSCOPE=false
    export SGLANG_USE_AITER=0

    # Avoid 10s SDMA interrupt timeouts and use BAR-mapped code objects.
    export HSA_ENABLE_INTERRUPT=0
    export HSA_CO_DMACOPY_SIZE=1073741824
    export HSA_NO_SCRATCH_RECLAIM=1
    unset HSA_ENABLE_SDMA || true
}

configure_cluster_rdma() {
    local rank="$1"
    local ip="10.0.0.$((rank + 1))"
    local peer_ip="10.0.0.$((2 - rank))"
    local mac="52:54:00:00:00:0${rank}"
    local ifname=""

    for p in /sys/class/net/*; do
        if [ -r "$p/address" ] && [ "$(cat "$p/address")" = "$mac" ]; then
            ifname="$(basename "$p")"
            break
        fi
    done
    if [ -z "$ifname" ]; then
        echo "Cluster NIC with MAC $mac not found" >&2
        exit 1
    fi

    ip addr flush dev "$ifname" || true
    ip addr add "${ip}/24" dev "$ifname"
    ip link set "$ifname" up
    local peer_up=0
    for _ in $(seq 1 60); do
        if ping -c 1 -W 1 "$peer_ip" >/dev/null 2>&1; then
            peer_up=1
            break
        fi
        sleep 1
    done
    if [ "$peer_up" -ne 1 ]; then
        echo "Peer $peer_ip unreachable on $ifname" >&2
        exit 1
    fi

    # Exchange Ionic RDMA GID 0 + MAC and set static IPv6 neighbor.
    python3 - "$rank" "$ip" "$peer_ip" <<'PY'
import ipaddress
import json
from pathlib import Path
import socket
import subprocess
import sys
import time

rank, my_ip, peer_ip = int(sys.argv[1]), sys.argv[2], sys.argv[3]
gid_p = Path("/sys/class/infiniband/rocep5s0/ports/1/gids/0")
ndev_p = Path("/sys/class/infiniband/rocep5s0/ports/1/gid_attrs/ndevs/0")
deadline = time.monotonic() + 30
while True:
    addr = ipaddress.IPv6Address(gid_p.read_text().strip())
    if not addr.is_unspecified:
        break
    if time.monotonic() > deadline:
        raise RuntimeError("timed out waiting for non-zero GID 0")
    time.sleep(0.2)

ndev = ndev_p.read_text().strip()
my_mac = Path(f"/sys/class/net/{ndev}/address").read_text().strip()
payload = json.dumps({"gid": str(addr), "mac": my_mac}).encode()

if rank == 0:
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind((my_ip, 29499))
    srv.listen(1)
    conn, _ = srv.accept()
    peer = json.loads(conn.recv(4096).decode())
    conn.sendall(payload)
    conn.close()
    srv.close()
else:
    for _ in range(60):
        try:
            c = socket.create_connection((peer_ip, 29499), timeout=2)
            c.sendall(payload)
            peer = json.loads(c.recv(4096).decode())
            c.close()
            break
        except OSError:
            time.sleep(0.5)
    else:
        raise RuntimeError("failed to exchange RDMA GID with node 0")

subprocess.run(
    [
        "ip", "-6", "neigh", "replace", peer["gid"],
        "lladdr", peer["mac"], "nud", "permanent", "dev", ndev,
    ],
    check=True,
)
print(
    f"[node {rank}] RDMA GID0={addr} <-> peer GID0={peer['gid']}",
    flush=True,
)
PY

    ulimit -l unlimited
    export NCCL_HOSTID="$ip"
    export NCCL_DEBUG=INFO
    export NCCL_DEBUG_SUBSYS=INIT,NET
    export NCCL_SOCKET_IFNAME="=$ifname"
    export GLOO_SOCKET_IFNAME="$ifname"
    export TP_SOCKET_IFNAME="$ifname"
    export NCCL_NET=IB
    export NCCL_IB_HCA="=rocep5s0"
    export NCCL_IB_GID_INDEX=0
    export NCCL_NET_GDR_LEVEL=LOC
    export NCCL_P2P_DISABLE=0
    export NCCL_P2P_LEVEL=SYS
    export NCCL_SHM_DISABLE=1
    export NCCL_CUMEM_ENABLE=0
    export NCCL_MAX_NCHANNELS=1
    export NCCL_PROTO=Simple
    export NCCL_IB_QPS_PER_CONNECTION=1
}

mount_sglang_disk
export_common_env

if [ "$MODE" = "single" ]; then
    exec "$SGLANG_MOUNT/venv/bin/python" "$SCRIPT_DIR/run_single.py" \
        --model-path "$MODEL_PATH" \
        --max-new-tokens "$MAX_NEW_TOKENS"
fi

configure_cluster_rdma "$RANK"

COMMON_ARGS=(
    --model-path "$MODEL_PATH"
    --tp-size 2
    --pp-size 2
    --nnodes 2
    --node-rank "$RANK"
    --dist-init-addr 10.0.0.1:29500
    --attention-backend triton
    --sampling-backend pytorch
    --disable-custom-all-reduce
    --disable-cuda-graph
    --disable-overlap-schedule
    --triton-attention-num-kv-splits 1
    --mem-fraction-static 0.30
    --max-total-tokens 512
    --context-length 512
    --dtype float16
    --watchdog-timeout 3600
    --log-level info
)

if [ "$RANK" = "1" ]; then
    exec "$SGLANG_MOUNT/venv/bin/python" -m sglang.launch_server \
        "${COMMON_ARGS[@]}"
fi

t0=$(date +%s)
"$SGLANG_MOUNT/venv/bin/python" -m sglang.launch_server \
    "${COMMON_ARGS[@]}" --host 0.0.0.0 --port "$PORT" &
SRV_PID=$!
trap 'kill "$SRV_PID" 2>/dev/null || true' EXIT

ready=0
for _ in $(seq 1 900); do
    if ! kill -0 "$SRV_PID" 2>/dev/null; then
        echo "SGLang server exited early" >&2
        wait "$SRV_PID" || true
        exit 1
    fi
    if curl -sf "http://127.0.0.1:${PORT}/health" >/dev/null 2>&1; then
        ready=1
        break
    fi
    sleep 2
done
if [ "$ready" -ne 1 ]; then
    echo "Timed out waiting for SGLang /health" >&2
    exit 1
fi
t1=$(date +%s)
echo "SGLang 2x2 (PP=2, TP=2) ready in $((t1 - t0))s"

t2=$(date +%s)
PAYLOAD='{"input_ids":[1,320,275,201,5134,2,201,1,1078,538,501,201],'
PAYLOAD+="\"sampling_params\":{\"temperature\":0.0,"
PAYLOAD+="\"max_new_tokens\":${MAX_NEW_TOKENS}},"
PAYLOAD+='"return_logprob":true}'
RESP=$(curl -sf -X POST "http://127.0.0.1:${PORT}/generate" \
    -H "Content-Type: application/json" \
    -d "$PAYLOAD")
t3=$(date +%s)
echo "Generation done in $((t3 - t2))s"
echo "SGLANG_2X2_RESPONSE: $RESP"
