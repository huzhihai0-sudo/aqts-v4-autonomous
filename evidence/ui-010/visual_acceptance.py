"""Read-only browser checks against a local AQTS instance with saved synthetic runs."""

import json
import os
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright

out = Path(__file__).resolve().parent
base = "http://127.0.0.1:" + os.environ.get("AQTS_PORT", "8010")
sizes = [(390, 844), (768, 1024), (1280, 800), (1920, 1080), (2560, 1440), (3840, 2160)]
errors: list[str] = []
external: list[str] = []
writes: list[str] = []
matrix = []
with sync_playwright() as driver:
    browser = driver.chromium.launch(executable_path="/usr/bin/chromium")
    p = browser.new_page(viewport={"width": 1440, "height": 1000}, locale="zh-CN")
    p.on("pageerror", lambda e: errors.append(str(e)))
    p.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)

    def observe(request):
        if urlsplit(request.url).hostname != "127.0.0.1":
            external.append(request.url)
        if request.method != "GET":
            writes.append(request.method + " " + urlsplit(request.url).path)

    p.on("request", observe)
    p.goto(base, wait_until="networkidle")
    p.wait_for_selector("#equity-plot")
    routes = p.locator("[data-page]").evaluate_all("nodes=>nodes.map(n=>n.dataset.page)")
    assert len(routes) == 15
    latest = p.request.get(base + "/api/experiments").json()[0]
    assert latest["origin_tag"] == "SYNTHETIC"
    p.screenshot(path=str(out / "dashboard-light.png"))
    p.locator('[data-range="20"]').click()
    assert p.locator('[data-range="20"]').get_attribute("aria-pressed") == "true"
    p.locator("#equity-plot").focus()
    p.keyboard.press("ArrowRight")
    assert "策略" in p.locator("#equity-plot").get_attribute("title")
    p.keyboard.press("+")
    p.locator("[data-run]").first.click()
    p.wait_for_selector("#bt-kl-canvas")
    assert latest["run_id"] in p.locator("#bt-output").inner_text()
    p.screenshot(path=str(out / "saved-backtest.png"))
    p.locator('[data-page="strategies"]').click()
    p.wait_for_selector("[data-strategy]")
    controls = p.locator(".table-controls").first
    controls.get_by_label("下一页").click()
    assert "2/2" in controls.inner_text()
    controls.get_by_label("筛选表格").fill("sma")
    assert p.locator("[data-strategy]").count() == 1
    p.locator("[data-strategy]").click()
    p.wait_for_selector("#bt-params")
    assert p.locator("#bt-strat").input_value() == "sma_crossover"
    p.keyboard.press("Control+k")
    p.locator("#cmd-input").fill("SYN_AAPL")
    p.locator(".cmd-item").first.click()
    p.wait_for_selector("#canvas-kline")
    p.locator("#btn-zoom-in").click()
    p.screenshot(path=str(out / "market.png"))
    p.locator('[data-page="dashboard"]').click()
    p.wait_for_selector("#equity-plot")
    p.locator("#toggle-theme").click()
    p.reload(wait_until="networkidle")
    assert p.locator("html").get_attribute("data-theme") == "dark"
    p.screenshot(path=str(out / "dashboard-dark.png"))
    for width, height in sizes:
        p.set_viewport_size({"width": width, "height": height})
        for route in routes:
            p.evaluate("(r)=>{location.hash='/'+r}", route)
            p.wait_for_function("(r)=>AQTS.state.page===r", arg=route)
            p.wait_for_function(
                "()=>document.querySelector('#page-content h1,#page-content h2')"
                " && !document.querySelector('#page-content .loading-state')"
            )
            assert not p.locator("#page-content .error-state").count(), (width, route)
            dims = p.evaluate(
                "()=>[document.documentElement.scrollWidth,window.innerWidth,"
                "document.querySelector('#page-content').getBoundingClientRect().right]"
            )
            assert dims[0] <= width + 1 and dims[2] <= width + 1, (width, route, dims)
            matrix.append([width, height, route])
        if width == 390:
            p.locator("#btn-open-drawer").click()
            p.locator('[data-page="dashboard"]').click()
            p.wait_for_selector("#equity-plot")
            p.locator("#toggle-theme").click()
            p.screenshot(path=str(out / "mobile.png"), full_page=True)
    assert not errors and not external and not writes, (errors, external, writes)
    # Controlled browser fixtures exercise empty and unavailable read endpoints.
    empty_page = browser.new_page()
    empty_page.route("**/api/experiments", lambda r: r.fulfill(json=[]))
    empty_page.route("**/api/portfolio/history", lambda r: r.fulfill(json=[]))
    empty_page.goto(base, wait_until="networkidle")
    assert "尚无回测实验" in empty_page.locator("#page-content").inner_text()
    assert empty_page.locator("#equity-plot").count() == 0
    empty_page.route(
        "**/api/sim/valuation",
        lambda r: r.fulfill(status=503, json={"detail": "QA: valuation unavailable"}),
    )
    empty_page.reload(wait_until="networkidle")
    assert "valuation unavailable" in empty_page.locator("#page-content").inner_text()
    empty_page.close()
    report = {
        "chromium": browser.version,
        "routes": routes,
        "viewport_route_checks": matrix,
        "console_or_page_errors": errors,
        "external_requests": external,
        "write_requests": writes,
        "latest_inspected_run": latest["run_id"],
    }
    (out / "visual-results.json").write_text(json.dumps(report, ensure_ascii=False, indent=2))
    print(len(matrix), "route and viewport checks passed")
