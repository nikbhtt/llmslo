"""llmslo command line."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import report
from .analyze import analyse, load_slo
from .load import read_log


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="llmslo", description="Latency percentiles, SLO error budgets and slow prompt shapes from LLM gateway logs.")
    ap.add_argument("log", help="gateway log, .jsonl or .csv")
    ap.add_argument("--slo", help="JSON SLO file: {default: {...}, routes: {name: {...}}}")
    ap.add_argument("--min-requests", type=int, default=30, help="requests needed in a window before it can alert")
    ap.add_argument("--md"); ap.add_argument("--json")
    ap.add_argument("--fail-on-alert", action="store_true", help="exit 1 when any burn-rate alert fires")
    ap.add_argument("--fail-on-breach", action="store_true", help="exit 1 when any route is below its SLO")
    a = ap.parse_args(argv)
    try:
        reqs, bad = read_log(a.log)
        res = analyse(reqs, load_slo(a.slo), a.min_requests)
    except (OSError, ValueError) as e:
        print(f"llmslo: {e}", file=sys.stderr)
        return 2
    if bad:
        print(f"llmslo: skipped {bad} unreadable rows", file=sys.stderr)
    print(report.text(res))
    for path, fn in ((a.md, report.markdown), (a.json, report.to_json)):
        if path:
            Path(path).write_text(fn(res), encoding="utf-8")
    if a.fail_on_alert and any(r.alerts for r in res.routes):
        return 1
    if a.fail_on_breach and any(f["code"] == "LS01" for f in res.findings):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
