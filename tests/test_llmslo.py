import json
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from llmslo.analyze import analyse, bucket, good_latency, load_slo, pct, IN_BUCKETS
from llmslo.cli import main
from llmslo.load import Req, read_log, to_req

T0 = datetime(2026, 12, 1, tzinfo=timezone.utc)


def R(i, latency=1000, ttft=200, ok=True, err="", route="chat", model="m", tin=500, tout=100, step=60):
    return Req(T0 + timedelta(seconds=i * step), model, route, ttft, latency, ok, err, tin, tout)


def codes(res):
    return [f["code"] for f in res.findings]


def test_percentiles_nearest_rank():
    v = list(range(1, 101))
    assert pct(v, 50) == 50 and pct(v, 95) == 95 and pct(v, 99) == 99 and pct([7], 99) == 7
    assert pct([None, None], 50) is None


def test_row_parsing_status_and_aliases(tmp_path):
    q = to_req({"time": "2026-12-01T00:00:00Z", "deployment": "gpt", "endpoint": "/chat", "http_status": "429",
                "time_to_first_token_ms": "120", "duration_ms": 900, "prompt_tokens": 10, "completion_tokens": 5})
    assert not q.ok and q.error == "429" and q.model == "gpt" and q.route == "/chat" and q.ttft == 120
    assert to_req({"model": "x"}) is None
    p = tmp_path / "l.csv"
    p.write_text("timestamp,model,route,latency_ms,status\n1764547200,m,chat,500,200\n,m,chat,1,200\n")
    reqs, bad = read_log(p)
    assert len(reqs) == 1 and bad == 1 and reqs[0].ok


def test_good_latency_uses_ttft_and_total():
    s = {"latency_ms": 1000, "ttft_ms": 300}
    assert good_latency(R(0, 900, 200), s)
    assert not good_latency(R(0, 1200, 200), s) and not good_latency(R(0, 900, 400), s)
    assert not good_latency(R(0, ok=False), s)


def test_slo_breach_and_budget():
    reqs = [R(i) for i in range(990)] + [R(990 + i, ok=False, err="500") for i in range(10)]
    cfg = load_slo(None)
    res = analyse(reqs, cfg)
    r = res.routes[0]
    assert r.availability == pytest.approx(0.99)
    assert r.avail_budget_left == pytest.approx(1 - 0.01 / 0.005)  # spent 2x
    assert "LS01" in codes(res)


def test_fast_burn_alert_only_in_recent_window():
    # 2 days of clean traffic, then 1h with 20% errors
    reqs = [R(i, step=60) for i in range(2880)]
    reqs += [R(2880 + i, ok=(i % 5 != 0), err="" if i % 5 else "503", step=60) for i in range(60)]
    res = analyse(reqs, load_slo(None))
    al = res.routes[0].alerts
    assert any(a["window"] == "1h" and a["action"] == "page" for a in al)
    assert "LS02" in codes(res)
    quiet = analyse(reqs[:2880], load_slo(None))
    assert not quiet.routes[0].alerts


def test_min_requests_suppresses_tiny_windows():
    reqs = [R(i, step=3600) for i in range(48)] + [R(48, ok=False, err="500", step=3600)]
    assert not analyse(reqs, load_slo(None), min_requests=30).routes[0].alerts


def test_route_specific_slo(tmp_path):
    p = tmp_path / "slo.json"
    p.write_text(json.dumps({"routes": {"report": {"latency_ms": 60000}}}))
    cfg = load_slo(p)
    assert cfg["routes"]["report"]["latency_ms"] == 60000 and cfg["routes"]["report"]["availability"] == 0.995
    reqs = [R(i, latency=30000, route="report") for i in range(100)]
    assert analyse(reqs, cfg).routes[0].latency_good == 1.0
    assert analyse(reqs, load_slo(None)).routes[0].latency_good == 0.0


def test_ttft_prompt_size_and_long_output_findings():
    reqs = []
    for i in range(200):
        tin = 1000 + i * 200
        reqs.append(R(i, latency=2000 + (25000 if i % 4 == 0 else 0), ttft=100 + tin * 0.05, tin=tin,
                      tout=2000 if i % 4 == 0 else 200))
    res = analyse(reqs, load_slo(None))
    assert "LS05" in codes(res) and "LS04" in codes(res)
    assert bucket(500, IN_BUCKETS) == "<1k" and bucket(None, IN_BUCKETS) == "?"


def test_regression_and_rate_limits():
    reqs = [R(i, latency=1000) for i in range(100)] + [R(100 + i, latency=1600) for i in range(100)]
    reqs += [R(200 + i, ok=False, err="429 rate_limited") for i in range(5)]
    res = analyse(reqs, load_slo(None))
    assert "LS07" in codes(res) and "LS06" in codes(res)


def test_empty_rejected():
    with pytest.raises(ValueError):
        analyse([])


def test_cli_end_to_end(tmp_path):
    root = Path(__file__).resolve().parents[1]
    log = tmp_path / "r.jsonl"
    subprocess.run([sys.executable, str(root / "examples" / "make_log.py"), str(log)], check=True)
    slo = str(root / "examples" / "slo.json")
    assert main([str(log), "--slo", slo, "--json", str(tmp_path / "r.json"), "--md", str(tmp_path / "r.md")]) == 0
    d = json.loads((tmp_path / "r.json").read_text())
    chat = next(r for r in d["routes"] if r["route"] == "chat")
    assert chat["alerts"] and chat["availability"] < 0.999
    found = {f["code"] for f in d["findings"]}
    assert {"LS01", "LS02", "LS04", "LS05", "LS06"} <= found
    assert main([str(log), "--slo", slo, "--fail-on-alert"]) == 1
    assert main([str(tmp_path / "none.jsonl")]) == 2
