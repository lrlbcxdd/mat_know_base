# Model usage and CNY estimates

The Model Costs page and `/api/costs` cover shared Agent LiteLLM requests, direct
vision calls and Bench Judge calls. Retries are separate requests; streaming
usage updates replace counters within a request. Provider response IDs deduplicate
historical archives. Reusing a Bench Judge response makes no new model request.

Current DeepSeek-V4.1-Flash-1017 pricing, supplied by the project owner:

- Non-cached input, text or image: CNY 2.00 per million tokens.
- Cached input: CNY 0.04 per million tokens; a subset of input, not extra input.
- Output, including reasoning already included by the provider: CNY 8.00 per million tokens.
- Cache output and image output have the same CNY 8.00 rate, not an additional fee.

`cost = ((input - cached_input) * 2 + cached_input * 0.04 + output * 8) / 1e6`.
The price version is frozen with each recorded request. Other models have no
price until explicitly configured; their usage is retained without a fake fee.
Historical imports are estimates at these current rates, not historical invoices.

Missing usage remains unknown. If cache counts are unavailable, only the known
usage's cost range is shown. Unknown requests are excluded from that range;
therefore the range is not an upper bound on all spending. ADK LiteLLM maps absent
cache details to zero, so an ADK zero is conservatively treated as unreported.
LiteLLM completion tokens already include thinking; thoughts are not added twice.

The private local SQLite ledger defaults to `llm_usage.sqlite3` next to the trace
directory. Override with `MKB_COST_LEDGER_PATH`. It contains IDs, counters, price
snapshots and request status, not prompts, images, answers or credentials. Accounting
errors do not interrupt scientific execution and are reported by the query API.
Request completion is distinct from scientific/Judge validation success: an invalid
Judge answer can still consume billable tokens.

Read-only filters: `project_id`, `bench_run_id`, `eval_run_id`, `scope=bench|ordinary`,
`limit`, `offset`. The Bench page includes cost panels for inference and evaluation.

`scripts/backfill_llm_costs.py` imports existing current-root traces idempotently;
historical cached Judge responses are skipped. Optional `--judge-audit PATH` imports
native raw Judge receipts from an explicitly selected private audit folder. Token
data absent from old traces, including old vision tool usage, cannot be recovered.
Coverage is bounded by available trace files, not all historical provider billing.
