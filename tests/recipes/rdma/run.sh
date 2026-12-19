#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
set -euo pipefail
share="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
exec timeout --kill-after=10 "$2" python3 "$share/run.py" "$share"
