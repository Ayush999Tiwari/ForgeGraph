from decimal import Decimal

from scripts.compare_execution_token_usage import compare_usage


def usage_summary(
    *,
    execution_id: str,
    prompt_tokens: int,
    completion_tokens: int,
    total_tokens: int,
    model: str = "gemini/gemini-2.5-flash",
) -> dict:
    return {
        "execution_id": execution_id,
        "input": "Create and verify the same module.",
        "status": "completed",
        "repository_snapshot_manifest": [
            {
                "repository": "Ayush999Tiwari/ForgeGraph",
                "commit_sha": "abc123",
            }
        ],
        "round_count": 2,
        "usage_round_count": 2,
        "missing_usage_round_count": 0,
        "providers": ["gemini"],
        "models": [model],
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "total_tokens": total_tokens,
        "cached_tokens": 0,
        "cost": Decimal("0.001"),
    }


def test_execution_usage_comparison_reports_provider_token_reduction() -> None:
    baseline = usage_summary(
        execution_id="baseline",
        prompt_tokens=1000,
        completion_tokens=200,
        total_tokens=1200,
    )
    optimized = usage_summary(
        execution_id="optimized",
        prompt_tokens=700,
        completion_tokens=180,
        total_tokens=880,
    )

    result = compare_usage(baseline, optimized)

    assert result["comparison_valid"] is True
    assert result["prompt_tokens_saved"] == 300
    assert result["prompt_token_reduction_percent"] == 30.0
    assert result["total_tokens_saved"] == 320
    assert result["total_token_reduction_percent"] == 26.67


def test_execution_usage_comparison_withholds_invalid_model_comparison() -> None:
    baseline = usage_summary(
        execution_id="baseline",
        prompt_tokens=1000,
        completion_tokens=200,
        total_tokens=1200,
    )
    optimized = usage_summary(
        execution_id="optimized",
        prompt_tokens=700,
        completion_tokens=180,
        total_tokens=880,
        model="openai/gpt-4o",
    )

    result = compare_usage(baseline, optimized)

    assert result["comparison_valid"] is False
    assert "prompt_token_reduction_percent" not in result
