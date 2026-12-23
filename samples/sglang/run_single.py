#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Run single-node SGLang inference on simulated MI455X (gfx1250-strict)."""

import argparse
import json
import time


DEFAULT_INPUT_IDS = [1, 320, 275, 201, 5134, 2, 201, 1, 1078, 538, 501, 201]


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--model-path",
        default="/mnt/cosim-ci/model",
        help="Local path to HuggingFace model directory inside the guest",
    )
    parser.add_argument(
        "--max-new-tokens",
        type=int,
        default=24,
        help="Maximum tokens to generate",
    )
    parser.add_argument(
        "--mem-fraction-static",
        type=float,
        default=0.35,
        help="Fraction of GPU VRAM reserved for KV cache",
    )
    parser.add_argument(
        "--max-total-tokens",
        type=int,
        default=1024,
        help="KV cache token capacity",
    )
    parser.add_argument(
        "--context-length",
        type=int,
        default=512,
        help="Maximum context length",
    )
    parser.add_argument(
        "--verify-cpu-first-token",
        action="store_true",
        help="Compare first-token logprob against a CPU FP16 reference",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    import sglang as sgl
    import torch

    print(
        f"torch={torch.__version__} hip={torch.version.hip} "
        f"sglang={sgl.__version__}",
        flush=True,
    )

    t0 = time.monotonic()
    engine = sgl.Engine(
        model_path=args.model_path,
        attention_backend="triton",
        sampling_backend="pytorch",
        disable_cuda_graph=True,
        disable_overlap_schedule=True,
        triton_attention_num_kv_splits=1,
        mem_fraction_static=args.mem_fraction_static,
        max_total_tokens=args.max_total_tokens,
        context_length=args.context_length,
        dtype="float16",
        watchdog_timeout=3600,
        log_level="info",
    )
    init_s = time.monotonic() - t0
    print(f"Engine ready in {init_s:.1f}s", flush=True)

    try:
        t1 = time.monotonic()
        out = engine.generate(
            input_ids=[DEFAULT_INPUT_IDS],
            sampling_params={
                "temperature": 0.0,
                "max_new_tokens": args.max_new_tokens,
            },
            return_logprob=True,
        )
        gen_s = time.monotonic() - t1
    finally:
        engine.shutdown()

    first = out[0]
    print(f"Generation done in {gen_s:.2f}s", flush=True)
    print(f"SGLANG_TEXT: {first['text']!r}", flush=True)
    print(f"SGLANG_OUTPUT: {json.dumps(first, ensure_ascii=False)}", flush=True)

    if args.verify_cpu_first_token:
        from transformers import AutoModelForCausalLM

        ref = AutoModelForCausalLM.from_pretrained(
            args.model_path, dtype=torch.float16
        )
        inp = torch.tensor([DEFAULT_INPUT_IDS], dtype=torch.long)
        with torch.no_grad():
            logits = ref(inp).logits[0, -1].float()
            cpu_lps = torch.log_softmax(logits, dim=-1)
        gpu_lp, gpu_id, _ = first["meta_info"]["output_token_logprobs"][0]
        cpu_lp = cpu_lps[gpu_id].item()
        diff = abs(gpu_lp - cpu_lp)
        print(
            f"FIRST_TOKEN_CHECK: token_id={gpu_id} gpu_lp={gpu_lp:.5f} "
            f"cpu_lp={cpu_lp:.5f} diff={diff:.5f}",
            flush=True,
        )
        if diff > 0.05:
            raise AssertionError(
                f"Logprob diff {diff:.5f} exceeds 0.05 tolerance"
            )


if __name__ == "__main__":
    main()
