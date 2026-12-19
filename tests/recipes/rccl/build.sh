#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
set -euo pipefail
share="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
rocm="${ROCM_PATH:-/opt/rocm}"
g++ -O2 -Wall -Wextra -Werror -D__HIP_PLATFORM_AMD__ -I"$rocm/include" \
    "$share/collectives.cpp" -L"$rocm/lib" -lrccl -lamdhip64 \
    -o /tmp/collectives
