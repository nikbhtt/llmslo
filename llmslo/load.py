"""Read LLM gateway request logs (JSONL or CSV)."""
from __future__ import annotations

import csv
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

ALIASES = {
    "ts": ("ts", "timestamp", "time", "start_time", "created_at"),
    "model": ("model", "model_name", "deployment"),
    "route": ("route", "endpoint", "feature", "app", "path"),
    "ttft": ("ttft_ms", "time_to_first_token_ms", "first_token_ms", "ttft"),
    "latency": ("latency_ms", "total_ms", "duration_ms", "elapsed_ms", "latency"),
    "status": ("status", "status_code", "http_status"),
    "error": ("error", "error_type", "error_code"),
    "input_tokens": ("input_tokens", "prompt_tokens", "tokens_in"),
    "output_tokens": ("output_tokens", "completion_tokens", "tokens_out"),
}


@dataclass
class Req:
    ts: datetime
    model: str
    route: str
    ttft: float | None
    latency: float | None
    ok: bool
    error: str
    input_tokens: int | None
    output_tokens: int | None


def _get(r, key):
    for k in ALIASES[key]:
        if k in r and r[k] not in (None, ""):
            return r[k]
    return None


def _num(v):
    try:
        return float(v) if v is not None else None
    except (TypeError, ValueError):
        return None


def _ts(v):
    if v is None:
        return None
    x = _num(v)
    if x is not None:
        return datetime.fromtimestamp(x / 1000 if x > 1e11 else x, tz=timezone.utc)
    try:
        d = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def to_req(r: dict) -> Req | None:
    ts = _ts(_get(r, "ts"))
    if ts is None:
        return None
    status = _get(r, "status")
    err = str(_get(r, "error") or "")
    code = int(_num(status)) if _num(status) is not None else None
    ok = not err and (code is None or 200 <= code < 400) and str(status or "ok").lower() not in ("error", "failed", "timeout")
    if not ok and not err:
        err = str(status)
    it, ot = _num(_get(r, "input_tokens")), _num(_get(r, "output_tokens"))
    return Req(ts, str(_get(r, "model") or "unknown"), str(_get(r, "route") or "default"),
               _num(_get(r, "ttft")), _num(_get(r, "latency")), ok, err,
               int(it) if it is not None else None, int(ot) if ot is not None else None)


def read_log(path) -> tuple[list[Req], int]:
    p = Path(path)
    text = p.read_text(encoding="utf-8-sig")
    rows, bad = [], 0
    if p.suffix.lower() == ".csv":
        rows = list(csv.DictReader(text.splitlines()))
    else:
        for line in text.splitlines():
            if line.strip():
                try:
                    rows.append(json.loads(line))
                except ValueError:
                    bad += 1
    out = []
    for r in rows:
        q = to_req({str(k).strip().lower(): v for k, v in r.items()}) if isinstance(r, dict) else None
        if q is None:
            bad += 1
        else:
            out.append(q)
    out.sort(key=lambda q: q.ts)
    return out, bad
