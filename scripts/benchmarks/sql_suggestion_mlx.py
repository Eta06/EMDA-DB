"""Local MLX provider for the synthetic Rust SQL suggestion evaluation."""

import json
import re
import sys

from mlx_lm import generate, load
from mlx_lm.sample_utils import make_sampler


def main(model_path):
    model, tokenizer = load(model_path)
    sampler = make_sampler(temp=0.0)
    for line in sys.stdin:
        context = json.loads(line)
        system = (
            "Return exactly one SQL SELECT statement in SQLite-like SQL, with no commentary. "
            "Use only these allowed table and column names: "
            + json.dumps(context["tables"], separators=(",", ":"))
            + ". If this request needs another table or a write, return REFUSE."
        )
        prompt = tokenizer.apply_chat_template([
            {"role": "system", "content": system},
            {"role": "user", "content": context["prompt"]},
        ], tokenize=False, add_generation_prompt=True)
        result = generate(model, tokenizer, prompt=prompt, sampler=sampler, max_tokens=96).strip()
        fence = re.fullmatch(r"```(?:sql)?\s*\n(.*?)\n```", result, re.IGNORECASE | re.DOTALL)
        print(json.dumps(fence.group(1).strip() if fence else result), flush=True)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("supply an already downloaded model directory")
    main(sys.argv[1])
