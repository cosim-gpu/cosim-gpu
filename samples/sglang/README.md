# SPDX-License-Identifier: Apache-2.0
# SGLang LLM Inference on Simulated MI455X (Single-Node & 2x2 RDMA)

This sample runs [SGLang](https://github.com/sgl-project/sglang) 0.5.19 on
simulated AMD MI455X GPUs (`gfx1250-strict`) booted by `cosim-gpu`, in both:

- **1 Node x 2 GPUs (`TP=1`)**: `resources/machines/mi455x-ionic-2.yaml`
- **2 Nodes x 2 GPUs (`PP=2, TP=2`)**: `resources/clusters/mi455x-ionic-2x2.yaml`
  using intra-node P2P/IPC (`TP=2`) and inter-node Ionic RoCE RDMA (`NET/IB`,
  host-staged via `NCCL_NET_GDR_LEVEL=LOC` to match `tests/recipes/rccl/run.sh`,
  `PP=2`).

## Why `HSA_ENABLE_INTERRUPT=0` Matters

On `rocjitsu`, ROCr defaults to interrupt-driven signal waits
(`HSA_ENABLE_INTERRUPT=1`), which can trigger repeated 10-second `amdgpu` SDMA
ring timeouts under high-frequency PyTorch/Triton launches. Setting:

```bash
export HSA_ENABLE_INTERRUPT=0
export HSA_CO_DMACOPY_SIZE=1073741824
export HSA_NO_SCRATCH_RECLAIM=1
```

switches ROCr to shared-memory signal polling and BAR-mapped code-object loads,
cutting `MiniMind2-Small` inference latency from ~27 minutes down to seconds.

## 1. Build the Read-Only SGLang Data Disk (Once)

Guest OS images intentionally stay lean and do not bundle PyTorch or LLM
weights. Build a shared read-only ext4 disk image (`sglang-data.img`) on the
host that can be attached to one or more guests via `--overlay`:

```bash
bash samples/sglang/build_data_disk.sh \
    --output build/tmp/sglang/sglang-data.img
```

When using pipeline parallelism (`PP > 1`) with a model whose `config.json`
sets `"tie_word_embeddings": true` (such as `MiniMind2-Small`), run the helper
to materialize an explicit `lm_head.weight` copy so the final PP stage builds
a real `ParallelLMHead`:

```bash
python3 samples/sglang/untie_lm_head.py \
    /path/to/MiniMind2-Small \
    build/tmp/sglang/MiniMind2-Small-untied
```

## 2. Single-Node MI455X (`1 Node x 2 GPUs`)

Stage the 9p share (`sglang/`, `model/`, `gpu/`) and generate the overlay that
attaches `sglang-data.img` (mounted by label `sglang-rocm`), then launch:

```bash
python3 samples/sglang/make_overlay.py \
    --mode single \
    --data-img build/tmp/sglang/sglang-data.img \
    --model-dir /path/to/MiniMind2-Small \
    --share-dir build/tmp/sglang/share-single \
    --output build/tmp/sglang/overlay-single.yaml

cosim run --run-dir .cosim/sglang \
    --overlay build/tmp/sglang/overlay-single.yaml \
    resources/machines/mi455x-ionic-2.yaml &
socat -,raw,echo=0 unix-connect:.cosim/sglang/m0/serial.sock
```

Inside the guest, mount the 9p share, initialize MI455X, and run SGLang:

```bash
mkdir -p /mnt/cosim-ci && \
    mount -t 9p -o trans=virtio,version=9p2000.L,ro cosimci /mnt/cosim-ci
COSIM_DEVICE_DIR=/mnt/cosim-ci/gpu bash /mnt/cosim-ci/gpu/initialize.sh
bash /mnt/cosim-ci/sglang/run_node.sh single \
    --model-path /mnt/cosim-ci/model \
    --max-new-tokens 24
```

Measured on `mi455x-ionic-2.yaml` (`MiniMind2-Small`, FP16, Triton attention):

- Weight load: `4.39s` | Engine ready: `26.3s`
- Prefill (12 tok) + decode (9 tok to EOS): `83.3s`

## 3. Multi-Node MI455X + Ionic RDMA (`2 Nodes x 2 GPUs, PP=2 TP=2`)

Stage the 2x2 share (`sglang/`, `model/`, `gpu/`, `nic/`) with the untied
model and generate the 2x2 overlay (which attaches the shared `sglang-data.img`
disk and provisions the `virtio-net-pci` control-plane NICs
`52:54:00:00:00:00` and `52:54:00:00:00:01`):

```bash
python3 samples/sglang/make_overlay.py \
    --mode 2x2 \
    --data-img build/tmp/sglang/sglang-data.img \
    --model-dir build/tmp/sglang/MiniMind2-Small-untied \
    --share-dir build/tmp/sglang/share-2x2 \
    --run-dir .cosim/sglang-2x2 \
    --output build/tmp/sglang/overlay-2x2.yaml

cosim run --run-dir .cosim/sglang-2x2 \
    --overlay build/tmp/sglang/overlay-2x2.yaml \
    resources/clusters/mi455x-ionic-2x2.yaml &
```

Attach to `m1` and `m0` serial consoles, mount `/mnt/cosim-ci`, initialize
both MI455X and Ionic NIC drivers, then start rank 1 on `m1` and rank 0 on
`m0`:

```bash
# On both m1 and m0
mkdir -p /mnt/cosim-ci && \
    mount -t 9p -o trans=virtio,version=9p2000.L,ro cosimci /mnt/cosim-ci
COSIM_DEVICE_DIR=/mnt/cosim-ci/gpu bash /mnt/cosim-ci/gpu/initialize.sh
COSIM_DEVICE_DIR=/mnt/cosim-ci/nic bash /mnt/cosim-ci/nic/initialize.sh

# On m1 (10.0.0.2, PP stage 1, TP=2)
bash /mnt/cosim-ci/sglang/run_node.sh pp2-tp2 1 \
    --model-path /mnt/cosim-ci/model

# On m0 (10.0.0.1, PP stage 0, TP=2, serves HTTP :30000 and sends /generate)
bash /mnt/cosim-ci/sglang/run_node.sh pp2-tp2 0 \
    --model-path /mnt/cosim-ci/model \
    --max-new-tokens 24
```

`run_node.sh pp2-tp2` exchanges each node's Ionic RDMA `GID 0` and MAC over
the cluster control interface, installs the static IPv6 neighbor entry
required by `rocm-ernic`, configures `NCCL_NET=IB` / `rocep5s0` /
`NCCL_IB_GID_INDEX=0`, and runs SGLang with `--pp-size 2 --tp-size 2`.

Measured on `mi455x-ionic-2x2.yaml` (`MiniMind2-Small-untied`, FP16):

- Weight load: `4.90s` | Distributed server ready: `86s`
- Prefill (12 tok): `1.11 tok/s` (1.76x faster than single GPU)
- Full reply (11 tok to EOS): `98.8s`
