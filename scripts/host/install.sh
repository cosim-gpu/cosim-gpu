#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Install a prebuilt cosim-gpu runtime (and optionally its MI455X guest image).

set -euo pipefail

DEFAULT_REPO="cosim-gpu/cosim-gpu"
DEFAULT_TAG=""

REPO="${COSIM_REPO:-$DEFAULT_REPO}"
TAG="${COSIM_TAG:-$DEFAULT_TAG}"
DIR="${COSIM_DIR:-${XDG_DATA_HOME:-$HOME/.local/share}/cosim-gpu}"
BIN="${COSIM_BIN:-$HOME/.local/bin}"
INSTALL_RUNTIME=1
INSTALL_IMAGE=0

usage() {
    cat <<EOF
Usage: install.sh [--image | --only-image] [--tag TAG] [--dir DIR] [--bin DIR]
  --image       Install runtime and download the prebuilt MI455X guest image
  --only-image  Only download the prebuilt guest image into DIR
  --tag TAG     Release tag (default: ${DEFAULT_TAG:-from --tag or COSIM_TAG})
  --dir DIR     Install root (default: $DIR)
  --bin DIR     Symlink directory (default: $BIN)
EOF
}

while [ $# -gt 0 ]; do
    case "$1" in
        --image) INSTALL_IMAGE=1 ;;
        --only-image) INSTALL_RUNTIME=0; INSTALL_IMAGE=1 ;;
        --tag) TAG="${2:?missing value for --tag}"; shift ;;
        --dir) DIR="${2:?missing value for --dir}"; shift ;;
        --bin) BIN="${2:?missing value for --bin}"; shift ;;
        -h|--help) usage; exit 0 ;;
        *) echo "Unknown argument: $1" >&2; usage >&2; exit 2 ;;
    esac
    shift
done

if [ "$(uname -s)" != Linux ] || [ "$(uname -m)" != x86_64 ]; then
    echo "Prebuilt releases currently support Linux x86_64 only." >&2
    exit 1
fi
for cmd in curl zstd tar sha256sum; do
    command -v "$cmd" >/dev/null 2>&1 || {
        echo "Missing required tool: $cmd" >&2
        exit 1
    }
done
if [ -z "${COSIM_RELEASE_URL:-}" ] && [ -z "$TAG" ]; then
    echo "Release tag required: pass --tag <tag> or set COSIM_TAG." >&2
    exit 2
fi

default_url="https://github.com/${REPO}/releases/download/${TAG}"
BASE_URL="${COSIM_RELEASE_URL:-$default_url}"
tmp="$(mktemp -d)"
stage=""
cleanup() { rm -rf "$tmp" "$stage"; }
trap cleanup EXIT

fetch() {
    curl --fail --location --retry 3 --silent --show-error "$@"
}

check_name() {
    case "$1" in
        ""|*/*|*..*) echo "Unsafe filename in SHA256SUMS: $1" >&2; exit 1 ;;
    esac
}

echo "Fetching release checksums from ${BASE_URL}..."
fetch "${BASE_URL}/SHA256SUMS" -o "$tmp/SHA256SUMS"
mkdir -p "$DIR"
DIR="$(cd "$DIR" && pwd)"

if [ "$INSTALL_RUNTIME" -eq 1 ]; then
    if [ ! -f "$DIR/.cosim-gpu-install" ] && [ -n "$(ls -A "$DIR")" ]; then
        echo "Refusing to overwrite unmanaged non-empty dir: $DIR" >&2
        exit 1
    fi
    if [ -n "$TAG" ]; then
        runtime_file="cosim-gpu-${TAG}-linux-x86_64.tar.zst"
        mapfile -t rmatches < <(
            awk -v f="$runtime_file" '$2 == f {print $2}' "$tmp/SHA256SUMS"
        )
    else
        mapfile -t rmatches < <(
            awk '$2 ~ /^cosim-gpu-[^\/]+-linux-x86_64\.tar\.zst$/ {print $2}' \
                "$tmp/SHA256SUMS"
        )
    fi
    if [ "${#rmatches[@]}" -ne 1 ]; then
        echo "Expected 1 runtime archive, found ${#rmatches[@]}" >&2
        exit 1
    fi
    runtime_file="${rmatches[0]}"
    check_name "$runtime_file"
    echo "Downloading ${runtime_file}..."
    fetch --progress-bar "${BASE_URL}/${runtime_file}" -o "$tmp/$runtime_file"
    awk -v f="$runtime_file" '$2 == f' "$tmp/SHA256SUMS" \
        | (cd "$tmp" && sha256sum -c -)
    stage="$(mktemp -d "$DIR/.stage-runtime.XXXXXX")"
    zstd -dc "$tmp/$runtime_file" | tar -xf - -C "$stage"
    for entry in bin libexec resources LICENSE docs; do
        [ -e "$stage/$entry" ] || continue
        rm -rf "${DIR:?}/$entry"
        mv "$stage/$entry" "$DIR/$entry"
    done
    for sim in qemu rocjitsu rocm-ernic; do
        [ -e "$stage/build/$sim" ] || continue
        mkdir -p "$DIR/build"
        rm -rf "${DIR:?}/build/$sim"
        mv "$stage/build/$sim" "$DIR/build/$sim"
    done
    touch "$DIR/.cosim-gpu-install"
    rm -rf "$stage"
    stage=""
    mkdir -p "$BIN"
    for name in cosim cosim-install; do
        if [ -e "$BIN/$name" ] && [ ! -L "$BIN/$name" ]; then
            echo "Refusing to overwrite unmanaged file: $BIN/$name" >&2
            exit 1
        fi
        ln -sf "$DIR/bin/$name" "$BIN/$name"
    done
    echo "Installed cosim runtime to $DIR (linked in $BIN)."
fi

if [ "$INSTALL_IMAGE" -eq 1 ]; then
    if [ -n "$TAG" ]; then
        mapfile -t parts < <(awk -v suf="-${TAG}.tar.zst.part" '
            index($2, "cosim-image-") == 1 && index($2, suf) > 0 {print $2}
        ' "$tmp/SHA256SUMS" | sort)
    else
        mapfile -t parts < <(
            awk '$2 ~ /^cosim-image-[^\/]+\.tar\.zst\.part[0-9]+$/ {print $2}' \
                "$tmp/SHA256SUMS" | sort
        )
    fi
    if [ "${#parts[@]}" -eq 0 ]; then
        echo "Guest image parts not found in SHA256SUMS" >&2
        exit 1
    fi
    prefix="${parts[0]%.part*}"
    idx=0
    for part in "${parts[@]}"; do
        check_name "$part"
        expected="$(printf '%s.part%02d' "$prefix" "$idx")"
        if [ "$part" != "$expected" ]; then
            echo "Mixed or non-contiguous parts: expected $expected" >&2
            exit 1
        fi
        idx=$((idx + 1))
        echo "Downloading ${part}..."
        fetch --progress-bar "${BASE_URL}/${part}" -o "$tmp/$part"
    done
    for part in "${parts[@]}"; do
        awk -v f="$part" '$2 == f' "$tmp/SHA256SUMS"
    done | (cd "$tmp" && sha256sum -c -)
    stage="$(mktemp -d "$DIR/.stage-image.XXXXXX")"
    echo "Extracting guest image..."
    (cd "$tmp" && cat "${parts[@]}") | zstd -dc | tar -xf - -C "$stage"
    mapfile -t manifests < <(find "$stage/build/images" -name manifest.json)
    if [ "${#manifests[@]}" -ne 1 ]; then
        echo "Expected 1 guest image bundle, found ${#manifests[@]}" >&2
        exit 1
    fi
    rel="${manifests[0]#"$stage"/}"
    rel_dir="${rel%/manifest.json}"
    if [ -e "$DIR/$rel_dir" ] && [ ! -f "$DIR/.cosim-gpu-install" ]; then
        echo "Refusing to overwrite image in unmanaged dir: $DIR/$rel_dir" >&2
        exit 1
    fi
    mkdir -p "$DIR/$(dirname "$rel_dir")"
    rm -rf "${DIR:?}/$rel_dir"
    mv "$stage/$rel_dir" "$DIR/$rel_dir"
    rm -rf "$stage"
    stage=""
    echo "Installed guest image into $DIR/$rel_dir."
fi

case ":$PATH:" in
    *":$BIN:"*) ;;
    *) echo "Note: add '$BIN' to your PATH to run 'cosim' directly." ;;
esac
if [ "$INSTALL_IMAGE" -eq 0 ]; then
    echo "Next: run 'cosim-install --only-image' to fetch the guest image."
else
    echo "Ready! Launch a session with:"
    echo "  cosim run \"$DIR/resources/machines/mi455x-ionic-2.yaml\""
fi
