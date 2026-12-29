# llmslo

[![CI](https://github.com/nikbhtt/llmslo/actions/workflows/ci.yml/badge.svg)](https://github.com/nikbhtt/llmslo/actions/workflows/ci.yml)

Turn LLM gateway logs into an SLO report: time-to-first-token and total latency percentiles per model and route, error-budget spend, burn-rate alerts, and the prompt shapes that cause the slow requests.

Teams putting an LLM feature into production get asked "is it fast enough, and how often does it fail?", and the provider dashboard averages everything together. Averages hide the facts that matter: the report endpoint that blows its latency target on long answers, the summariser whose TTFT climbs with document size, the rate-limit storm in the last hour. llmslo reads the request log your gateway or proxy already writes (LiteLLM, Portkey, Helicone, an API gateway, or your own middleware) and answers those questions route by route.

## What it reports

- **Per model and route**: request count, error rate, TTFT p50/p95/p99, total latency p50/p95/p99, and median decode speed in output tokens per second (for successful requests with at least 16 output tokens).
- **Per-route SLOs** for availability, plus a latency SLI. A request is "good" when it succeeds, finishes within `latency_ms` and, if streamed, its first token arrives within `ttft_ms`. It also shows how much of the error budget is already spent.
- **Burn-rate alerts** following the multi-window approach in the Google SRE workbook: 14.4x over the last hour pages, 6x over six hours opens a ticket. A window needs at least `--min-requests` requests before it can alert.
- **Prompt shapes**: input-token bucket × output-token bucket with p95 latency and how many requests broke the SLO, so you can see whether long prompts or long answers are the problem.

| Code | Finding |
|---|---|
| LS01 | a route is below its availability or latency SLO |
| LS02 | fast burn (page) |
| LS03 | slow burn (ticket) |
| LS04 | most over-SLO requests are long outputs: cap `max_tokens`, ask for shorter answers, or stream |
| LS05 | TTFT grows with prompt size (largest-quartile prompts at least 2x slower to first token): trim context or use prompt caching |
| LS06 | 1% or more of requests hit rate limits, over the whole log or the last 6h |
| LS07 | p95 latency up 25% or more in the second half of the log |

## Usage

```bash
pip install "git+https://github.com/nikbhtt/llmslo"
llmslo gateway.jsonl --slo slo.json --md slo.md --json slo.json.out --fail-on-alert
```

Input is JSONL or CSV, one request per row. Common column names are recognised: `timestamp`/`ts`, `model`/`deployment`, `route`/`endpoint`/`feature`, `ttft_ms`, `latency_ms`/`duration_ms`, `status`/`status_code`, `error`, `prompt_tokens`/`input_tokens` and `completion_tokens`/`output_tokens`. A request counts as failed if it has an `error` value, a status outside 2xx/3xx, or a status of `error`, `failed` or `timeout`.

`slo.json` sets targets, with per-route overrides:

```json
{"default": {"availability": 0.995, "latency_ms": 10000, "ttft_ms": 2000, "latency_target": 0.95},
 "routes": {"chat": {"availability": 0.999, "latency_ms": 5000, "ttft_ms": 1000}}}
```

`--fail-on-alert` exits 1 when a burn-rate alert fires and `--fail-on-breach` exits 1 when any route is below its SLO, so the report can run on a schedule and notify someone.

## Sample run

`examples/make_log.py` writes 7 days of synthetic traffic (about 15,000 requests) across three routes:
- `chat` on a fast model is healthy until the provider starts returning 429s and 503s in the last 90 minutes.
- `summarize` sends documents up to 50k tokens.
- `report` writes answers of up to 2,500 tokens on a 55 tokens/s model.

```text
$ python examples/make_log.py requests.jsonl
$ llmslo requests.jsonl --slo examples/slo.json
llmslo: 15,186 requests, 2026-12-21 00:00 to 2026-12-28 00:00 UTC

SLOs by route:
  chat           n=9,126   availability  99.68% (target 99.90%, budget spent  318%)   latency good  99.7% (target 95%, budget spent    6%)
                 burn last 1h: availability 187.5x, latency 3.7x   ALERT
  report         n=2,238   availability 100.00% (target 99.50%, budget spent    0%)   latency good  62.6% (target 90%, budget spent  374%)
                 burn last 1h: availability 0.0x, latency 3.2x
  summarize      n=3,822   availability 100.00% (target 99.50%, budget spent    0%)   latency good  99.6% (target 95%, budget spent    7%)
                 burn last 1h: availability 0.0x, latency 0.0x

Latency by model and route (successful requests, ms):
  model                  route             n   err%  ttft p50     p95     p99  total p50     p95     p99  tok/s
  fast-model-mini        chat          9,126   0.3%       450     582     617      2,014   3,282   3,549    140
  large-model            report        2,238   0.0%       883   1,141   1,215     22,378  52,584  60,012     55
  large-model            summarize     3,822   0.0%     1,332   5,049   5,737      7,877  12,215  14,169     55

Slowest prompt shapes (input x output tokens):
  in 4k-16k  out 1k+     n=609    p95  56,941 ms   over SLO 432
  in 1k-4k   out 1k+     n=583    p95  55,735 ms   over SLO 405
  in 4k-16k  out 256-1k  n=1,328  p95  18,585 ms   over SLO 0
  in 1k-4k   out 256-1k  n=3,855  p95  14,877 ms   over SLO 0
  in 16k+    out 256-1k  n=1,045  p95  13,791 ms   over SLO 0

Findings:
  [high  ] LS01 route chat: availability 99.68% is below the 99.90% SLO (318% of the error budget spent, over budget)
  [high  ] LS02 route chat: availability budget burning 187.5x over the last 1h (page)
  [high  ] LS01 route report: 62.6% of requests met latency <= 30,000 ms / TTFT <= 3,000 ms, target 90% (374% of the error budget spent, over budget)
  [medium] LS03 route chat: availability budget burning 50.5x over the last 6h (ticket)
  [medium] LS04 100% of over-SLO requests produce 1k+ output tokens; cap max_tokens, ask for shorter answers, or stream so users see progress
  [medium] LS05 large-model on summarize: median TTFT is 6.4x higher for the largest prompts (21,877+ tokens) than the smallest; trim context or use prompt caching
  [medium] LS06 fast-model-mini on chat: 2.8% of requests hit rate limits in the last 6h; add backoff with jitter, a token bucket in front, or more quota
```

What it tells you:
- Page someone for `chat`, where the last hour's errors have used up the month's budget, and add backoff for the 429s.
- Fix `report` by limiting or streaming its long answers, since every over-SLO request in the log has a 1k+ token output.
- Watch `summarize`, whose time to first token is driven by document size.

## Notes and limits

- Budget spent is measured over the period the log covers, so a 7-day log gives a 7-day budget. Burn rates don't depend on the log length.
- Percentiles use the nearest-rank method on successful requests only. Failed requests count against availability and the latency SLI, not against the percentiles.
- Decode speed is estimated as output tokens / (total - TTFT). Without streaming (no TTFT), it includes prompt processing.
- Everything runs locally on the log file. No prompt or response text is needed or read.

## Development

```bash
pip install -e ".[dev]"
pytest -q   # 11 tests
```

MIT licence.
