from forgegraph_api.cartograph import token_benchmark


def test_context_benchmark_uses_same_model_for_both_payloads(monkeypatch) -> None:
    calls = []

    def fake_token_counter(*, model, text):
        calls.append((model, text))
        return len(text)

    monkeypatch.setattr(token_benchmark, "token_counter", fake_token_counter)

    result = token_benchmark.compare_context_tokens(
        baseline={"source": "x" * 100},
        optimized={"source": "x" * 40},
        model="gemini/gemini-2.5-flash",
    )

    assert len(calls) == 2
    assert all(model == "gemini/gemini-2.5-flash" for model, _ in calls)
    assert result["tokens_saved"] > 0
    assert result["reduction_percent"] > 0
    assert result["baseline"]["characters"] > result["optimized"]["characters"]
