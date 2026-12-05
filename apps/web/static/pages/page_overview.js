/* AQTS Pages: Overview Dashboard, Equity & Drawdown Multi-Compare, Trade Review Ledger */
window.AQTSPages = window.AQTSPages || {};

(function () {
  "use strict";
  const A = window.AQTS;
  const I = window.AQTSIcons;

  window.AQTSPages.equity = async function renderEquity(el) {
    const exps = await A.api("/api/experiments");
    if (!el.isConnected) return;
    A.state.experiments = exps;
    el.innerHTML =
      '<div class="page-header"><div class="page-title-group"><h1 class="page-title">净值与回撤分析</h1><p class="page-subtitle">支持多次回测净值曲线（Base=100 日历对齐归一化）与水下回撤同屏叠加对比</p></div>' +
      '<div class="page-actions"><button class="btn btn-primary" type="button" id="btn-eq-compare">更新对比曲线</button></div></div>' +
      '<div class="page-guide-bar"><strong>怎么对比？</strong> 勾选上方 2~4 组回测实验，系统会自动按真实交易日历对齐并归一化到 100 起点，方便跨不同初始资金或港美股策略横向比较收益与回撤。</div>' +
      (exps.length === 0
        ? A.emptyState("暂无可对比的回测记录", "请先在「历史回测」运行至少一次回测。", '<button class="btn btn-primary btn-sm" type="button" id="eq-go-bt">前往历史回测</button>')
        : '<div class="card"><div class="card-header"><h2 class="card-title">选择回测实验（最多 4 组同屏对比）</h2></div>' +
          '<div style="display:flex;flex-wrap:wrap;gap:10px;" id="eq-checks">' +
          exps.slice(0, 10).map(function (r, idx) {
            const stratId = r.strategy_id || r.request?.strategy_id || "unknown";
            const syms = r.symbols || r.request?.symbols || [];
            const sDate = r.start_date || r.request?.start_date || "";
            const eDate = r.end_date || r.request?.end_date || "";
            const rangeText = sDate && eDate ? sDate + " ~ " + eDate : "";
            const baseCcy = r.base_currency || r.request?.base_currency || "USD";
            return (
              '<label class="chip-toggle ' + (idx < 2 ? "active" : "") + '"><input type="checkbox" class="eq-chk" value="' + A.esc(r.run_id) + '"' + (idx < 2 ? " checked" : "") + ' style="width:auto;min-height:auto;" />' +
              A.esc(stratId) + " · " + A.esc(syms.join(",")) + (rangeText ? " · " + A.esc(rangeText) : "") + " · " + A.esc(baseCcy) + " (" + A.esc(String(r.run_id || "").slice(-3)) + ")</label>"
            );
          }).join("") +
          "</div></div>" +
          '<div class="card"><div class="card-header"><h2 class="card-title">净值（Base=100 归一化）与水下回撤曲线</h2></div>' +
          '<div class="chart-readout" id="eq-readout"></div><div class="chart-surface"><canvas id="eq-canvas"></canvas></div></div>' +
          '<div class="card"><div class="card-header"><h2 class="card-title">绩效指标横向对比</h2></div><div id="eq-table"></div></div>');

    if (exps.length === 0) {
      const btn = document.getElementById("eq-go-bt");
      if (btn) btn.onclick = function () { window.AQTSNavigate("backtest"); };
      return;
    }

    const palette = ["#007AFF", "#137A3A", "#D97706", "#7C3AED"];
    let activeChart = null;
    let compareSeq = 0;

    function clearCanvas() {
      const canvas = document.getElementById("eq-canvas");
      if (!canvas) return;
      const ctx = canvas.getContext("2d");
      if (ctx) ctx.clearRect(0, 0, canvas.width, canvas.height);
    }

    async function drawSelected() {
      const seq = ++compareSeq;
      el.querySelectorAll("#eq-checks .chip-toggle").forEach(function (lbl) {
        const inp = lbl.querySelector("input");
        lbl.classList.toggle("active", Boolean(inp && inp.checked));
      });
      const checked = Array.from(el.querySelectorAll(".eq-chk:checked")).slice(0, 4).map(function (c) { return c.value; });
      if (!checked.length) {
        if (activeChart) {
          activeChart.destroy();
          activeChart = null;
        }
        clearCanvas();
        const ro = document.getElementById("eq-readout");
        if (ro) ro.innerHTML = "";
        const tbl = document.getElementById("eq-table");
        if (tbl) tbl.innerHTML = A.emptyState("未选择对比实验", "请至少勾选 1 个回测实验以查看净值曲线与绩效对比。");
        A.toast("请至少勾选 1 个回测实验", "warn");
        return;
      }

      try {
        const details = await Promise.all(checked.map(function (id) { return A.api("/api/backtests/" + encodeURIComponent(id)); }));
        if (seq !== compareSeq || !el.isConnected) return;

        if (activeChart) {
          activeChart.destroy();
          activeChart = null;
        }

        const dateSet = new Set();
        details.forEach(function (d) {
          (d.series?.dates || []).forEach(function (dt) {
            if (dt) dateSet.add(dt);
          });
        });
        const allDates = Array.from(dateSet).sort();

        const navSeries = details.map(function (d, i) {
          const sid = d.strategy_id || d.request?.strategy_id || "unknown";
          const dDates = d.series?.dates || [];
          const dNav = d.series?.nav || [];
          const navMap = new Map();
          dDates.forEach(function (dt, idx) {
            const v = A.parseFiniteNumber(dNav[idx]);
            if (v !== null) navMap.set(dt, v);
          });
          const initCap = A.parseFiniteNumber(d.metrics?.initial_capital);
          const firstNav = dNav.map(A.parseFiniteNumber).find(function (v) { return v !== null && v > 0; }) ?? null;
          const navBase = (initCap !== null && initCap > 0) ? initCap : firstNav;
          const alignedNav = allDates.map(function (dt) {
            const v = navMap.get(dt);
            if (v === undefined || navBase === null || navBase <= 0) return null;
            return Number(((100 * v) / navBase).toFixed(4));
          });
          return {
            label: sid + " (" + String(d.run_id || "").slice(-3) + ")",
            values: alignedNav,
            color: palette[i % palette.length],
            width: 2.1,
          };
        });

        const firstBench = details[0]?.series?.benchmark_nav;
        if (Array.isArray(firstBench) && firstBench.length) {
          const bMap = new Map();
          const bDates = details[0].series?.dates || [];
          bDates.forEach(function (dt, idx) {
            const v = A.parseFiniteNumber(firstBench[idx]);
            if (v !== null) bMap.set(dt, v);
          });
          const initCap0 = A.parseFiniteNumber(details[0].metrics?.initial_capital);
          const firstNav0 = (details[0].series?.nav || []).map(A.parseFiniteNumber).find(function (v) { return v !== null && v > 0; }) ?? null;
          const base0 = (initCap0 !== null && initCap0 > 0) ? initCap0 : firstNav0;
          const alignedBench = allDates.map(function (dt) {
            const v = bMap.get(dt);
            if (v === undefined || base0 === null || base0 <= 0) return null;
            return Number(((100 * v) / base0).toFixed(4));
          });
          navSeries.push({ label: "基准", values: alignedBench, color: "#8E8E93", width: 1.4, dashed: true });
        }

        const ddSeries = details.map(function (d, i) {
          const sid = d.strategy_id || d.request?.strategy_id || "unknown";
          const dDates = d.series?.dates || [];
          const dDd = d.series?.drawdown_pct || [];
          const ddMap = new Map();
          dDates.forEach(function (dt, idx) {
            const v = A.parseFiniteNumber(dDd[idx]);
            if (v !== null) ddMap.set(dt, v);
          });
          const alignedDd = allDates.map(function (dt) {
            const v = ddMap.get(dt);
            return v === undefined ? null : v;
          });
          return { label: sid + " 回撤", values: alignedDd, color: palette[i % palette.length] };
        });

        activeChart = window.AQTSCharts.createEquityView({
          canvas: document.getElementById("eq-canvas"),
          readoutEl: document.getElementById("eq-readout"),
          dates: allDates,
          series: navSeries,
          drawdowns: ddSeries,
          height: 360,
        });
        A.registerCleanup(activeChart.destroy);

        document.getElementById("eq-table").innerHTML =
          '<div class="table-wrap"><table class="data-table"><thead><tr><th>Run ID</th><th>策略</th><th>标的</th><th>回测区间</th><th>币种 / FX</th><th>来源</th><th class="num">最终净值</th><th class="num">累计收益</th><th class="num">最大回撤</th><th class="num">夏普比率</th><th class="num">总交易成本</th><th>报告导出</th></tr></thead><tbody>' +
          details.map(function (d) {
            const m = d.metrics || {};
            const rf = A.formatSignedPct(m.cumulative_return_pct);
            const df = A.formatSignedPct(m.max_drawdown_pct);
            const sid = d.strategy_id || d.request?.strategy_id || "unknown";
            const syms = d.symbols || d.request?.symbols || [];
            const sDate = d.start_date || d.request?.start_date || (d.series?.dates?.[0] || "");
            const eDate = d.end_date || d.request?.end_date || (d.series?.dates?.at(-1) || "");
            const dateRange = sDate && eDate ? sDate + " ~ " + eDate : (sDate || eDate || "N/A");
            const baseCcy = d.base_currency || d.request?.base_currency || "USD";
            const fxSource = d.fx_source || "N/A";
            return (
              "<tr><td><code>" + A.esc(d.run_id) + "</code></td><td><strong>" + A.esc(sid) + "</strong></td>" +
              "<td>" + A.esc(syms.join(", ")) + "</td>" +
              "<td>" + A.esc(dateRange) + "</td>" +
              "<td><code>" + A.esc(baseCcy) + "</code> · " + A.esc(fxSource) + "</td>" +
              "<td>" + A.originPill(d.origin_tag) + "</td>" +
              '<td class="num">' + A.formatMoney(m.final_nav, baseCcy) + "</td>" +
              '<td class="num ' + rf.cls + '">' + rf.text + "</td>" +
              '<td class="num ' + df.cls + '">' + df.text + "</td>" +
              '<td class="num">' + A.formatNum(m.sharpe_ratio) + "</td>" +
              '<td class="num">' + A.formatMoney(m.total_trading_cost, baseCcy) + "</td>" +
              '<td><a class="btn btn-ghost btn-sm" href="/api/reports/' + A.esc(d.run_id) + '/export?fmt=html" target="_blank">HTML</a>' +
              '<a class="btn btn-ghost btn-sm" href="/api/reports/' + A.esc(d.run_id) + '/export?fmt=csv" target="_blank">CSV</a></td></tr>'
            );
          }).join("") +
          "</tbody></table></div>";
      } catch (e) {
        if (seq !== compareSeq || !el.isConnected) return;
        const tbl = document.getElementById("eq-table");
        if (tbl) tbl.innerHTML = A.errorState(e);
      }
    }

    document.getElementById("btn-eq-compare").onclick = drawSelected;
    el.querySelectorAll(".eq-chk").forEach(function (c) { c.onchange = drawSelected; });
    await drawSelected();
  };

  window.AQTSPages.trades = async function renderTrades(el) {
    const exps = await A.api("/api/experiments");
    if (!el.isConnected) return;
    A.state.experiments = exps;
    if (exps.length === 0) {
      el.innerHTML =
        '<div class="page-header"><div class="page-title-group"><h1 class="page-title">交易复盘与订单账本</h1></div></div>' +
        A.emptyState("暂无交易记录", "请先运行一次历史回测生成确定性成交明细。", '<button class="btn btn-primary btn-sm" type="button" id="tr-go-bt">前往历史回测</button>');
      document.getElementById("tr-go-bt").onclick = function () { window.AQTSNavigate("backtest"); };
      return;
    }

    const defaultRun = A.state.inspectRunId && exps.some(function (e) { return e.run_id === A.state.inspectRunId; })
      ? A.state.inspectRunId : exps[0].run_id;

    el.innerHTML =
      '<div class="page-header"><div class="page-title-group"><h1 class="page-title">交易复盘与订单账本</h1><p class="page-subtitle">严格区分全部订单记录与实际成交笔数（含状态与来源标签）</p></div>' +
      '<div class="page-actions">' +
        '<select id="tr-run-select" aria-label="选择回测实验" style="min-width:260px;">' +
          exps.map(function (e) {
            const sid = e.strategy_id || e.request?.strategy_id || "unknown";
            const syms = e.symbols || e.request?.symbols || [];
            return '<option value="' + A.esc(e.run_id) + '"' + (e.run_id === defaultRun ? " selected" : "") + ">" + A.esc(e.run_id) + " · " + A.esc(sid) + " (" + A.esc(syms.join(",")) + ")</option>";
          }).join("") +
        "</select>" +
        '<button class="btn btn-secondary" type="button" id="btn-tr-csv" disabled>' + I.icon("download", 15) + "导出 CSV</button>" +
      "</div></div>" +
      '<div class="page-guide-bar"><strong>复盘核查要点：</strong> 确认每笔交易都是「信号日 (T) 收盘触发 → 次一交易日 (T+1) 开盘成交」，并查看佣金、印花税与滑点成本是否吞噬了收益。</div>' +
      '<div id="tr-body">' + A.loadingState("正在加载订单账本...") + "</div>";

    let currentDetail = null;
    let runSeq = 0;
    let selectedRunId = defaultRun;
    const csvBtn = document.getElementById("btn-tr-csv");
    const selectEl = document.getElementById("tr-run-select");

    async function loadRun(runId) {
      const seq = ++runSeq;
      selectedRunId = runId;
      currentDetail = null;
      if (csvBtn) csvBtn.disabled = true;
      const box = document.getElementById("tr-body");
      if (box) box.innerHTML = A.loadingState("正在加载订单账本...");

      try {
        const detail = await A.api("/api/backtests/" + encodeURIComponent(runId));
        if (seq !== runSeq || runId !== selectedRunId || !el.isConnected) return;
        currentDetail = detail;
        if (csvBtn) csvBtn.disabled = false;

        const orders = detail.orders || [];
        const filled = orders.filter(function (o) { return o.status === "FILLED"; });
        const skipped = orders.length - filled.length;
        const cur = detail.base_currency || detail.request?.base_currency || "USD";
        const fxSource = detail.fx_source || "N/A";

        box.innerHTML =
          A.syntheticBanner(detail.origin_tag, "交易复盘") +
          '<div class="kpi-grid">' +
            '<div class="metric-card"><div class="metric-label"><span>订单记录总数</span></div><div class="metric-value sm">' + orders.length + "</div></div>" +
            '<div class="metric-card"><div class="metric-label"><span>实际成交笔数 (FILLED)</span></div><div class="metric-value sm fin-up">' + filled.length + "</div></div>" +
            '<div class="metric-card"><div class="metric-label"><span>跳过 / 未成交记录</span></div><div class="metric-value sm">' + skipped + "</div></div>" +
            '<div class="metric-card"><div class="metric-label"><span>总显性交易成本</span></div><div class="metric-value sm">' + A.formatMoney(detail.metrics?.total_trading_cost, cur) + '</div><div class="metric-meta">基准币种 ' + A.esc(cur) + " · FX: " + A.esc(fxSource) + "</div></div>" +
          "</div>" +
          '<div class="card"><div class="card-header"><h2 class="card-title">完整订单流水（共 ' + orders.length + " 条）</h2>" + A.originPill(detail.origin_tag) + "</div>" +
          (orders.length === 0
            ? A.emptyState("本次回测无订单产生", "策略在该时间区间内未触发有效买卖信号。")
            : '<div class="table-wrap"><table class="data-table"><thead><tr><th>订单 ID</th><th>标的</th><th>方向</th><th>状态</th><th>来源</th><th>信号日 (T)</th><th>成交日 (T+1)</th><th class="num">数量</th><th class="num">成交价</th><th class="num">总成本</th></tr></thead><tbody>' +
              orders.map(function (o) {
                const stCls = o.status === "FILLED" ? "status-ok" : "status-neutral";
                const sideCls = o.side === "BUY" ? "fin-up" : "fin-down";
                const ordCur = o.currency || A.inferCurrency(o.symbol);
                const qtyText = A.parseFiniteNumber(o.quantity) !== null ? A.esc(o.quantity) : "N/A";
                const pxText = o.fill_price != null && A.parseFiniteNumber(o.fill_price) !== null ? A.formatMoney(o.fill_price, ordCur) : "-";
                return (
                  "<tr><td><code>" + A.esc(o.order_id) + "</code></td><td><strong>" + A.esc(o.symbol) + "</strong></td>" +
                  '<td class="' + sideCls + '"><strong>' + A.esc(o.side) + "</strong></td>" +
                  '<td><span class="status-pill ' + stCls + '">' + A.esc(o.status) + "</span></td>" +
                  "<td>" + A.originPill(detail.origin_tag) + "</td>" +
                  "<td>" + A.esc(o.signal_date) + "</td><td>" + A.esc(o.fill_date || "-") + "</td>" +
                  '<td class="num">' + qtyText + "</td>" +
                  '<td class="num">' + pxText + "</td>" +
                  '<td class="num">' + A.formatMoney(o.all_in_cost, ordCur) + "</td></tr>"
                );
              }).join("") +
              "</tbody></table></div>") +
          "</div>";
      } catch (e) {
        if (seq !== runSeq || runId !== selectedRunId || !el.isConnected) return;
        currentDetail = null;
        if (csvBtn) csvBtn.disabled = true;
        if (box) box.innerHTML = A.errorState(e);
      }
    }

    selectEl.onchange = function (ev) {
      selectedRunId = ev.target.value;
      loadRun(selectedRunId);
    };
    csvBtn.onclick = function () {
      if (!currentDetail || currentDetail.run_id !== selectedRunId) {
        A.toast("订单账本尚未加载完成，请稍候", "warn");
        return;
      }
      const rows = [["order_id", "symbol", "side", "status", "origin_tag", "signal_date", "fill_date", "quantity", "fill_price", "all_in_cost"]];
      (currentDetail.orders || []).forEach(function (o) {
        rows.push([
          o.order_id,
          o.symbol,
          o.side,
          o.status,
          currentDetail.origin_tag,
          o.signal_date,
          o.fill_date ?? "",
          o.quantity ?? "",
          o.fill_price ?? "",
          o.all_in_cost ?? "",
        ]);
      });
      const csv = rows.map(function (r) { return r.map(function (x) { return '"' + String(x ?? "").replace(/"/g, '""') + '"'; }).join(","); }).join("\n");
      const blob = new Blob([csv], { type: "text/csv;charset=utf-8;" });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = "aqts_trades_" + currentDetail.run_id + ".csv";
      a.click();
      setTimeout(function () { URL.revokeObjectURL(url); }, 1000);
      A.toast("已导出订单账本 CSV", "ok");
    };

    await loadRun(defaultRun);
  };
})();
