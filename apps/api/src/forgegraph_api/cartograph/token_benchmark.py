import json
from typing import Any

from litellm import token_counter


def serialize_context(value: Any) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        default=str,
        separators=(",", ":"),
    )


def measure_context_tokens(value: Any, model: str) -> dict[str, int]:
    """Measure serialized context with the tokenizer for the selected model."""
    serialized = serialize_context(value)
    return {
        "characters": len(serialized),
        "tokens": token_counter(model=model, text=serialized),
    }


def compare_context_tokens(
    baseline: Any,
    optimized: Any,
    model: str,
) -> dict[str, Any]:
    """Compare two context payloads using one model tokenizer."""
    before = measure_context_tokens(baseline, model)
    after = measure_context_tokens(optimized, model)
    token_delta = before["tokens"] - after["tokens"]
    reduction_percent = (
        round(token_delta / before["tokens"] * 100, 2)
        if before["tokens"]
        else 0.0
    )

    return {
        "model": model,
        "baseline": before,
        "optimized": after,
        "tokens_saved": token_delta,
        "reduction_percent": reduction_percent,
    }
