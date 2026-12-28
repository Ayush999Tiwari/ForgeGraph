# Cartograph context token benchmark

Run this from `apps/api` against a project whose repositories have completed
Cartograph indexing:

```bash
uv run python scripts/benchmark_cartograph_tokens.py \
  --repository Ayush999Tiwari/ForgeGraph \
  --query "Trace execution creation, dispatch, retries, and verification"
```

The command retrieves one repository context for the supplied task, then
measures that same payload before and after the planner-context compaction
using LiteLLM's tokenizer for the selected model. By default it uses
`settings.llm_model`; pass `--model` to compare another tokenizer.

The JSON report includes baseline and optimized character/token counts,
absolute tokens saved, and percentage reduction.

## Measurement boundary

This benchmark measures the **initial planner repository-context payload**.
It does not include system instructions, later step-specific Cartograph
evidence, model output tokens, tool calls, provider-side caching, or total
execution cost. It is therefore a reproducible context-compaction measurement,
not a claim about total end-to-end token savings.

For a defensible before/after comparison, keep the project index, task query,
and model tokenizer unchanged. Run the command before and after a context
retrieval change against the same indexed snapshot. Record both JSON reports.
Do not generalize a single query into a repository-wide percentage.

## Compare actual executions

For the end-to-end result, run the same task once on the baseline revision and
once on the optimized revision, using the same provider/model and exact repository snapshot manifest. Then compare the stored provider-reported usage:

```bash
uv run python scripts/compare_execution_token_usage.py \
  --baseline-execution-id <baseline-execution-uuid> \
  --optimized-execution-id <optimized-execution-uuid>
```

This reads every persisted LLM round for both executions and reports prompt
and total tokens, cached tokens, and cost. It withholds reduction percentages
unless both executions completed, their input is identical, provider/model
sets match, and every LLM round has complete provider-reported token usage.
