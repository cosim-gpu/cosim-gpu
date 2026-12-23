# SPDX-License-Identifier: Apache-2.0
"""Minimal gfx1250 compatibility shim for SGLang 0.5.19 on ROCm 10.3.

Provides lazy placeholders for unguarded optional imports (`aiter.*` and
`sgl_kernel.kvcacheio`) and pure-PyTorch GPU implementations for
`sgl_kernel.rotary_embedding` and `sgl_kernel.silu_and_mul`, while letting
optional CUDA-only submodules (such as `sgl_kernel.allreduce`) raise
`ModuleNotFoundError` so SGLang cleanly falls back to NCCL/PyTorch.
"""

import importlib.abc
import importlib.machinery
import sys
import types


def _rotary_embedding(
    positions, query, key, head_size, cos_sin_cache, is_neox
):
    from sglang.srt.layers.rotary_embedding.utils import apply_rotary_emb

    pos = positions.flatten()
    num_tokens = pos.shape[0]
    rotary_dim = cos_sin_cache.shape[-1]
    cos_sin = cos_sin_cache.index_select(0, pos)
    cos, sin = cos_sin.chunk(2, dim=-1)

    q_view = query.view(num_tokens, -1, head_size)
    q_view[..., :rotary_dim].copy_(
        apply_rotary_emb(q_view[..., :rotary_dim], cos, sin, is_neox)
    )
    if key is not None:
        k_view = key.view(num_tokens, -1, head_size)
        k_view[..., :rotary_dim].copy_(
            apply_rotary_emb(k_view[..., :rotary_dim], cos, sin, is_neox)
        )


def _silu_and_mul(x, out):
    import torch.nn.functional as F

    d = x.shape[-1] // 2
    out.copy_(F.silu(x[..., :d]) * x[..., d:])


class _LazyStub(types.ModuleType):
    def __getattr__(self, name):
        if name == "__path__":
            return []
        if self.__name__ == "sgl_kernel":
            if name == "rotary_embedding":
                return _rotary_embedding
            if name == "silu_and_mul":
                return _silu_and_mul

        def _unused(*_args, **_kwargs):
            raise RuntimeError(f"stub called: {self.__name__}.{name}")

        return _unused


class _StubFinder(importlib.abc.MetaPathFinder, importlib.abc.Loader):
    def find_spec(self, fullname, path, target=None):
        if (
            fullname == "aiter"
            or fullname.startswith("aiter.")
            or fullname in ("sgl_kernel", "sgl_kernel.kvcacheio")
        ):
            return importlib.machinery.ModuleSpec(
                fullname, self, is_package=True
            )
        return None

    def create_module(self, spec):
        mod = _LazyStub(spec.name)
        mod.__path__ = []
        return mod

    def exec_module(self, module):
        pass


def install_shim():
    """Append the fallback finder at the end of sys.meta_path."""
    if not any(isinstance(f, _StubFinder) for f in sys.meta_path):
        sys.meta_path.append(_StubFinder())


install_shim()
