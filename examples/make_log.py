"""Write 7 days of synthetic LLM gateway logs for three routes and two models.

Story: 'chat' (fast model) is healthy; 'summarize' sends very long documents, so TTFT grows with
prompt size; 'report' produces long outputs that blow the latency SLO; and in the final 90 minutes
the provider starts returning 429s and 5xx on 'chat'.

Usage: python examples/make_log.py OUT.jsonl
"""
import json
import random
import sys
from datetime import datetime, timedelta, timezone

START = datetime(2026, 12, 21, tzinfo=timezone.utc)
DAYS = 7


def req(rnd, ts, model, route, tin, tout, prefill_per_k, tps, base_ttft):
    ttft = base_ttft * rnd.uniform(0.7, 1.4) + prefill_per_k * tin / 1000 * rnd.uniform(0.8, 1.2)
    total = ttft + tout / (tps * rnd.uniform(0.85, 1.15)) * 1000
    return {"timestamp": ts.isoformat(), "model": model, "route": route, "status": 200, "input_tokens": tin,
            "output_tokens": tout, "ttft_ms": round(ttft), "latency_ms": round(total)}


def main(out):
    rnd = random.Random(5)
    rows = []
    end = START + timedelta(days=DAYS)
    t = START
    while t < end:
        t += timedelta(seconds=rnd.expovariate(1 / 40))
        incident = t > end - timedelta(minutes=90)
        r = rnd.random()
        if r < 0.6:
            row = req(rnd, t, "fast-model-mini", "chat", rnd.randint(300, 2500), rnd.randint(40, 400), 60, 140, 350)
            if incident and rnd.random() < 0.12:
                row.update(status=429 if rnd.random() < 0.7 else 503, error="429 rate_limited" if rnd.random() < 0.7 else "503 overloaded",
                           output_tokens=0, ttft_ms=None)
            elif rnd.random() < 0.001:
                row.update(status=500, error="500 server_error", output_tokens=0, ttft_ms=None)
        elif r < 0.85:
            tin = int(rnd.choice([1500, 4000, 9000, 20000, 45000]) * rnd.uniform(0.8, 1.2))
            row = req(rnd, t, "large-model", "summarize", tin, rnd.randint(150, 500), 90, 55, 500)
        else:
            row = req(rnd, t, "large-model", "report", rnd.randint(2000, 6000), int(rnd.choice([400, 900, 1600, 2500]) * rnd.uniform(0.8, 1.2)),
                      90, 55, 500)
        rows.append(row)
    with open(out, "w", encoding="utf-8") as f:
        for x in rows:
            f.write(json.dumps(x) + "\n")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "examples/requests.jsonl")
