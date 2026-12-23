#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Untie tie_word_embeddings in a safetensors model copy for PP > 1.

When `tie_word_embeddings` is true in `config.json`, SGLang's LlamaForCausalLM
aliases `lm_head` to `model.embed_tokens`, which is a `PPMissingLayer` on
non-zero pipeline stages. Materializing an explicit `lm_head.weight` tensor
copy and setting `tie_word_embeddings` to false preserves exact weights while
allowing `pp_size > 1`.
"""

import argparse
import json
from pathlib import Path
import shutil
import struct


def _paths_overlap(a: Path, b: Path) -> bool:
    return a == b or a in b.parents or b in a.parents


def untie_model(
    src_dir: Path, dst_dir: Path, *, force: bool = False
) -> None:
    """Copy a model directory and materialize lm_head.weight if tied."""
    if dst_dir.is_symlink():
        raise ValueError(f"refusing symlink destination: {dst_dir}")
    src = src_dir.resolve()
    dst = dst_dir.resolve()
    if not src.is_dir():
        raise FileNotFoundError(f"source directory not found: {src}")
    if _paths_overlap(src, dst):
        raise ValueError(
            f"source and destination paths must not overlap: {src} vs {dst}"
        )
    if dst.exists():
        if not force:
            raise FileExistsError(
                f"destination already exists (pass --force to replace): {dst}"
            )
        shutil.rmtree(dst)
    shutil.copytree(src, dst)

    cfg_path = dst / "config.json"
    cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    cfg["tie_word_embeddings"] = False
    cfg_path.write_text(
        json.dumps(cfg, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )

    sf_path = dst / "model.safetensors"
    raw = sf_path.read_bytes()
    if len(raw) < 8:
        raise ValueError(f"invalid safetensors file: {sf_path}")
    hlen = struct.unpack("<Q", raw[:8])[0]
    if 8 + hlen > len(raw):
        raise ValueError(f"truncated safetensors header: {sf_path}")

    header = json.loads(raw[8 : 8 + hlen].decode("utf-8"))
    body = raw[8 + hlen :]
    if "lm_head.weight" in header:
        return
    if "model.embed_tokens.weight" not in header:
        raise KeyError("model.embed_tokens.weight not found in safetensors")

    emb = header["model.embed_tokens.weight"]
    start, end = emb["data_offsets"]
    if not (0 <= start <= end <= len(body)):
        raise ValueError(f"invalid embed_tokens offsets: {start}..{end}")
    emb_bytes = body[start:end]

    new_start = len(body)
    new_end = new_start + len(emb_bytes)
    header["lm_head.weight"] = {
        "dtype": emb["dtype"],
        "shape": emb["shape"],
        "data_offsets": [new_start, new_end],
    }
    new_hdr = json.dumps(header, separators=(",", ":")).encode("utf-8")
    sf_path.write_bytes(
        struct.pack("<Q", len(new_hdr)) + new_hdr + body + emb_bytes
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("src", type=Path, help="Source HuggingFace model dir")
    parser.add_argument("dst", type=Path, help="Output untied model dir")
    parser.add_argument(
        "--force",
        action="store_true",
        help="Replace an existing non-overlapping destination directory",
    )
    args = parser.parse_args()
    untie_model(args.src, args.dst, force=args.force)
    print(f"Wrote untied model to {args.dst}")


if __name__ == "__main__":
    main()
