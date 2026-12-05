"""Offline acceptance client. Run against an isolated, synthetic-only AQTS checkout."""

import csv
import hashlib
import io
import json
import os
import sqlite3
import subprocess
import tempfile
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

from playwright.sync_api import sync_playwright

root = Path.cwd()
out = root / "evidence/setup/browser"
out.mkdir(parents=True, exist_ok=True)
url = "http://127.0.0.1:" + os.environ["AQTS_PORT"]
venv = root / ".venv/bin/python"
symbols = {fmt: f"QA{uuid4().hex[:5].upper()}.US" for fmt in ("csv", "json", "parquet")}
metrics = {}
errors = []
external = []
with sync_playwright() as pw, tempfile.TemporaryDirectory() as tmp:
    browser = pw.chromium.launch(
        executable_path="/usr/bin/chromium", args=["--disable-background-networking"]
    )
    page = browser.new_page(viewport={"width": 1480, "height": 1000}, locale="zh-CN")
    page.set_default_timeout(10000)
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)
    page.on(
        "request",
        lambda r: external.append(r.url) if urlsplit(r.url).hostname != "127.0.0.1" else None,
    )

    def nav(name):
        page.locator(f'[data-page="{name}"]').click()
        page.wait_for_load_state("networkidle")

    def snap(name):
        page.screenshot(path=str(out / (name + ".png")), full_page=True)

    def click(selector, path):
        with page.expect_response(
            lambda r: (
                urlsplit(r.url).path == path
                and r.request.method == ("GET" if path == "/api/market-data/bars" else "POST")
            )
        ) as result:
            page.locator(selector).first.click()
        resp = result.value
        assert resp.ok, (path, resp.status, resp.text())
        page.wait_for_load_state("networkidle")
        return resp.json()

    def get(path):
        return page.request.get(url + path).json()

    page.goto(url)
    page.wait_for_selector("#page-content .card")
    snap("dashboard")
    bars = get("/api/market-data/bars")["bars"][:45]
    rows = [{k: b[k] for k in ("date", "open", "high", "low", "close", "volume")} for b in bars]
    rawdir = Path(tmp)
    csv_buf = io.StringIO()
    w = csv.DictWriter(csv_buf, fieldnames=list(rows[0]))
    w.writeheader()
    w.writerows(rows)
    (rawdir / "sample.csv").write_text(csv_buf.getvalue())
    (rawdir / "sample.json").write_text(json.dumps(rows))
    subprocess.run(  # noqa: S603 -- fixed local executable and argument list
        [
            venv,
            "-c",
            "import sys,json,pyarrow as pa,pyarrow.parquet as pq; "
            "pq.write_table(pa.Table.from_pylist(json.load(open(sys.argv[1]))),sys.argv[2])",
            rawdir / "sample.json",
            rawdir / "sample.parquet",
        ],
        check=True,
    )
    nav("data_lake")
    for fmt, sym in symbols.items():
        page.fill("#imp-symbol", sym)
        page.locator("#imp-file").set_input_files(rawdir / f"sample.{fmt}")
        page.wait_for_function("document.querySelector('#imp-content').value.length > 300")
        r = click("#btn-imp-preview", "/api/data/import")
        assert r["clean_records"] == 45 and r["written_parquet_files"] == 0
        r = click("#btn-imp-commit", "/api/data/import")
        assert r["origin_tag"] == "SYNTHETIC" and r["written_parquet_files"] > 0
        page.wait_for_function(
            "(sym) => document.querySelector('#imp-result')?.textContent.includes(sym)", arg=sym
        )
    snap("data_lake")
    assert get("/api/data/lake/symbols")["integrity_ok"]
    nav("market")
    page.wait_for_selector("#mkt-meta .badge")
    page.select_option("#mkt-sym", symbols["csv"])
    page.fill("#mkt-start", rows[2]["date"])
    page.fill("#mkt-end", rows[5]["date"])
    filtered = click("#btn-mkt-load", "/api/market-data/bars")["bars"]
    assert [b["date"] for b in filtered] == [b["date"] for b in rows[2:6]], (
        symbols,
        filtered,
        rows[2:6],
    )
    page.hover("#canvas-price")
    assert "收" in page.get_attribute("#canvas-price", "title")
    snap("market")
    nav("backtest")
    page.fill("#bt-syms", symbols["csv"])
    page.select_option("#bt-strat", "sma_crossover")
    page.fill("#bt-params", '{"fast":2,"slow":5}')
    page.fill("#bt-cash", "10000")
    bt = click("#btn-run-bt", "/api/backtests/run")
    fills = [o for o in bt["orders"] if o["status"] == "FILLED"]
    assert fills and all(o["signal_date"] < o["fill_date"] for o in fills)
    cash = Decimal(bt["ledger_final"]["cash"]["USD"])
    qty = bt["ledger_final"]["positions"].get(symbols["csv"], 0)
    nav_end = cash + qty * Decimal(str(rows[-1]["close"]))
    assert abs(nav_end - Decimal(bt["metrics"]["final_nav"])) <= Decimal("0.01")
    assert Decimal(str(bt["series"]["nav"][-1])) == Decimal(bt["metrics"]["final_nav"])
    candle = page.locator("#bt-candles")
    rect = candle.bounding_box()
    fill = fills[0]
    idx = [b["date"] for b in bt["series"]["primary_bars"]].index(fill["fill_date"])
    candle.hover(position={"x": 60 + (idx + 0.5) * (rect["width"] - 80) / 45, "y": 100})
    assert fill["fill_price"] in candle.get_attribute("title")
    metrics["backtest"] = {
        "nav": str(nav_end),
        "filled": len(fills),
        "drawdown_pct": bt["metrics"]["max_drawdown_pct"],
        "run_id": bt["run_id"],
    }
    snap("backtest")
    nav("compare")
    comp = click("#btn-cmp-run", "/api/backtests/compare")
    assert len(comp["comparisons"]) == 3
    opt = click("#btn-opt-run", "/api/optimize/params")
    assert opt["trials_executed"] > 0
    snap("compare")
    nav("portfolio")
    page.fill("#port-cap", "0.25")
    port = click("#btn-port-run", "/api/portfolio/optimize")
    weights = [Decimal(v) for v in port["weights"].values()]
    assert max(weights) <= Decimal(".25") and sum(weights) + Decimal(port["cash_weight"]) == 1
    metrics["portfolio"] = [port["weights"], port["cash_weight"], port["expected_annual_vol_pct"]]
    snap("portfolio")
    nav("risk")
    page.fill("#rk-qty", "999999")
    risk = click("#btn-rk-eval", "/api/risk/evaluate")
    assert risk["approved"] is False
    snap("risk")
    nav("sim")
    page.fill("#sim-qty", "1")
    sim = click("#btn-sim-order", "/api/sim/orders")
    assert sim["status"] == "FILLED" and sim["account"]["broker_connected"] is False
    rec = click("#btn-sim-reconcile", "/api/sim/reconcile")
    assert rec["ok"] and rec["detail"]["accounting_error"] == "0.00"
    snap("sim")
    nav("ai_research")
    for goal, strategy in [
        ("研究RSI均值回归", "rsi_mean_reversion"),
        ("研究突破", "donchian_breakout"),
    ]:
        page.fill("#ai-goal", goal)
        res = click("#btn-ai-run", "/api/ai/research")
        assert res["model_is_mock"] and any(
            c["strategy_id"] == strategy and c["params"] and "oos_return_pct" in c
            for c in res["candidates"]
        )
    snap("ai")
    nav("scheduler")
    job = click("#btn-job-create", "/api/scheduler/jobs")
    run = click(
        f'.btn-run-job[data-id="{job["job_id"]}"]', f"/api/scheduler/jobs/{job['job_id']}/run"
    )
    assert run["status"] == "COMPLETED"
    backup = click("#btn-ops-backup", "/api/ops/backup")
    snap("scheduler")
    archive = Path(backup["archive_path"])
    assert hashlib.sha256(archive.read_bytes()).hexdigest() == backup["archive_sha256"]
    dst = rawdir / "restored"
    subprocess.run(  # noqa: S603 -- fixed local executable and argument list
        [
            venv,
            root / "scripts/backup_and_restore.py",
            "restore",
            "--archive",
            archive,
            "--dst",
            dst,
        ],
        env={**os.environ, "PYTHONPATH": str(root / "packages/core/src")},
        check=True,
    )
    state = root / "local_state"
    counts = {}
    for db in ["aqts_state.db", "local_oms.db"]:
        with sqlite3.connect(state / db) as src, sqlite3.connect(dst / db) as restored:
            assert restored.execute("pragma integrity_check").fetchone() == ("ok",)
            assert list(src.iterdump()) == list(restored.iterdump())
            for (table,) in restored.execute("select name from sqlite_master where type='table'"):
                identifier = '"' + table.replace('"', '""') + '"'
                query = f"SELECT COUNT(*) FROM {identifier}"  # noqa: S608 -- quoted local schema
                counts[table] = restored.execute(query).fetchone()[0]
    for f in (state / "parquet_lake").rglob("*"):
        if f.is_file():
            assert (dst / f.relative_to(state)).read_bytes() == f.read_bytes()
    metrics["restored_table_rows"] = counts
    prior = get("/api/sim/account")
    subprocess.run([root / "scripts/linux/stop_linux.sh"], check=True)  # noqa: S603
    subprocess.run([root / "scripts/linux/start_linux.sh"], check=True)  # noqa: S603
    after = get("/api/sim/account")
    for key in ("cash_usd", "cash_hkd", "positions", "recent_orders", "kill_switch_active"):
        assert after[key] == prior[key], key
    assert not errors and not external, (errors, external)
    metrics.update(
        pages=10,
        formats=list(symbols),
        restored_files=backup["file_count"],
        chrome=browser.version,
        page_errors=errors,
        external_requests=external,
        restart_persistence=True,
    )
    (out / "results.json").write_text(json.dumps(metrics, indent=2, ensure_ascii=False))
    print(json.dumps(metrics, ensure_ascii=False))
    browser.close()
