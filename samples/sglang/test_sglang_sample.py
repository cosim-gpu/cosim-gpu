# SPDX-License-Identifier: Apache-2.0
"""Host-side unit tests for samples/sglang helpers."""

import importlib
import json
from pathlib import Path
import struct
import sys
import tempfile
import unittest

SAMPLE_DIR = Path(__file__).resolve().parent


def _load_module(name: str):
    sys.path.insert(0, str(SAMPLE_DIR))
    try:
        return importlib.import_module(name)
    finally:
        sys.path.remove(str(SAMPLE_DIR))


def _make_sample_model(model_dir: Path) -> bytes:
    model_dir.mkdir(parents=True, exist_ok=True)
    (model_dir / "config.json").write_text(
        json.dumps({"tie_word_embeddings": True, "vocab_size": 4}),
        encoding="utf-8",
    )
    payload = bytes(range(16))
    hdr = json.dumps(
        {
            "model.embed_tokens.weight": {
                "dtype": "F16",
                "shape": [4, 2],
                "data_offsets": [0, len(payload)],
            }
        },
        separators=(",", ":"),
    ).encode("utf-8")
    (model_dir / "model.safetensors").write_bytes(
        struct.pack("<Q", len(hdr)) + hdr + payload
    )
    return payload


class UntieLmHeadTests(unittest.TestCase):
    def test_untie_duplicates_embed_tokens_and_clears_flag(self):
        untie_lm_head = _load_module("untie_lm_head")
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "src"
            dst = Path(tmp) / "dst"
            payload = _make_sample_model(src)

            untie_lm_head.untie_model(src, dst)

            cfg = json.loads((dst / "config.json").read_text(encoding="utf-8"))
            self.assertFalse(cfg["tie_word_embeddings"])

            raw = (dst / "model.safetensors").read_bytes()
            hlen = struct.unpack("<Q", raw[:8])[0]
            out_hdr = json.loads(raw[8 : 8 + hlen].decode("utf-8"))
            body = raw[8 + hlen :]
            self.assertIn("lm_head.weight", out_hdr)
            s, e = out_hdr["lm_head.weight"]["data_offsets"]
            self.assertEqual(body[s:e], payload)
            self.assertEqual(out_hdr["lm_head.weight"]["shape"], [4, 2])

    def test_untie_rejects_overlap_and_existing_dst_without_force(self):
        untie_lm_head = _load_module("untie_lm_head")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "model"
            _make_sample_model(src)

            with self.assertRaises(ValueError):
                untie_lm_head.untie_model(src, src, force=True)
            with self.assertRaises(ValueError):
                untie_lm_head.untie_model(src, root, force=True)
            with self.assertRaises(ValueError):
                untie_lm_head.untie_model(src, src / "child", force=True)
            self.assertTrue((src / "model.safetensors").is_file())

            dst = root / "out"
            dst.mkdir()
            with self.assertRaises(FileExistsError):
                untie_lm_head.untie_model(src, dst)
            untie_lm_head.untie_model(src, dst, force=True)
            self.assertTrue((dst / "model.safetensors").is_file())

            victim = root / "victim"
            victim.mkdir()
            (victim / "keep.txt").write_text("safe", encoding="utf-8")
            link = root / "dst-link"
            link.symlink_to(victim)
            with self.assertRaises(ValueError):
                untie_lm_head.untie_model(src, link, force=True)
            self.assertTrue((victim / "keep.txt").is_file())


class MakeOverlayTests(unittest.TestCase):
    def test_2x2_overlay_provisions_control_nics_and_shared_disk(self):
        make_overlay = _load_module("make_overlay")
        doc = make_overlay.build_overlay(
            mode="2x2",
            data_img=Path("/tmp/sglang-data.img"),
            share_dir=Path("/tmp/share"),
            run_dir=Path("/tmp/run"),
        )
        self.assertEqual(len(doc["machines"]), 2)
        m0, m1 = doc["machines"]
        self.assertIn("virtio-net-pci,netdev=cluster,mac=52:54:00:00:00:00",
                      m0["vhost"]["args"])
        self.assertIn("virtio-net-pci,netdev=cluster,mac=52:54:00:00:00:01",
                      m1["vhost"]["args"])
        self.assertTrue(m0["vhost"]["disks"][0]["readonly"])
        self.assertTrue(m0["vhost"]["disks"][0]["shared"])

    def test_stage_share_populates_expected_layout(self):
        make_overlay = _load_module("make_overlay")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            model = root / "MiniMind2-Small"
            _make_sample_model(model)
            share = root / "share-2x2"
            staged = make_overlay.stage_share_dir(share, model, "2x2")
            self.assertTrue((staged / "sglang/run_node.sh").is_file())
            self.assertTrue((staged / "model/model.safetensors").is_file())
            self.assertTrue((staged / "gpu/initialize.sh").is_file())
            self.assertTrue((staged / "nic/initialize.sh").is_file())
            with self.assertRaises(FileExistsError):
                make_overlay.stage_share_dir(share, model, "2x2")

            data_img = share / "sglang-data.img"
            data_img.write_bytes(b"img")
            with self.assertRaises(ValueError):
                make_overlay.stage_share_dir(
                    share,
                    model,
                    "2x2",
                    force=True,
                    extra_protected=(data_img,),
                )
            self.assertTrue(data_img.is_file())


class SitecustomizeShimTests(unittest.TestCase):
    def test_lazy_stubs_and_sgl_kernel_ops_installed(self):
        stubs_dir = str(SAMPLE_DIR / "stubs")
        saved_meta = list(sys.meta_path)
        saved_mods = {
            k: sys.modules.pop(k)
            for k in list(sys.modules)
            if k == "sitecustomize"
            or k == "aiter"
            or k.startswith("aiter.")
            or k == "sgl_kernel"
            or k.startswith("sgl_kernel.")
        }
        sys.path.insert(0, stubs_dir)
        try:
            sc = importlib.import_module("sitecustomize")
            sc.install_shim()
            aiter_mod = importlib.import_module("aiter.ops.triton")
            self.assertEqual(aiter_mod.__path__, [])
            with self.assertRaises(RuntimeError):
                aiter_mod.unimplemented_kernel()
            kv_mod = importlib.import_module("sgl_kernel.kvcacheio")
            self.assertEqual(kv_mod.__path__, [])
            sk = importlib.import_module("sgl_kernel")
            self.assertTrue(callable(sk.rotary_embedding))
            self.assertTrue(callable(sk.silu_and_mul))
        finally:
            sys.path.remove(stubs_dir)
            sys.meta_path[:] = saved_meta
            for k in list(sys.modules):
                if (
                    k == "sitecustomize"
                    or k == "aiter"
                    or k.startswith("aiter.")
                    or k == "sgl_kernel"
                    or k.startswith("sgl_kernel.")
                ):
                    sys.modules.pop(k, None)
            sys.modules.update(saved_mods)


if __name__ == "__main__":
    unittest.main()
