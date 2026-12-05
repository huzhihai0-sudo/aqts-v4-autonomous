"""Integration & DOM/JS regression tests for AQTS Stage G1 Web/API fixes (F-001..F-009)."""

from __future__ import annotations

import json
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from aqts_api.app import create_app

REPO_ROOT = Path(__file__).resolve().parents[2]
STATIC_DIR = REPO_ROOT / "apps" / "web" / "static"


def _run_node_script(script: str) -> dict[str, Any]:
    node_bin = shutil.which("node")
    assert node_bin is not None, "node executable is required for JS DOM tests"
    proc = subprocess.run(  # noqa: S603
        [node_bin, "-e", script],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, (
        f"Node script failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    )
    return dict(json.loads(proc.stdout.strip()))


_NODE_HARNESS_PREAMBLE = f"""
const fs = require("fs");
const vm = require("vm");
const path = require("path");

const STATIC_DIR = {json.dumps(str(STATIC_DIR))};

function makeClassList(el) {{
  const set = new Set();
  const syncFromAttr = () => {{
    set.clear();
    for (const c of String(el.className || "").split(/\\s+/).filter(Boolean)) set.add(c);
  }};
  const syncToAttr = () => {{
    el._className = Array.from(set).join(" ");
  }};
  return {{
    add(...cls) {{ syncFromAttr(); cls.forEach(c => set.add(c)); syncToAttr(); }},
    remove(...cls) {{ syncFromAttr(); cls.forEach(c => set.delete(c)); syncToAttr(); }},
    toggle(c, force) {{
      syncFromAttr();
      const on = force === undefined ? !set.has(c) : Boolean(force);
      if (on) set.add(c); else set.delete(c);
      syncToAttr();
      return on;
    }},
    contains(c) {{ syncFromAttr(); return set.has(c); }},
  }};
}}

function parseAttrs(raw) {{
  const attrs = {{}};
  const re = /([a-zA-Z0-9_:-]+)(?:\\s*=\\s*(?:"([^"]*)"|'([^']*)'|([^\\s>]+)))?/g;
  let m;
  while ((m = re.exec(raw)) !== null) {{
    const k = m[1];
    let v = "";
    if (m[2] !== undefined) v = m[2];
    else if (m[3] !== undefined) v = m[3];
    else if (m[4] !== undefined) v = m[4];
    attrs[k] = v;
  }}
  return attrs;
}}

function createNode(tagName, attrs = {{}}) {{
  const el = {{
    tagName: tagName.toUpperCase(),
    nodeType: 1,
    children: [],
    parentElement: null,
    _innerHTML: "",
    _className: attrs.class || "",
    id: attrs.id || "",
    value: attrs.value !== undefined ? attrs.value : "",
    type: attrs.type || "",
    checked: Object.prototype.hasOwnProperty.call(attrs, "checked"),
    disabled: Object.prototype.hasOwnProperty.call(attrs, "disabled"),
    hidden: Object.prototype.hasOwnProperty.call(attrs, "hidden"),
    title: attrs.title || "",
    style: {{}},
    dataset: {{}},
    attributes: {{ ...attrs }},
    _listeners: {{}},
    isConnected: true,
    width: 600,
    height: 360,
    clientWidth: 600,
    onclick: null,
    onchange: null,
    oninput: null,
    get className() {{ return this._className; }},
    set className(v) {{ this._className = String(v || ""); }},
    get textContent() {{
      if (this._textContent !== undefined && !this.children.length) return this._textContent;
      return (this._textContent || "") + this.children.map(c => c.textContent).join("");
    }},
    set textContent(v) {{
      this.children = [];
      this._textContent = String(v ?? "");
    }},
    get innerHTML() {{ return this._innerHTML; }},
    set innerHTML(html) {{
      this._innerHTML = String(html ?? "");
      this.children = [];
      this._textContent = undefined;
      parseInto(this, this._innerHTML);
    }},
    appendChild(child) {{
      child.parentElement = this;
      child.isConnected = this.isConnected;
      this.children.push(child);
      return child;
    }},
    replaceChildren(...nodes) {{
      this.children = [];
      for (const n of nodes) this.appendChild(n);
    }},
    remove() {{
      if (this.parentElement) {{
        this.parentElement.children = this.parentElement.children.filter(c => c !== this);
        this.parentElement = null;
      }}
      this.isConnected = false;
    }},
    setAttribute(k, v) {{
      this.attributes[k] = String(v);
      if (k === "id") this.id = String(v);
      if (k === "class") this._className = String(v);
      if (k === "disabled") this.disabled = true;
      if (k.startsWith("data-")) {{
        const camel = k.slice(5).replace(/-([a-z])/g, (_, ch) => ch.toUpperCase());
        this.dataset[camel] = String(v);
      }}
    }},
    removeAttribute(k) {{
      delete this.attributes[k];
      if (k === "disabled") this.disabled = false;
    }},
    addEventListener(ev, fn) {{
      if (!this._listeners[ev]) this._listeners[ev] = [];
      this._listeners[ev].push(fn);
    }},
    removeEventListener(ev, fn) {{
      if (!this._listeners[ev]) return;
      this._listeners[ev] = this._listeners[ev].filter(f => f !== fn);
    }},
    dispatchEvent(ev) {{
      const list = this._listeners[ev.type] || [];
      for (const fn of list) fn(ev);
    }},
    click() {{
      if (this.disabled) return;
      if (typeof this.onclick === "function") {{
        return this.onclick({{ target: this, currentTarget: this }});
      }}
    }},
    focus() {{}},
    getBoundingClientRect() {{ return {{ left: 0, top: 0, width: 720, height: 360 }}; }},
    getContext() {{
      return {{
        setTransform() {{}}, fillRect() {{}}, clearRect() {{}}, save() {{}}, restore() {{}},
        beginPath() {{}}, moveTo() {{}}, lineTo() {{}}, stroke() {{}}, fill() {{}},
        fillText() {{}}, setLineDash() {{}}, closePath() {{}},
        createLinearGradient() {{ return {{ addColorStop() {{}} }}; }},
      }};
    }},
    querySelectorAll(sel) {{ return queryAll(this, sel); }},
    querySelector(sel) {{ return queryAll(this, sel)[0] || null; }},
  }};
  el.classList = makeClassList(el);
  for (const [k, v] of Object.entries(attrs)) {{
    if (k.startsWith("data-")) {{
      const camel = k.slice(5).replace(/-([a-z])/g, (_, ch) => ch.toUpperCase());
      el.dataset[camel] = v;
    }}
  }}
  if (tagName.toLowerCase() === "select") {{
    Object.defineProperty(el, "_syncValue", {{
      value() {{
        const opts = queryAll(el, "option");
        const selOpt =
          opts.find(o => Object.prototype.hasOwnProperty.call(o.attributes, "selected")) || opts[0];
        if (selOpt && !el._manualValue) {{
          el.value =
            selOpt.attributes.value !== undefined ? selOpt.attributes.value : selOpt.textContent;
        }}
      }},
    }});
  }}
  return el;
}}

function parseInto(parent, html) {{
  const stack = [parent];
  const voidTags = new Set(["input", "br", "hr", "img", "meta", "link"]);
  const tokenRe = /<\\/?([a-zA-Z0-9-]+)([^>]*)>|([^<]+)/g;
  let m;
  while ((m = tokenRe.exec(html)) !== null) {{
    if (m[3] !== undefined) {{
      const top = stack[stack.length - 1];
      top._textContent = (top._textContent || "") + m[3];
      continue;
    }}
    const full = m[0];
    const tag = m[1].toLowerCase();
    const attrStr = m[2] || "";
    if (full.startsWith("</")) {{
      while (stack.length > 1) {{
        const popped = stack.pop();
        if (popped.tagName.toLowerCase() === tag) {{
          if (popped._syncValue) popped._syncValue();
          break;
        }}
      }}
      continue;
    }}
    const selfClose = attrStr.trim().endsWith("/") || voidTags.has(tag);
    const attrs = parseAttrs(attrStr);
    const node = createNode(tag, attrs);
    stack[stack.length - 1].appendChild(node);
    if (!selfClose) {{
      stack.push(node);
    }} else if (tag === "input" && attrs.value !== undefined) {{
      node.value = attrs.value;
    }}
  }}
  for (const n of queryAll(parent, "select")) {{
    if (n._syncValue) n._syncValue();
  }}
}}

function matchSingle(node, sel) {{
  if (sel.startsWith("#")) return node.id === sel.slice(1);
  if (sel.startsWith(".")) return node.classList.contains(sel.slice(1));
  const attrM = sel.match(/^\\[([a-zA-Z0-9_-]+)\\]$/);
  if (attrM) return Object.prototype.hasOwnProperty.call(node.attributes, attrM[1]);
  return node.tagName.toLowerCase() === sel.toLowerCase();
}}

function matchCompound(node, part) {{
  const re = /(#[a-zA-Z0-9_-]+|\\.[a-zA-Z0-9_-]+|\\[[a-zA-Z0-9_-]+\\]|[a-zA-Z0-9_-]+)/g;
  const tokens = part.match(re) || [];
  let checked = false;
  for (const t of tokens) {{
    if (t === ":checked") {{
      if (!node.checked) return false;
      checked = true;
    }} else if (!matchSingle(node, t)) {{
      return false;
    }}
  }}
  if (part.includes(":checked") && !checked && !node.checked) return false;
  return tokens.length > 0;
}}

function queryAll(root, selector) {{
  const parts = selector.trim().split(/\\s+/);
  const frontier = [];
  function collectAll(node, acc) {{
    for (const c of node.children) {{
      acc.push(c);
      collectAll(c, acc);
    }}
  }}
  collectAll(root, frontier);
  if (parts.length === 1) {{
    const p = parts[0];
    const wantChecked = p.includes(":checked");
    const clean = p.replace(":checked", "");
    return frontier.filter(n => matchCompound(n, clean) && (!wantChecked || n.checked));
  }}
  let current = [root];
  for (let i = 0; i < parts.length; i++) {{
    const p = parts[i];
    const wantChecked = p.includes(":checked");
    const clean = p.replace(":checked", "");
    const next = [];
    for (const base of current) {{
      const desc = [];
      collectAll(base, desc);
      for (const d of desc) {{
        if (matchCompound(d, clean) && (!wantChecked || d.checked) && !next.includes(d)) {{
          next.push(d);
        }}
      }}
    }}
    current = next;
  }}
  return current;
}}

const rootEl = createNode("body");
const pageEl = createNode("div", {{ id: "page-content" }});
const apiStateEl = createNode("span", {{ id: "api-state" }});
const taskBadgeEl = createNode("span", {{ id: "global-task-badge" }});
const toastStackEl = createNode("div", {{ id: "toast-stack" }});
rootEl.appendChild(apiStateEl);
rootEl.appendChild(taskBadgeEl);
rootEl.appendChild(toastStackEl);
rootEl.appendChild(pageEl);

const document = {{
  documentElement: createNode("html"),
  body: rootEl,
  getElementById(id) {{
    return queryAll(rootEl, "#" + id)[0] || null;
  }},
  querySelector(sel) {{ return queryAll(rootEl, sel)[0] || null; }},
  querySelectorAll(sel) {{ return queryAll(rootEl, sel); }},
  createElement(tag) {{ return createNode(tag); }},
  addEventListener() {{}},
  removeEventListener() {{}},
}};

const context = {{
  document,
  console,
  setTimeout,
  clearTimeout,
  AbortController,
  devicePixelRatio: 1,
  addEventListener() {{}},
  removeEventListener() {{}},
  dispatchEvent() {{}},
  CustomEvent: function(name) {{ this.type = name; }},
  AQTSNavigate: () => {{}},
  URL: {{ createObjectURL: () => "blob:mock", revokeObjectURL() {{}} }},
  Blob: function(parts, opts) {{ this.parts = parts; this.opts = opts; }},
  getComputedStyle: () => ({{ getPropertyValue: () => "" }}),
  fetch: async () => {{ throw new Error("fetch not mocked"); }},
  AQTSGlassPlot: {{ drawLineSeries() {{}} }},
}};
context.window = context;
vm.createContext(context);

function loadScript(rel) {{
  const code = fs.readFileSync(path.join(STATIC_DIR, rel), "utf8");
  vm.runInContext(code, context, {{ filename: rel }});
}}

loadScript("icons.js");
loadScript("core.js");
loadScript("charts.js");
loadScript("pages/page_overview.js");
loadScript("pages/page_market.js");
loadScript("pages/page_research.js");
loadScript("pages/page_ops.js");
loadScript("ui.js");
loadScript("workspace.js");
"""


# ---------------------------------------------------------------------------
# F-001: Sim Order Double-Click, Idempotency & Network Recovery
# ---------------------------------------------------------------------------


def test_f001_sim_order_idempotency_replay_conflict_and_get_route(tmp_path: Path) -> None:
    client = TestClient(create_app(state_dir=tmp_path / "state"))

    assert client.get("/api/sim/orders/MISSING-KEY").status_code == 404

    order_payload = {
        "symbol": "SYN_AAPL.US",
        "market": "US",
        "side": "BUY",
        "quantity": 10,
        "price": "200.00",
        "idempotency_key": "G1-IDEMP-001",
    }
    first = client.post("/api/sim/orders", json=order_payload)
    assert first.status_code == 200
    first_data = first.json()
    assert first_data["status"] == "FILLED"
    assert first_data.get("idempotent_replay") is not True
    cash_after_first = first_data["account"]["cash_usd"]
    pos_after_first = first_data["account"]["positions"]["SYN_AAPL.US"]

    fetched = client.get("/api/sim/orders/G1-IDEMP-001")
    assert fetched.status_code == 200
    assert fetched.json()["client_order_id"] == "G1-IDEMP-001"
    assert fetched.json()["quantity"] == 10

    replay = client.post("/api/sim/orders", json=order_payload)
    assert replay.status_code == 200
    replay_data = replay.json()
    assert replay_data["idempotent_replay"] is True
    assert replay_data["client_order_id"] == "G1-IDEMP-001"
    assert replay_data["account"]["cash_usd"] == cash_after_first
    assert replay_data["account"]["positions"]["SYN_AAPL.US"] == pos_after_first

    conflict = client.post(
        "/api/sim/orders",
        json={**order_payload, "quantity": 12},
    )
    assert conflict.status_code == 409


def test_f001_sim_ui_double_click_lock_and_network_recovery_get() -> None:
    res = _run_node_script(
        _NODE_HARNESS_PREAMBLE
        + """
(async () => {
  const calls = [];
  let releaseOrder;
  let mode = "first";
  const okResp = (obj) => ({ ok: true, status: 200, text: async () => JSON.stringify(obj) });
  context.fetch = async (url, opts) => {
    const body = opts && opts.body ? JSON.parse(opts.body) : null;
    calls.push({ url, method: (opts && opts.method) || "GET", body });
    if (url === "/api/sim/account") {
      return okResp({
        cash_usd: "100000.00", cash_hkd: "500000.00",
        positions: {}, recent_orders: [], kill_switch_active: false, frozen: false,
      });
    }
    if (url === "/api/sim/valuation") {
      return okResp({
        nav: "100000.00", exposure: "0.00",
        base_currency: "USD", fx_source: "SYNTHETIC_FX", lots: [],
      });
    }
    if (url === "/api/sim/orders" && mode === "first") {
      return new Promise((resolve) => {
        releaseOrder = () => resolve(okResp({
          client_order_id: calls[calls.length - 1].body.idempotency_key,
          status: "FILLED",
          reason: "local_sim_matched",
        }));
      });
    }
    if (url === "/api/sim/orders" && mode === "network_fail") {
      throw new TypeError("network disconnected");
    }
    if (url.startsWith("/api/sim/orders/") && mode === "network_fail") {
      const cid = decodeURIComponent(url.split("/").pop());
      return okResp({ client_order_id: cid, status: "FILLED", reason: "local_sim_matched" });
    }
    throw new Error("Unexpected URL: " + url);
  };

  await context.AQTSPages.sim(pageEl);
  const btn = document.getElementById("btn-sim-order");
  const p1 = btn.onclick();
  const disabledSync = btn.disabled;
  const p2 = btn.onclick();
  releaseOrder();
  await p1;
  await p2;

  const postCallsRun1 = calls.filter(c => c.url === "/api/sim/orders" && c.method === "POST");

  calls.length = 0;
  mode = "network_fail";
  await context.AQTSPages.sim(pageEl);
  const btn2 = document.getElementById("btn-sim-order");
  await btn2.onclick();

  const postCallsRun2 = calls.filter(c => c.url === "/api/sim/orders" && c.method === "POST");
  const getCallsRun2 = calls.filter(
    c => c.url.startsWith("/api/sim/orders/") && c.method === "GET"
  );
  const sentKey = postCallsRun2[0].body.idempotency_key;
  const queriedKey = decodeURIComponent(getCallsRun2[0].url.split("/").pop());
  const msgHtml = document.getElementById("sim-msg").innerHTML;

  console.log(JSON.stringify({
    disabledSync,
    postCountRun1: postCallsRun1.length,
    postCountRun2: postCallsRun2.length,
    getOrderCountRun2: getCallsRun2.length,
    sameIntentKeyQueried: sentKey === queriedKey,
    msgHasConfirmed: msgHtml.includes("FILLED"),
    btnReenabled: !document.getElementById("btn-sim-order").disabled,
  }));
})();
"""
    )
    assert res["disabledSync"] is True
    assert res["postCountRun1"] == 1
    assert res["postCountRun2"] == 1
    assert res["getOrderCountRun2"] == 1
    assert res["sameIntentKeyQueried"] is True
    assert res["msgHasConfirmed"] is True
    assert res["btnReenabled"] is True


# ---------------------------------------------------------------------------
# F-002: Strict Quantity Validation & HK Lot Size 100
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("bad_qty", [0, -5, 1.7, 1.0, "1.7", "0", "-3", "1e2", "abc", True, False])
def test_f002_api_rejects_invalid_and_fractional_quantities(tmp_path: Path, bad_qty: Any) -> None:
    client = TestClient(create_app(state_dir=tmp_path / "state"))

    r_sim = client.post(
        "/api/sim/orders",
        json={
            "symbol": "SYN_AAPL.US",
            "market": "US",
            "side": "BUY",
            "quantity": bad_qty,
            "price": "200.00",
            "idempotency_key": "BAD-QTY-1",
        },
    )
    assert r_sim.status_code in (400, 422)

    r_rk = client.post(
        "/api/risk/evaluate",
        json={
            "symbol": "SYN_AAPL.US",
            "market": "US",
            "side": "BUY",
            "quantity": bad_qty,
            "price": "200.00",
        },
    )
    assert r_rk.status_code in (400, 422)


def test_f002_api_enforces_hk_lot_size_100(tmp_path: Path) -> None:
    client = TestClient(create_app(state_dir=tmp_path / "state"))

    r_sim_bad = client.post(
        "/api/sim/orders",
        json={
            "symbol": "SYN_0700.HK",
            "market": "HK",
            "side": "BUY",
            "quantity": 50,
            "price": "380.00",
            "idempotency_key": "HK-BAD-LOT",
        },
    )
    assert r_sim_bad.status_code == 400

    r_rk_bad = client.post(
        "/api/risk/evaluate",
        json={"symbol": "SYN_0700.HK", "quantity": 50, "price": "380.00"},
    )
    assert r_rk_bad.status_code == 400

    r_sim_ok = client.post(
        "/api/sim/orders",
        json={
            "symbol": "SYN_0700.HK",
            "market": "HK",
            "side": "BUY",
            "quantity": 100,
            "price": "380.00",
            "idempotency_key": "HK-OK-LOT",
        },
    )
    assert r_sim_ok.status_code == 200


def test_f002_ui_blocks_fractional_invalid_and_hk_odd_lot_before_fetch() -> None:
    res = _run_node_script(
        _NODE_HARNESS_PREAMBLE
        + """
(async () => {
  let orderFetchCount = 0;
  let riskFetchCount = 0;
  const okResp = (obj) => ({ ok: true, status: 200, text: async () => JSON.stringify(obj) });
  context.fetch = async (url) => {
    if (url === "/api/sim/account") {
      return okResp({
        cash_usd: "100000.00", cash_hkd: "500000.00",
        positions: {}, recent_orders: [], kill_switch_active: false, frozen: false,
      });
    }
    if (url === "/api/sim/valuation") {
      return okResp({
        nav: "100000.00", exposure: "0.00",
        base_currency: "USD", fx_source: "SYNTHETIC_FX", lots: [],
      });
    }
    if (url === "/api/risk/rules") {
      return okResp({
        limits: {
          max_single_order_notional: "25% NAV",
          max_single_position_weight: "0.40",
          max_daily_loss_pct: "3.0",
          max_drawdown_pct: "12.0",
        },
        kill_switch_active: false,
        recent_events: [],
      });
    }
    if (url === "/api/sim/orders") { orderFetchCount++; return okResp({}); }
    if (url === "/api/risk/evaluate") { riskFetchCount++; return okResp({}); }
    throw new Error("Unexpected URL: " + url);
  };

  await context.AQTSPages.sim(pageEl);
  const simBadInputs = ["1.7", "0", "-5", "1e2", "abc", ""];
  const simErrors = [];
  for (const val of simBadInputs) {
    document.getElementById("sim-qty").value = val;
    await document.getElementById("btn-sim-order").onclick();
    simErrors.push(document.getElementById("sim-msg").innerHTML.includes("error-state"));
  }
  document.getElementById("sim-mkt").value = "HK";
  document.getElementById("sim-sym").value = "SYN_0700.HK";
  document.getElementById("sim-qty").value = "50";
  await document.getElementById("btn-sim-order").onclick();
  const simHkErr = document.getElementById("sim-msg").innerHTML.includes("100");

  await context.AQTSPages.risk(pageEl);
  const rkErrors = [];
  for (const val of simBadInputs) {
    document.getElementById("rk-qty").value = val;
    await document.getElementById("btn-rk-eval").onclick();
    rkErrors.push(document.getElementById("rk-eval-out").innerHTML.includes("error-state"));
  }
  document.getElementById("rk-sym").value = "SYN_0700.HK";
  document.getElementById("rk-qty").value = "50";
  await document.getElementById("btn-rk-eval").onclick();
  const rkHkErr = document.getElementById("rk-eval-out").innerHTML.includes("100");

  console.log(JSON.stringify({
    orderFetchCount, riskFetchCount, simErrors, simHkErr, rkErrors, rkHkErr,
  }));
})();
"""
    )
    assert res["orderFetchCount"] == 0
    assert res["riskFetchCount"] == 0
    assert all(res["simErrors"])
    assert res["simHkErr"] is True
    assert all(res["rkErrors"])
    assert res["rkHkErr"] is True


# ---------------------------------------------------------------------------
# F-003: Null / Empty / Boolean / NaN vs Genuine Zero Formatting
# ---------------------------------------------------------------------------


def test_f003_missing_values_render_na_distinct_from_genuine_zero() -> None:
    res = _run_node_script(
        _NODE_HARNESS_PREAMBLE
        + """
const A = context.AQTS;
const UI = context.AQTSUI;
const missing = [null, undefined, "", "   ", false, true, NaN, Infinity, -Infinity, "N/A", "bad"];
const parsedMissing = missing.map(v => A.parseFiniteNumber(v));
const fmtNumMissing = missing.map(v => A.formatNum(v));
const fmtMoneyMissing = missing.map(v => A.formatMoney(v, "USD"));
const fmtPctMissing = missing.map(v => A.formatSignedPct(v));
const uiNumMissing = missing.map(v => UI.num(v));

console.log(JSON.stringify({
  allParsedNull: parsedMissing.every(x => x === null),
  allNumNA: fmtNumMissing.every(x => x === "N/A"),
  allMoneyNA: fmtMoneyMissing.every(x => x === "N/A"),
  allPctNA: fmtPctMissing.every(x => x.text === "N/A" && x.cls === "fin-neutral"),
  allUiDash: uiNumMissing.every(x => x === "—"),
  zeroParsed: A.parseFiniteNumber(0) === 0 && A.parseFiniteNumber("0.00") === 0,
  zeroNum: A.formatNum(0),
  zeroMoneyUsd: A.formatMoney(0, "USD"),
  zeroMoneyHkd: A.formatMoney("0.00", "HKD"),
  zeroPct: A.formatSignedPct(0),
  uiZero: UI.num(0),
}));
"""
    )
    assert res["allParsedNull"] is True
    assert res["allNumNA"] is True
    assert res["allMoneyNA"] is True
    assert res["allPctNA"] is True
    assert res["allUiDash"] is True
    assert res["zeroParsed"] is True
    assert res["zeroNum"] == "0.00"
    assert res["zeroMoneyUsd"] == "$0.00"
    assert res["zeroMoneyHkd"] == "HK$0.00"
    assert res["zeroPct"] == {"text": "0.00%", "cls": "fin-neutral"}
    assert res["uiZero"] == "0.00"


# ---------------------------------------------------------------------------
# F-004: Market Rapid-Switch Race & Invalid Range Cleanup
# ---------------------------------------------------------------------------


def test_f004_market_invalid_range_api_and_race_abort_cleanup(tmp_path: Path) -> None:
    client = TestClient(create_app(state_dir=tmp_path / "state"))
    bad_range = client.get(
        "/api/market-data/bars",
        params={"symbol": "SYN_AAPL.US", "start_date": "2026-06-30", "end_date": "2026-01-02"},
    )
    assert bad_range.status_code == 400

    res = _run_node_script(
        _NODE_HARNESS_PREAMBLE
        + """
(async () => {
  const aborts = [];
  let resolveSlowAapl;
  let mode = "init";
  const okResp = (obj) => Promise.resolve({
    ok: true, status: 200, text: async () => JSON.stringify(obj),
  });
  const aaplData = {
    symbol: "SYN_AAPL.US", market: "US", origin_tag: "SYNTHETIC", quality_score: "100",
    bars: [{ date: "2026-01-02", open: 200, high: 205, low: 198, close: 202, volume: 1000 }],
  };
  const hkData = {
    symbol: "SYN_0700.HK", market: "HK", origin_tag: "SYNTHETIC", quality_score: "100",
    bars: [{ date: "2026-01-02", open: 380, high: 385, low: 375, close: 382, volume: 2000 }],
  };

  context.fetch = (url, opts) => {
    const signal = opts && opts.signal;
    if (url === "/api/experiments") return okResp([]);
    if (url.includes("symbol=SYN_AAPL.US") && mode === "race") {
      return new Promise((resolve, reject) => {
        if (signal) {
          signal.addEventListener("abort", () => {
            aborts.push("AAPL_ABORTED");
            const err = new Error("Aborted");
            err.name = "AbortError";
            reject(err);
          });
        }
        resolveSlowAapl = () => resolve({
          ok: true, status: 200, text: async () => JSON.stringify(aaplData),
        });
      });
    }
    if (mode === "error") {
      return Promise.resolve({
        ok: false, status: 400, statusText: "Bad Request",
        text: async () => JSON.stringify({ detail: "start_date must be on or before end_date" }),
      });
    }
    if (mode === "empty") {
      return okResp({
        symbol: "SYN_0700.HK", market: "HK",
        origin_tag: "SYNTHETIC", quality_score: "100", bars: [],
      });
    }
    if (url.includes("symbol=SYN_0700.HK")) return okResp(hkData);
    return okResp(aaplData);
  };

  context.AQTS.state.watchlist = [
    { symbol: "SYN_AAPL.US", market: "US", source: "SYNTHETIC" },
    { symbol: "SYN_0700.HK", market: "HK", source: "SYNTHETIC" },
  ];
  context.AQTS.state.selectedSymbol = "SYN_AAPL.US";

  await context.AQTSPages.market(pageEl);
  const symSel = document.getElementById("mkt-sym");

  mode = "race";
  symSel.value = "SYN_AAPL.US";
  const pSlow = symSel.onchange();
  symSel.value = "SYN_0700.HK";
  const pFast = symSel.onchange();
  await pFast;
  if (resolveSlowAapl) resolveSlowAapl();
  await pSlow;

  const inspectorAfterRace = document.getElementById("mkt-inspector-body").innerHTML;
  const apiStateAfterAbort = document.getElementById("api-state").textContent;

  mode = "error";
  await document.getElementById("btn-mkt-load").onclick();
  const inspectorAfterError = document.getElementById("mkt-inspector-body").innerHTML;
  const readoutAfterError = document.getElementById("mkt-readout").innerHTML;

  mode = "ok";
  symSel.value = "SYN_0700.HK";
  await document.getElementById("btn-mkt-load").onclick();
  const inspectorBeforeEmpty = document.getElementById("mkt-inspector-body").innerHTML;
  mode = "empty";
  await document.getElementById("btn-mkt-load").onclick();
  const inspectorAfterEmpty = document.getElementById("mkt-inspector-body").innerHTML;
  const readoutAfterEmpty = document.getElementById("mkt-readout").innerHTML;

  console.log(JSON.stringify({
    aborts,
    inspectorHasHk:
      inspectorAfterRace.includes("SYN_0700.HK") && !inspectorAfterRace.includes("SYN_AAPL.US"),
    apiStateNotOffline: apiStateAfterAbort !== "API 离线",
    inspectorClearedOnError: inspectorAfterError === "",
    readoutClearedOnError: readoutAfterError === "",
    hadInspectorBeforeEmpty: inspectorBeforeEmpty.includes("SYN_0700.HK"),
    inspectorClearedOnEmpty: inspectorAfterEmpty === "",
    readoutClearedOnEmpty: readoutAfterEmpty === "",
  }));
})();
"""
    )
    assert res["aborts"] == ["AAPL_ABORTED"]
    assert res["inspectorHasHk"] is True
    assert res["apiStateNotOffline"] is True
    assert res["inspectorClearedOnError"] is True
    assert res["readoutClearedOnError"] is True
    assert res["hadInspectorBeforeEmpty"] is True
    assert res["inspectorClearedOnEmpty"] is True
    assert res["readoutClearedOnEmpty"] is True


# ---------------------------------------------------------------------------
# F-005: Trades Switch Race & CSV Export Match
# ---------------------------------------------------------------------------


def test_f005_trades_switch_race_and_csv_export_consistency() -> None:
    res = _run_node_script(
        _NODE_HARNESS_PREAMBLE
        + """
(async () => {
  let resolveRun1;
  let lastDownload = null;
  let lastCsvText = null;
  const origCreateElement = document.createElement.bind(document);
  document.createElement = (tag) => {
    const node = origCreateElement(tag);
    if (tag.toLowerCase() === "a") {
      node.click = () => { lastDownload = node.download; };
    }
    return node;
  };
  context.Blob = function(parts) { lastCsvText = parts.join(""); };
  const okResp = (obj) => Promise.resolve({
    ok: true, status: 200, text: async () => JSON.stringify(obj),
  });

  context.fetch = (url) => {
    if (url === "/api/experiments") {
      return okResp([
        { run_id: "RUN-1", strategy_id: "sma_crossover", symbols: ["SYN_AAPL.US"] },
        { run_id: "RUN-2", strategy_id: "buy_and_hold", symbols: ["SYN_0700.HK"] },
      ]);
    }
    if (url === "/api/backtests/RUN-1") {
      return new Promise((resolve) => {
        resolveRun1 = () => resolve({
          ok: true, status: 200,
          text: async () => JSON.stringify({
            run_id: "RUN-1", origin_tag: "SYNTHETIC",
            base_currency: "USD", fx_source: "SYNTHETIC_FX",
            metrics: { total_trading_cost: "10.00" },
            orders: [{
              order_id: "ORD-RUN1", symbol: "SYN_AAPL.US", currency: "USD",
              side: "BUY", status: "FILLED", signal_date: "2026-01-02",
              fill_date: "2026-01-05", quantity: 10, fill_price: "200.00", all_in_cost: "1.00",
            }],
          }),
        });
      });
    }
    if (url === "/api/backtests/RUN-2") {
      return okResp({
        run_id: "RUN-2", origin_tag: "SYNTHETIC",
        base_currency: "HKD", fx_source: "SYNTHETIC_FX",
        metrics: { total_trading_cost: "25.00" },
        orders: [{
          order_id: "ORD-RUN2", symbol: "SYN_0700.HK", currency: "HKD",
          side: "BUY", status: "FILLED", signal_date: "2026-01-02",
          fill_date: "2026-01-05", quantity: 100, fill_price: "380.00", all_in_cost: "25.00",
        }],
      });
    }
    throw new Error("Unexpected URL: " + url);
  };

  const renderPromise = context.AQTSPages.trades(pageEl);
  await new Promise(r => setTimeout(r, 15));

  const csvBtn = document.getElementById("btn-tr-csv");
  const disabledWhileLoading = csvBtn.disabled;

  const sel = document.getElementById("tr-run-select");
  sel.value = "RUN-2";
  sel.onchange({ target: sel });
  await new Promise(r => setTimeout(r, 15));

  resolveRun1();
  await renderPromise;
  await new Promise(r => setTimeout(r, 15));

  const bodyHtml = document.getElementById("tr-body").innerHTML;
  csvBtn.onclick();

  console.log(JSON.stringify({
    disabledWhileLoading,
    csvEnabledAfterLoad: !csvBtn.disabled,
    bodyShowsRun2: bodyHtml.includes("ORD-RUN2") && !bodyHtml.includes("ORD-RUN1"),
    bodyShowsHkdAndFx: bodyHtml.includes("HK$") && bodyHtml.includes("SYNTHETIC_FX"),
    lastDownload,
    csvOk: Boolean(
      lastCsvText && lastCsvText.includes("ORD-RUN2") && !lastCsvText.includes("RUN1")
    ),
  }));
})();
"""
    )
    assert res["disabledWhileLoading"] is True
    assert res["csvEnabledAfterLoad"] is True
    assert res["bodyShowsRun2"] is True
    assert res["bodyShowsHkdAndFx"] is True
    assert res["lastDownload"] == "aqts_trades_RUN-2.csv"
    assert res["csvOk"] is True


# ---------------------------------------------------------------------------
# F-006, F-007, F-008: Comparison Metadata, Empty Selection, Calendar Align,
#                      Base=100 Normalization & Explicit base_currency/fx_source
# ---------------------------------------------------------------------------


def test_f006_f008_backtest_metadata_normalization_and_explicit_base_currency(
    tmp_path: Path,
) -> None:
    state_dir = tmp_path / "state"
    client = TestClient(create_app(state_dir=state_dir))

    r_hkd = client.post(
        "/api/backtests/run",
        json={"symbols": ["SYN_AAPL.US"], "market": "US", "base_currency": "HKD"},
    )
    assert r_hkd.status_code == 200
    b = r_hkd.json()
    assert b["strategy_id"] == "sma_crossover"
    assert b["symbols"] == ["SYN_AAPL.US"]
    assert b["start_date"] == "2026-01-02"
    assert b["end_date"] == "2026-06-30"
    assert b["base_currency"] == "HKD"
    assert b["fx_source"] == "SYNTHETIC_FX"

    r_bad_ccy = client.post(
        "/api/backtests/run",
        json={"symbols": ["SYN_AAPL.US"], "base_currency": "EUR"},
    )
    assert r_bad_ccy.status_code == 400

    legacy_payload = {
        "run_id": "RUN-LEGACY-001",
        "origin_tag": "SYNTHETIC",
        "created_at_utc": "2026-01-10T00:00:00+00:00",
        "request": {
            "strategy_id": "buy_and_hold",
            "symbols": ["SYN_0700.HK"],
            "start_date": "2026-01-02",
            "end_date": "2026-03-31",
        },
        "metrics": {
            "initial_capital": "100000.00",
            "final_nav": "105000.00",
            "cumulative_return_pct": "5.00",
            "max_drawdown_pct": "-2.00",
            "sharpe_ratio": "1.10",
            "total_trading_cost": "10.00",
        },
        "series": {"dates": ["2026-01-02", "2026-03-31"], "nav": [100000.0, 105000.0]},
        "orders": [],
    }
    db_path = state_dir / "aqts_state.db"
    with sqlite3.connect(str(db_path)) as conn:
        conn.execute(
            "INSERT INTO experiments "
            "(run_id, created_at_utc, strategy_id, symbols_json, origin_tag, payload_json) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (
                "RUN-LEGACY-001",
                legacy_payload["created_at_utc"],
                "buy_and_hold",
                json.dumps(["SYN_0700.HK"]),
                "SYNTHETIC",
                json.dumps(legacy_payload),
            ),
        )

    got = client.get("/api/backtests/RUN-LEGACY-001")
    assert got.status_code == 200
    g = got.json()
    assert g["strategy_id"] == "buy_and_hold"
    assert g["symbols"] == ["SYN_0700.HK"]
    assert g["start_date"] == "2026-01-02"
    assert g["end_date"] == "2026-03-31"
    assert g["base_currency"] == "HKD"
    assert g["fx_source"] == "SYNTHETIC_FX"

    exps = client.get("/api/experiments").json()
    leg_item = next(e for e in exps if e["run_id"] == "RUN-LEGACY-001")
    assert leg_item["start_date"] == "2026-01-02"
    assert leg_item["end_date"] == "2026-03-31"
    assert leg_item["base_currency"] == "HKD"
    assert leg_item["fx_source"] == "SYNTHETIC_FX"


def test_f006_f007_f008_equity_compare_alignment_normalization_and_empty_clear() -> None:
    res = _run_node_script(
        _NODE_HARNESS_PREAMBLE
        + """
(async () => {
  let capturedChartOpts = null;
  let destroyCount = 0;
  const origCreateEq = context.AQTSCharts.createEquityView;
  context.AQTSCharts.createEquityView = (opts) => {
    capturedChartOpts = opts;
    const real = origCreateEq(opts);
    return {
      destroy() { destroyCount++; real.destroy(); }
    };
  };
  const okResp = (obj) => Promise.resolve({
    ok: true, status: 200, text: async () => JSON.stringify(obj),
  });

  context.fetch = (url) => {
    if (url === "/api/experiments") {
      return okResp([
        {
          run_id: "RUN-US1", strategy_id: "sma_crossover", symbols: ["SYN_AAPL.US"],
          start_date: "2026-01-02", end_date: "2026-01-05",
          base_currency: "HKD", fx_source: "SYNTHETIC_FX",
        },
        {
          run_id: "RUN-HK1", strategy_id: "buy_and_hold", symbols: ["SYN_0700.HK"],
          start_date: "2026-01-02", end_date: "2026-01-05",
          base_currency: "HKD", fx_source: "SYNTHETIC_FX",
        },
      ]);
    }
    if (url === "/api/backtests/RUN-US1") {
      return okResp({
        run_id: "RUN-US1", origin_tag: "SYNTHETIC",
        strategy_id: "sma_crossover", symbols: ["SYN_AAPL.US"],
        start_date: "2026-01-02", end_date: "2026-01-05",
        base_currency: "HKD", fx_source: "SYNTHETIC_FX",
        metrics: {
          initial_capital: "100000.00", final_nav: "110000.00",
          cumulative_return_pct: "10.00", max_drawdown_pct: "0.00",
          sharpe_ratio: "N/A", total_trading_cost: "10.00",
        },
        series: {
          dates: ["2026-01-02", "2026-01-05"],
          nav: [100000, 110000],
          benchmark_nav: [100000, 105000],
          drawdown_pct: [0, 0],
        },
      });
    }
    if (url === "/api/backtests/RUN-HK1") {
      return okResp({
        run_id: "RUN-HK1", origin_tag: "SYNTHETIC",
        strategy_id: "buy_and_hold", symbols: ["SYN_0700.HK"],
        start_date: "2026-01-02", end_date: "2026-01-05",
        base_currency: "HKD", fx_source: "SYNTHETIC_FX",
        metrics: {
          initial_capital: "500000.00", final_nav: "550000.00",
          cumulative_return_pct: "10.00", max_drawdown_pct: "-1.50",
          sharpe_ratio: "1.20", total_trading_cost: "20.00",
        },
        series: {
          dates: ["2026-01-02", "2026-01-03", "2026-01-05"],
          nav: [500000, 525000, 550000],
          benchmark_nav: [500000, 510000, 520000],
          drawdown_pct: [0, 0, -1.5],
        },
      });
    }
    throw new Error("Unexpected URL: " + url);
  };

  await context.AQTSPages.equity(pageEl);
  const tableHtml = document.getElementById("eq-table").innerHTML;
  const checksHtml = document.getElementById("eq-checks").innerHTML;

  const gapCanvas = document.createElement("canvas");
  const gapReadout = document.createElement("div");
  const eqv = origCreateEq({
    canvas: gapCanvas,
    readoutEl: gapReadout,
    dates: ["2026-01-02", "2026-01-03", "2026-01-05"],
    series: [{ label: "S1", values: [100, null, 110] }],
    drawdowns: [{ label: "DD1", values: [0, null, -1.5] }],
  });
  eqv.destroy();

  const checkboxes = document.querySelectorAll(".eq-chk");
  for (const c of checkboxes) c.checked = false;
  await checkboxes[0].onchange();

  const readoutAfterClear = document.getElementById("eq-readout").innerHTML;
  const tableAfterClear = document.getElementById("eq-table").innerHTML;
  const activeChipsAfterClear = document.querySelectorAll("#eq-checks .chip-toggle.active").length;

  console.log(JSON.stringify({
    alignedDates: capturedChartOpts.dates,
    usNormalized: capturedChartOpts.series[0].values,
    hkNormalized: capturedChartOpts.series[1].values,
    benchNormalized: capturedChartOpts.series[2].values,
    usDdAligned: capturedChartOpts.drawdowns[0].values,
    noUndefinedInChecks: !checksHtml.includes("undefined"),
    noUndefinedInTable: !tableHtml.includes("undefined"),
    tableUsesExplicitHkdForUsSym:
      tableHtml.includes("HK$110,000.00") && tableHtml.includes("SYNTHETIC_FX"),
    tableHasDateRange: tableHtml.includes("2026-01-02 ~ 2026-01-05"),
    destroyCount,
    readoutCleared: readoutAfterClear === "",
    tableHasNoTbodyOrTr: !tableAfterClear.includes("<tbody") && !tableAfterClear.includes("<tr"),
    activeChipsAfterClear,
  }));
})();
"""
    )
    assert res["alignedDates"] == ["2026-01-02", "2026-01-03", "2026-01-05"]
    assert res["usNormalized"] == [100, None, 110]
    assert res["hkNormalized"] == [100, 105, 110]
    assert res["benchNormalized"] == [100, None, 105]
    assert res["usDdAligned"] == [0, None, 0]
    assert res["noUndefinedInChecks"] is True
    assert res["noUndefinedInTable"] is True
    assert res["tableUsesExplicitHkdForUsSym"] is True
    assert res["tableHasDateRange"] is True
    assert res["destroyCount"] >= 1
    assert res["readoutCleared"] is True
    assert res["tableHasNoTbodyOrTr"] is True
    assert res["activeChipsAfterClear"] == 0


# ---------------------------------------------------------------------------
# F-009: Backup 503 Error Handling & Retry Recovery
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "exc",
    [
        PermissionError("test backup unavailable"),
        OSError("disk full"),
        RuntimeError("backup lock error"),
    ],
)
def test_f009_backup_returns_503_on_os_permission_runtime_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, exc: Exception
) -> None:
    def _fail_backup(_state: Path, _archive: Path) -> dict[str, object]:
        raise exc

    app_mod = sys.modules["aqts_api.app"]
    monkeypatch.setattr(app_mod, "backup_application_state", _fail_backup)
    client = TestClient(create_app(state_dir=tmp_path / "state"))
    resp = client.post("/api/ops/backup")
    assert resp.status_code == 503
    assert str(exc) in resp.json()["detail"]


def test_f009_scheduler_backup_ui_error_banner_and_retry_success() -> None:
    res = _run_node_script(
        _NODE_HARNESS_PREAMBLE
        + """
(async () => {
  let attempt = 0;
  const resp = (ok, status, statusText, obj) => ({
    ok, status, statusText, text: async () => JSON.stringify(obj),
  });
  context.fetch = async (url) => {
    if (url === "/api/scheduler/jobs") return resp(true, 200, "OK", []);
    if (url === "/api/diagnostics") return resp(true, 200, "OK", { sqlite_state_db: true });
    if (url === "/api/ops/backup") {
      attempt++;
      if (attempt === 1) {
        return resp(false, 503, "Service Unavailable", { detail: "test backup unavailable" });
      }
      return resp(true, 200, "OK", { file_count: 3, archive_sha256: "deadbeef1234" });
    }
    throw new Error("Unexpected URL: " + url);
  };

  await context.AQTSPages.scheduler(pageEl);
  const btn = document.getElementById("btn-ops-backup");
  await btn.onclick();
  const errHtml = document.getElementById("ops-msg").innerHTML;
  const enabledAfterErr = !btn.disabled;

  await btn.onclick();
  const okHtml = document.getElementById("ops-msg").innerHTML;

  console.log(JSON.stringify({
    errHasExactMsg:
      errHtml.includes("test backup unavailable") && errHtml.includes("disclosure-danger"),
    enabledAfterErr,
    okOverwroteError:
      okHtml.includes("deadbeef1234") &&
      !okHtml.includes("test backup unavailable") &&
      okHtml.includes("disclosure-ok"),
  }));
})();
"""
    )
    assert res["errHasExactMsg"] is True
    assert res["enabledAfterErr"] is True
    assert res["okOverwroteError"] is True
