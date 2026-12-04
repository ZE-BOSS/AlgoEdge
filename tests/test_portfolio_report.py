"""Portfolio Report: the report builder, the run orchestration (sources stubbed) and the API route."""
import asyncio
import random
import time
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.backtester import portfolio_report as PR
from backend.backtester import portfolio_report_run as PRR

UTC = timezone.utc
START = datetime(2026, 1, 1, tzinfo=UTC)
END = datetime(2026, 6, 30, tzinfo=UTC)


def _trades(src, kind, n, seed, edge=0.3):
    rnd = random.Random(seed)
    out, t = [], START.timestamp() + 3600
    for _ in range(n):
        t += rnd.uniform(0.5, 2.5) * 86400
        if t > END.timestamp():
            break
        r = 2.0 if rnd.random() < 0.5 + edge / 4 else -1.0
        out.append({"src": src, "kind": kind, "t_in": t, "t_out": t + rnd.uniform(600, 20000), "r": r,
                    "side": "BUY", "symbol": "XAUUSD", "exit": "TP" if r > 0 else "SL"})
    return out


def _all():
    return _trades("s1 | XAUUSD", "Strategy", 120, 1) + _trades("s2 | US30", "Strategy", 90, 2) + \
        _trades("COPY | Gold", "Copy channel", 80, 3, edge=-0.4)


def test_build_report_has_every_view():
    trades = _all()
    rep = PR.build_report(trades, {"s1 | XAUUSD": 1.0, "s2 | US30": 2.0, "COPY | Gold": 1.5}, 10000, START, END, 20)
    assert rep["all"]["trades"] == len(trades)
    assert set(rep["versions"]) >= {"N", "A", "B", "D"}
    n = rep["versions"]["N"]["series"]
    assert n["days"] and n["months_pct"] and n["weeks_pct"] and len(n["daily_pct"]) == len(n["days"])
    assert all(len(d) == 3 for d in n["days"])
    b = rep["versions"]["B"]["metrics"]
    assert b["max_dd_pct"] <= 20.5
    assert {s["source"] for s in rep["sources"]} == {"s1 | XAUUSD", "s2 | US30", "COPY | Gold"}
    assert all(s["month_r"] for s in rep["sources"])
    assert rep["daily"] and rep["trades"]
    # the PDF renders, with and without the trade list
    pdf = PR.render_pdf(rep, True)
    assert pdf[:4] == b"%PDF" and len(pdf) > len(PR.render_pdf(rep, False))


def test_run_combines_sources_and_saves(monkeypatch, tmp_path):
    monkeypatch.setattr(PRR, "REPORT_DIR", tmp_path)
    t = _all()

    async def fake_slots(user, start, end, balance, progress=None):
        return [x for x in t if x["kind"] == "Strategy"], {"s1 | XAUUSD": 1.0, "s2 | US30": 2.0}, {"slots": 2}

    async def fake_channels(uid, ids, start, progress=None):
        return [x for x in t if x["kind"] != "Strategy"], {"COPY | Gold": 1.5}, \
            [{"title": "Gold", "risk_pct": 1.5, "messages": 300, "signals": 90, "trades": 80, "status": {}, "first_message": "2026-01-02"}]

    monkeypatch.setattr(PRR, "strategies_from_settings", fake_slots)
    monkeypatch.setattr(PRR, "channels", fake_channels)
    stages = []
    user = type("U", (), {"id": "u1"})()
    rep = asyncio.run(PRR.run(user, START, END, 10000, 20, progress=lambda m, p: stages.append(m)))
    assert rep["all"]["trades"] == len(t) and rep["meta"]["slots"]["slots"] == 2 and rep["meta"]["channels"][0]["title"] == "Gold"
    assert stages and stages[-1] == "Building the report"
    rid = PRR.save("u1", rep)
    assert PRR.load("u1", rid)["id"] == rid
    assert PRR.load("u2", rid) is None and PRR.load("u1", "../x") is None
    row = PRR.listing("u1")[0]
    assert row["id"] == rid and row["trades"] == len(t)
    assert PRR.delete("u1", rid) and PRR.listing("u1") == []


def test_route_runs_and_serves(monkeypatch, tmp_path):
    from backend.api.routes import portfolio_report as route

    monkeypatch.setattr(PRR, "REPORT_DIR", tmp_path)
    t = _all()

    async def fake_run(user, start, end, balance, target_dd, include_slots, ids, channel_ids, include_channels, title, progress):
        progress("working", 0.5)
        rep = PR.build_report(t, {"s1 | XAUUSD": 1.0, "s2 | US30": 2.0, "COPY | Gold": 1.5}, balance, start, end, target_dd)
        rep["title"] = title or "x"
        return rep

    monkeypatch.setattr(PRR, "run", fake_run)
    app = FastAPI()
    app.include_router(route.router)
    app.dependency_overrides[route.get_current_user] = lambda: type("U", (), {"id": "u1"})()
    c = TestClient(app)
    assert c.post("/api/portfolio-report/run", json={"start": "2026-02-01", "end": "2026-01-01"}).status_code == 400
    assert c.post("/api/portfolio-report/run", json={"start": "2026-01-01", "channel_ids": ["abc"]}).status_code == 400
    assert c.post("/api/portfolio-report/run", json={"start": "2026-01-01", "balance": 0}).status_code == 400
    seen = {}
    _orig = fake_run

    async def spy(*a):
        seen["ids"] = a[7]
        return await _orig(*a)

    monkeypatch.setattr(PRR, "run", spy)
    r = c.post("/api/portfolio-report/run", json={"start": "2026-01-01", "end": "2026-06-30", "title": "T",
                                                   "channel_ids": ["1764000000000123", 42]})
    assert r.status_code == 200
    jid = r.json()["job_id"]
    for _ in range(100):
        j = c.get(f"/api/portfolio-report/jobs/{jid}").json()
        if j["status"] != "running":
            break
        time.sleep(0.05)
    assert j["status"] == "done", j
    assert seen["ids"] == [1764000000000123, 42]          # the page sends channel ids as text
    rid = j["report_id"]
    assert c.get("/api/portfolio-report").json()["reports"][0]["title"] == "T"
    assert c.get(f"/api/portfolio-report/{rid}").json()["versions"]["N"]["series"]["months_pct"]
    pdf = c.get(f"/api/portfolio-report/{rid}/pdf?trades=false")
    assert pdf.status_code == 200 and pdf.content[:4] == b"%PDF"
    csv = c.get(f"/api/portfolio-report/{rid}/trades.csv").text.splitlines()
    assert csv[0].startswith("source,type") and len(csv) == len(t) + 1
    assert c.delete(f"/api/portfolio-report/{rid}").status_code == 200
    assert c.get(f"/api/portfolio-report/{rid}").status_code == 404
