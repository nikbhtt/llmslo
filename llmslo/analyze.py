"""Percentiles, SLO compliance, error-budget burn and slow prompt shapes."""
from __future__ import annotations

import json
import math
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path

from .load import Req

DEFAULT_SLO = {"availability": 0.995, "latency_ms": 10000, "ttft_ms": 2000, "latency_target": 0.95}
# Multi-window burn-rate alerting as described in the Google SRE workbook (30-day budget):
# 14.4x over 1h spends 2% of the budget; 6x over 6h spends 5%.
BURN_WINDOWS = [("1h", timedelta(hours=1), 14.4, "page"), ("6h", timedelta(hours=6), 6.0, "ticket")]
IN_BUCKETS = [(0, 1000, "<1k"), (1000, 4000, "1k-4k"), (4000, 16000, "4k-16k"), (16000, math.inf, "16k+")]
OUT_BUCKETS = [(0, 256, "<256"), (256, 1024, "256-1k"), (1024, math.inf, "1k+")]


def spent(left: float) -> str:
    return f"{1 - left:.0%} of the error budget spent" + (", over budget" if left < 0 else "")


def pct(values, p):
    """Nearest-rank percentile; p in 0..100."""
    v = sorted(x for x in values if x is not None)
    if not v:
        return None
    k = max(1, math.ceil(p / 100 * len(v)))
    return v[k - 1]


def load_slo(path) -> dict:
    cfg = {"default": dict(DEFAULT_SLO), "routes": {}}
    if path:
        d = json.loads(Path(path).read_text(encoding="utf-8"))
        cfg["default"].update(d.get("default", {}))
        for r, v in d.get("routes", {}).items():
            cfg["routes"][r] = {**cfg["default"], **v}
    return cfg


def slo_for(cfg, route):
    return cfg["routes"].get(route, cfg["default"])


def good_latency(q: Req, s: dict) -> bool:
    if not q.ok:
        return False
    if q.latency is not None and q.latency > s["latency_ms"]:
        return False
    if q.ttft is not None and s.get("ttft_ms") and q.ttft > s["ttft_ms"]:
        return False
    return True


@dataclass
class Group:
    model: str
    route: str
    n: int
    errors: int
    ttft: dict
    latency: dict
    decode_tps: float | None
    error_types: Counter


@dataclass
class RouteSLO:
    route: str
    slo: dict
    n: int
    availability: float
    latency_good: float
    avail_budget_left: float
    latency_budget_left: float
    burn: dict  # window -> {"availability": x, "latency": y}
    alerts: list


@dataclass
class Result:
    n: int
    start: object
    end: object
    groups: list
    routes: list
    shapes: list
    findings: list = field(default_factory=list)


def _stats(vals):
    return {"p50": pct(vals, 50), "p95": pct(vals, 95), "p99": pct(vals, 99)}


def _budget_left(good_ratio, target):
    allowed = 1 - target
    return 1.0 if allowed <= 0 else 1 - (1 - good_ratio) / allowed


def _burn(reqs, target, fn):
    if not reqs:
        return None
    bad = sum(1 for q in reqs if not fn(q)) / len(reqs)
    return bad / (1 - target) if target < 1 else None


def bucket(v, buckets):
    if v is None:
        return "?"
    for lo, hi, name in buckets:
        if lo <= v < hi:
            return name
    return "?"


def analyse(reqs: list[Req], cfg: dict | None = None, min_requests: int = 30) -> Result:
    if not reqs:
        raise ValueError("no requests in the log")
    cfg = cfg or load_slo(None)
    end = reqs[-1].ts
    res = Result(len(reqs), reqs[0].ts, end, [], [], [])

    by = defaultdict(list)
    for q in reqs:
        by[(q.model, q.route)].append(q)
    for (m, r), qs in sorted(by.items()):
        ok = [q for q in qs if q.ok]
        tps = [q.output_tokens / ((q.latency - (q.ttft or 0)) / 1000) for q in ok
               if q.output_tokens and q.latency and q.latency > (q.ttft or 0) and q.output_tokens >= 16]
        res.groups.append(Group(m, r, len(qs), len(qs) - len(ok), _stats([q.ttft for q in ok]),
                                _stats([q.latency for q in ok]), pct(tps, 50),
                                Counter(q.error for q in qs if not q.ok)))

    by_route = defaultdict(list)
    for q in reqs:
        by_route[q.route].append(q)
    for r, qs in sorted(by_route.items()):
        s = slo_for(cfg, r)
        avail = sum(q.ok for q in qs) / len(qs)
        lat = sum(good_latency(q, s) for q in qs) / len(qs)
        burn, alerts = {}, []
        for name, win, limit, kind in BURN_WINDOWS:
            w = [q for q in qs if q.ts > end - win]
            b = {"availability": _burn(w, s["availability"], lambda q: q.ok),
                 "latency": _burn(w, s["latency_target"], lambda q: good_latency(q, s)), "requests": len(w)}
            burn[name] = b
            for sli in ("availability", "latency"):
                if b[sli] is not None and len(w) >= min_requests and b[sli] >= limit:
                    alerts.append({"window": name, "sli": sli, "burn": round(b[sli], 1), "action": kind})
        res.routes.append(RouteSLO(r, s, len(qs), avail, lat, _budget_left(avail, s["availability"]),
                                   _budget_left(lat, s["latency_target"]), burn, alerts))

    shapes = defaultdict(list)
    for q in reqs:
        if q.ok and q.latency is not None:
            shapes[(bucket(q.input_tokens, IN_BUCKETS), bucket(q.output_tokens, OUT_BUCKETS))].append(q)
    for (ib, ob), qs in shapes.items():
        slow = sum(1 for q in qs if q.latency > slo_for(cfg, q.route)["latency_ms"])
        res.shapes.append({"input": ib, "output": ob, "n": len(qs), "p95_ms": pct([q.latency for q in qs], 95),
                           "p95_ttft_ms": pct([q.ttft for q in qs], 95), "slow": slow})
    res.shapes.sort(key=lambda s: -(s["p95_ms"] or 0))
    res.findings = findings(res, reqs, cfg, min_requests)
    return res


def findings(res: Result, reqs, cfg, min_requests) -> list[dict]:
    f = []
    add = lambda c, s, m: f.append({"code": c, "severity": s, "message": m})
    for r in res.routes:
        s = r.slo
        if r.availability < s["availability"]:
            add("LS01", "high", f"route {r.route}: availability {r.availability:.2%} is below the {s['availability']:.2%} SLO "
                f"({spent(r.avail_budget_left)})")
        if r.latency_good < s["latency_target"]:
            add("LS01", "high", f"route {r.route}: {r.latency_good:.1%} of requests met latency <= {s['latency_ms']:,} ms"
                + (f" / TTFT <= {s['ttft_ms']:,} ms" if s.get("ttft_ms") else "")
                + f", target {s['latency_target']:.0%} ({spent(r.latency_budget_left)})")
        for a in r.alerts:
            add("LS02" if a["action"] == "page" else "LS03", "high" if a["action"] == "page" else "medium",
                f"route {r.route}: {a['sli']} budget burning {a['burn']}x over the last {a['window']} ({a['action']})")
    # slow requests concentrated in long-output shapes
    total_slow = sum(s["slow"] for s in res.shapes)
    long_out = sum(s["slow"] for s in res.shapes if s["output"] == "1k+")
    if total_slow >= 10 and long_out / total_slow >= 0.6:
        add("LS04", "medium", f"{long_out / total_slow:.0%} of over-SLO requests produce 1k+ output tokens; cap max_tokens, "
            "ask for shorter answers, or stream so users see progress")
    # TTFT grows with prompt size
    for g in res.groups:
        qs = [q for q in reqs if q.model == g.model and q.route == g.route and q.ok and q.ttft is not None and q.input_tokens]
        if len(qs) < 40:
            continue
        qs.sort(key=lambda q: q.input_tokens)
        k = len(qs) // 4
        lo, hi = pct([q.ttft for q in qs[:k]], 50), pct([q.ttft for q in qs[-k:]], 50)
        if lo and hi and hi / lo >= 2:
            add("LS05", "medium", f"{g.model} on {g.route}: median TTFT is {hi / lo:.1f}x higher for the largest prompts "
                f"({qs[-k].input_tokens:,}+ tokens) than the smallest; trim context or use prompt caching")
    is_rl = lambda q: not q.ok and ("429" in q.error or "rate" in q.error.lower())
    for g in res.groups:
        qs = [q for q in reqs if q.model == g.model and q.route == g.route]
        for label, w in (("over the whole log", qs), ("in the last 6h", [q for q in qs if q.ts > res.end - timedelta(hours=6)])):
            rl = sum(map(is_rl, w))
            if len(w) >= min_requests and rl / len(w) >= 0.01:
                add("LS06", "medium", f"{g.model} on {g.route}: {rl / len(w):.1%} of requests hit rate limits {label}; "
                    "add backoff with jitter, a token bucket in front, or more quota")
                break
    # regression: second half vs first half
    mid = res.start + (res.end - res.start) / 2
    for g in res.groups:
        qs = [q for q in reqs if q.model == g.model and q.route == g.route and q.ok and q.latency is not None]
        a = [q.latency for q in qs if q.ts < mid]
        b = [q.latency for q in qs if q.ts >= mid]
        if len(a) >= 50 and len(b) >= 50:
            pa, pb = pct(a, 95), pct(b, 95)
            if pa and pb / pa >= 1.25:
                add("LS07", "medium", f"{g.model} on {g.route}: p95 latency rose {pb / pa - 1:.0%} in the second half of the log "
                    f"({pa:,.0f} -> {pb:,.0f} ms)")
    return f
