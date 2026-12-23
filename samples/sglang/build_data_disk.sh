#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Build a read-only ext4 data disk containing CPython 3.12, PyTorch ROCm 10.3
# (gfx1250), Triton, and SGLang 0.5.19 without requiring root mounts.
#
# Usage:
#   build_data_disk.sh --output PATH [--size-mb 12288] [--rocm-snapshot DATE]

set -euo pipefail

OUTPUT=""
SIZE_MB=12288
ROCM_SNAPSHOT="20261111"
SGLANG_VERSION="0.5.19"
PYTHON_VERSION="3.12.11"
WHL_INDEX="https://nightly.repo.amd.com/rocm/whl-next/"

usage() {
    cat <<EOF
Usage: build_data_disk.sh --output PATH [options]
  --output PATH         Output ext4 disk image path
  --size-mb MB          Ext4 image size in MiB (default: $SIZE_MB)
  --rocm-snapshot DATE  ROCm 10.3 nightly snapshot (default: $ROCM_SNAPSHOT)
  --sglang-version VER  SGLang version (default: $SGLANG_VERSION)
EOF
}

while [ $# -gt 0 ]; do
    case "$1" in
        --output) OUTPUT="${2:?missing --output}"; shift ;;
        --size-mb) SIZE_MB="${2:?missing --size-mb}"; shift ;;
        --rocm-snapshot)
            ROCM_SNAPSHOT="${2:?missing --rocm-snapshot}"; shift ;;
        --sglang-version)
            SGLANG_VERSION="${2:?missing --sglang-version}"; shift ;;
        -h|--help) usage; exit 0 ;;
        *) echo "Unknown argument: $1" >&2; usage >&2; exit 2 ;;
    esac
    shift
done

if [ -z "$OUTPUT" ]; then
    usage >&2
    exit 2
fi

for tool in uv mke2fs truncate; do
    command -v "$tool" >/dev/null 2>&1 || {
        echo "Missing required tool: $tool" >&2
        exit 1
    }
done

stage="$(cd "$(mktemp -d)" && pwd -P)"
cleanup() { rm -rf "$stage"; }
trap cleanup EXIT

echo "Installing standalone CPython $PYTHON_VERSION..."
UV_PYTHON_INSTALL_DIR="$stage/py-install" \
    uv python install --managed-python "$PYTHON_VERSION"
py_bin="$(UV_PYTHON_INSTALL_DIR="$stage/py-install" \
    uv python find --managed-python --no-project "$PYTHON_VERSION")"
py_home="$(cd "$(dirname "$py_bin")/.." && pwd -P)"
case "$py_home" in
    "$stage/py-install/"*) ;;
    *)
        echo "Unexpected Python home outside staging dir: $py_home" >&2
        exit 1
        ;;
esac
mv "$py_home" "$stage/python"

echo "Creating venv at $stage/venv..."
"$stage/python/bin/python3" -m venv --copies "$stage/venv"

echo "Installing PyTorch ROCm 10.3 (snapshot $ROCM_SNAPSHOT, gfx1250)..."
uv pip install --python "$stage/venv/bin/python" \
    --extra-index-url "$WHL_INDEX" \
    "torch==2.13.0+rocm10.3.0a${ROCM_SNAPSHOT}" \
    amd-torch-device-gfx1250 \
    rocm-sdk-device-gfx1250 \
    "triton==3.9.0+git0a6e13e6.rocm10.3.0a${ROCM_SNAPSHOT}"

echo "Installing SGLang $SGLANG_VERSION (ROCm/non-CUDA deps)..."
uv pip install --python "$stage/venv/bin/python" --no-deps \
    "sglang==${SGLANG_VERSION}"
uv pip install --python "$stage/venv/bin/python" \
    aiohttp anthropic blake3 compressed-tensors datasets einops fastapi gguf \
    httptools huggingface_hub interegular IPython llguidance modelscope \
    msgspec ninja numpy openai orjson outlines packaging partial-json-parser \
    pillow prometheus-client psutil pybase64 pydantic python-multipart pyzmq \
    requests rpyc safetensors scipy sentencepiece setproctitle \
    smg-grpc-servicer tokenizers tqdm transformers uvicorn uvloop xgrammar

# Rewrite venv shebangs and pyvenv.cfg paths to the guest mount (/mnt/sglang).
python3 - "$stage/venv" "$stage" <<'PY'
from pathlib import Path
import sys

venv_dir = Path(sys.argv[1])
old = sys.argv[2].encode()
new = b"/mnt/sglang"
for path in (venv_dir / "bin").iterdir():
    if not path.is_file():
        continue
    data = path.read_bytes()
    if data.startswith(b"#!") and old in data[:256]:
        path.write_bytes(data.replace(old, new, 1))
cfg = venv_dir / "pyvenv.cfg"
if cfg.is_file():
    cfg.write_bytes(cfg.read_bytes().replace(old, new))
PY

mkdir -p "$(dirname "$OUTPUT")"
rm -f "$OUTPUT"
truncate -s "${SIZE_MB}M" "$OUTPUT"
mke2fs -t ext4 -d "$stage" -L sglang-rocm "$OUTPUT"
echo "Created $OUTPUT (${SIZE_MB} MiB)."
