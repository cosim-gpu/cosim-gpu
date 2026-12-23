# SPDX-License-Identifier: Apache-2.0

"""Run a rocjitsu device model selected by a device recipe."""

import argparse
import json
import os
from pathlib import Path
import re
import tomllib

import yaml


def vram_aperture_bytes(config):
    """Derive a power-of-two BAR0 aperture from amdgpu.conf vramlimit."""
    conf = config.with_name("amdgpu.conf")
    limit_mib = 0
    if conf.is_file():
        for line in conf.read_text().splitlines():
            line = line.split("#", 1)[0]
            if not re.match(r"^\s*options\s+amdgpu\b", line):
                continue
            match = re.search(r"\bvramlimit=(\d+)\b", line)
            if match:
                limit_mib = int(match.group(1))
    if limit_mib > 0:
        vram_bytes = limit_mib << 20
        return 1 << (vram_bytes - 1).bit_length()
    return 1 << 30


def local_fabric(base_id, count):
    """One rocjitsu node and one switch for the sibling VFIO endpoints."""
    gpus = []
    endpoints = [{"id": "if_sw", "kind": "switch"}]
    links = []
    for i in range(count):
        name = f"g{i}"
        gpus.append({
            "id": name, "gpu_id": base_id + i, "unique_id": base_id + i,
            "location_id": (3 + i) << 8, "drm_render_minor": 128 + i,
        })
        endpoints.append({"id": f"if_{name}", "kind": "gpu", "gpu": name})
        links.append({
            "src": f"if_{name}",
            "dst": "if_sw",
            "link_class": "infinity_fabric",
        })
    return {
        "nodes": [{"id": "node0", "gpus": gpus}],
        "endpoints": endpoints,
        "links": links,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model-config", type=Path, required=True)
    parser.add_argument("--vfio-socket", nargs="+", required=True)
    parser.add_argument("--output-config", type=Path, required=True)
    parser.add_argument("--extra", nargs=argparse.REMAINDER, default=[])
    args = parser.parse_args()

    config = args.model_config.resolve()
    document = yaml.safe_load(config.read_text())
    if document.get("version") != 1:
        parser.error("unsupported device recipe version")
    model = config.with_name(document["recipe"]["model"])
    profile = yaml.safe_load(model.read_text())
    identity = tomllib.loads(config.with_name("device.toml").read_text())["pci"]
    gpu = profile["vm"]["gpu"]
    device = gpu["device"]
    if len(args.vfio_socket) > 1:
        # Expose the full guest VRAM limit through the BAR for peer access.
        gpu["pci"] = {"vram_aperture_bytes": vram_aperture_bytes(config)}
        profile["system"] = local_fabric(
            device["gpu_id"], len(args.vfio_socket)
        )
        profile.update(
            num_threads=1,
            cpu_dispatch_threads=1,
            async_helper_threads=0,
        )
    for name in ("vendor_id", "device_id"):
        if name in device:
            parser.error(f"model {name} belongs in device.toml")
        device[name] = identity[name]
    output_config = args.output_config.resolve()
    output_config.parent.mkdir(parents=True, exist_ok=True)
    output_config.write_text(json.dumps(profile, indent=2) + "\n")

    binary = os.environ["COSIM_SIMULATOR_BINARY"]
    os.execvp(
        binary,
        [
            binary,
            "--config",
            str(output_config),
            *(
                arg
                for path in args.vfio_socket
                for arg in ("--vfio-socket", path)
            ),
            *args.extra,
        ],
    )


if __name__ == "__main__":
    main()
