"""Text, Markdown and JSON output."""
from __future__ import annotations

import json

from .analyze import Result

SEV = {"high": 3, "medium": 2, "low": 1, "info": 0}


def _ms(v):
    return f"{v:,.0f}" if v is not None else "-"


def text(r: Result) -> str:
    out = [f"llmslo: {r.n:,} requests, {r.start:%Y-%m-%d %H:%M} to {r.end:%Y-%m-%d %H:%M} UTC", "",
           "SLOs by route:"]
    for s in r.routes:
        b1 = s.burn["1h"]
        out.append(f"  {s.route:<14} n={s.n:<7,} availability {s.availability:7.2%} (target {s.slo['availability']:.2%}, "
                   f"budget spent {1 - s.avail_budget_left:5.0%})   latency good {s.latency_good:6.1%} "
                   f"(target {s.slo['latency_target']:.0%}, budget spent {1 - s.latency_budget_left:5.0%})")
        if b1["requests"]:
            out.append(f"  {'':<14} burn last 1h: availability {b1['availability']:.1f}x, latency {b1['latency']:.1f}x"
                       + ("   ALERT" if s.alerts else ""))
    out += ["", "Latency by model and route (successful requests, ms):",
            f"  {'model':<22} {'route':<12} {'n':>6} {'err%':>6} {'ttft p50':>9} {'p95':>7} {'p99':>7} "
            f"{'total p50':>10} {'p95':>7} {'p99':>7} {'tok/s':>6}"]
    for g in r.groups:
        out.append(f"  {g.model[:22]:<22} {g.route[:12]:<12} {g.n:>6,} {g.errors / g.n:>6.1%} {_ms(g.ttft['p50']):>9} "
                   f"{_ms(g.ttft['p95']):>7} {_ms(g.ttft['p99']):>7} {_ms(g.latency['p50']):>10} {_ms(g.latency['p95']):>7} "
                   f"{_ms(g.latency['p99']):>7} {g.decode_tps or 0:>6.0f}")
    out += ["", "Slowest prompt shapes (input x output tokens):"]
    for s in r.shapes[:5]:
        out.append(f"  in {s['input']:<7} out {s['output']:<7} n={s['n']:<6,} p95 {_ms(s['p95_ms']):>7} ms   "
                   f"over SLO {s['slow']:,}")
    if r.findings:
        out += ["", "Findings:"]
        for f in sorted(r.findings, key=lambda f: -SEV[f["severity"]]):
            out.append(f"  [{f['severity']:<6}] {f['code']} {f['message']}")
    return "\n".join(out) + "\n"


def as_dict(r: Result) -> dict:
    return {
        "requests": r.n, "start": r.start.isoformat(), "end": r.end.isoformat(),
        "routes": [{"route": s.route, "slo": s.slo, "requests": s.n, "availability": s.availability,
                    "latency_good": s.latency_good, "availability_budget_left": s.avail_budget_left,
                    "latency_budget_left": s.latency_budget_left, "burn": s.burn, "alerts": s.alerts} for s in r.routes],
        "groups": [{"model": g.model, "route": g.route, "requests": g.n, "errors": g.errors, "ttft_ms": g.ttft,
                    "latency_ms": g.latency, "decode_tokens_per_s": g.decode_tps, "error_types": dict(g.error_types)}
                   for g in r.groups],
        "shapes": r.shapes, "findings": r.findings,
    }


def to_json(r):
    return json.dumps(as_dict(r), indent=2, default=str)


def markdown(r: Result) -> str:
    out = ["# LLM latency and SLO report", "", f"{r.n:,} requests, {r.start:%Y-%m-%d %H:%M} to {r.end:%Y-%m-%d %H:%M} UTC.", "",
           "| Route | Requests | Availability | Avail. budget spent | Latency good | Latency budget spent | Alerts |",
           "|---|---:|---:|---:|---:|---:|---|"]
    for s in r.routes:
        al = ", ".join(f"{a['sli']} {a['burn']}x/{a['window']}" for a in s.alerts) or "-"
        out.append(f"| {s.route} | {s.n:,} | {s.availability:.2%} | {1 - s.avail_budget_left:.0%} | {s.latency_good:.1%} | "
                   f"{1 - s.latency_budget_left:.0%} | {al} |")
    out += ["", "| Model | Route | Requests | Errors | TTFT p95 | Total p50 | Total p95 | Total p99 | tok/s |",
            "|---|---|---:|---:|---:|---:|---:|---:|---:|"]
    for g in r.groups:
        out.append(f"| {g.model} | {g.route} | {g.n:,} | {g.errors / g.n:.1%} | {_ms(g.ttft['p95'])} | {_ms(g.latency['p50'])} | "
                   f"{_ms(g.latency['p95'])} | {_ms(g.latency['p99'])} | {g.decode_tps or 0:.0f} |")
    if r.findings:
        out += ["", "## Findings", ""] + [f"- **{f['code']}** ({f['severity']}): {f['message']}"
                                          for f in sorted(r.findings, key=lambda f: -SEV[f["severity"]])]
    return "\n".join(out) + "\n"
