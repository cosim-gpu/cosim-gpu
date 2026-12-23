#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Stage guest 9p share and generate a cosim --overlay YAML for SGLang."""

from __future__ import annotations

import argparse
from pathlib import Path
import shutil
import yaml

SAMPLE_DIR = Path(__file__).resolve().parent
REPO_ROOT = SAMPLE_DIR.parents[1]


def _paths_overlap(a: Path, b: Path) -> bool:
    return a == b or a in b.parents or b in a.parents


def stage_share_dir(
    share_dir: Path,
    model_dir: Path,
    mode: str,
    *,
    force: bool = False,
    extra_protected: tuple[Path, ...] = (),
) -> Path:
    """Populate a read-only 9p share with sample, model, and device scripts."""
    if share_dir.is_symlink():
        raise ValueError(f"refusing symlink share directory: {share_dir}")
    src_model = model_dir.resolve()
    dst_share = share_dir.resolve()
    if not src_model.is_dir():
        raise FileNotFoundError(f"model directory not found: {src_model}")
    protected_paths = (
        src_model,
        SAMPLE_DIR,
        REPO_ROOT / "resources/devices",
        *(p.resolve() for p in extra_protected),
    )
    for protected in protected_paths:
        if _paths_overlap(protected, dst_share):
            raise ValueError(
                f"share directory must not overlap {protected}: {dst_share}"
            )
    if dst_share.exists():
        if not force:
            raise FileExistsError(
                f"share directory already exists (pass --force): {dst_share}"
            )
        shutil.rmtree(dst_share)

    dst_share.mkdir(parents=True)
    shutil.copytree(
        SAMPLE_DIR,
        dst_share / "sglang",
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
    )
    shutil.copytree(src_model, dst_share / "model")
    shutil.copytree(REPO_ROOT / "resources/devices/gpu/mi455x",
                    dst_share / "gpu")
    if mode == "2x2":
        shutil.copytree(REPO_ROOT / "resources/devices/nic/ionic",
                        dst_share / "nic")
    return dst_share


def build_overlay(
    mode: str,
    data_img: Path,
    share_dir: Path,
    run_dir: Path | None = None,
    memory: str = "12G",
    cpus: int = 8,
) -> dict:
    """Return an overlay document attaching sglang-data.img and 9p share."""
    data_disk = {
        "id": "sglang",
        "path": str(data_img),
        "bus": "virtio",
        "format": "raw",
        "readonly": True,
        "shared": True,
    }
    virtfs_args = [
        "-virtfs",
        f"local,path={share_dir},mount_tag=cosimci,"
        "security_model=none,readonly=on",
    ]
    if mode == "single":
        return {
            "version": 1,
            "machines": [
                {
                    "id": "m0",
                    "vhost": {
                        "memory": memory,
                        "cpus": cpus,
                        "args": virtfs_args,
                        "disks": [data_disk],
                    },
                }
            ],
        }

    if mode != "2x2":
        raise ValueError(f"unsupported mode: {mode}")
    if run_dir is None:
        raise ValueError("--run-dir is required for 2x2 mode")

    ctrl0 = run_dir / "ctrl-0"
    ctrl1 = run_dir / "ctrl-1"

    def machine_entry(mid: str, mac: str, local: Path, remote: Path) -> dict:
        args = [
            *virtfs_args,
            "-netdev",
            "hubport,id=cluster,hubid=0",
            "-device",
            f"virtio-net-pci,netdev=cluster,mac={mac}",
            "-netdev",
            f"dgram,id=ctrl1,local.type=unix,local.path={local},"
            f"remote.type=unix,remote.path={remote}",
            "-netdev",
            "hubport,id=hub1,hubid=0,netdev=ctrl1",
        ]
        return {
            "id": mid,
            "vhost": {
                "memory": memory,
                "cpus": cpus,
                "args": args,
                "disks": [data_disk],
            },
        }

    return {
        "version": 1,
        "machines": [
            machine_entry("m0", "52:54:00:00:00:00", ctrl0, ctrl1),
            machine_entry("m1", "52:54:00:00:00:01", ctrl1, ctrl0),
        ],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=["single", "2x2"], required=True)
    parser.add_argument("--data-img", type=Path, required=True)
    parser.add_argument("--share-dir", type=Path, required=True)
    parser.add_argument("--model-dir", type=Path, required=True)
    parser.add_argument("--run-dir", type=Path)
    parser.add_argument("--memory", default="12G")
    parser.add_argument("--cpus", type=int, default=8)
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()

    data_img = args.data_img.resolve()
    output = args.output.resolve()
    if args.output.is_symlink() or output == data_img:
        raise ValueError(
            f"invalid overlay output path (collides with data-img or symlink): "
            f"{args.output}"
        )

    staged = stage_share_dir(
        args.share_dir,
        args.model_dir,
        args.mode,
        force=args.force,
        extra_protected=(data_img, output),
    )
    doc = build_overlay(
        mode=args.mode,
        data_img=data_img,
        share_dir=staged,
        run_dir=args.run_dir.resolve() if args.run_dir else None,
        memory=args.memory,
        cpus=args.cpus,
    )
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(
        yaml.safe_dump(doc, sort_keys=False), encoding="utf-8"
    )
    print(f"Staged share at {staged} and wrote overlay to {output}")


if __name__ == "__main__":
    main()
