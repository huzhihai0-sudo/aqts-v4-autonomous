/* AQTS Pages: Financial Data Center, Historical Backtest Workbench, Strategy Research & Optimization */
window.AQTSPages = window.AQTSPages || {};

(function () {
  "use strict";
  const A = window.AQTS;
  const I = window.AQTSIcons;

  window.AQTSPages.data_lake = async function renderDataLake(el) {
    const [lake, qa] = await Promise.all([
      A.api("/api/data/lake/symbols"),
      A.api("/api/data-quality?symbol=" + encodeURIComponent(A.state.selectedSymbol)),
    ]);
    if (!el.isConnected) return;
    const sampleCsv = "date,open,high,low,close,volume\n2026-01-02,150.0,152.5,149.0,151.8,1200000\n2026-01-05,152.0,154.0,151.2,153.6,1350000\n2026-01-06,153.5,155.0,152.0,152.4,1100000";

    el.innerHTML =
      '<div class="page-header"><div class="page-title-group"><h1 class="page-title">金融数据中心</h1><p class="page-subtitle">Parquet 不可变数据湖 · DuckDB 质量检视 · CSV/JSON/Parquet 三格式导入</p></div></div>' +
      '<div class="kpi-grid">' +
        '<div class="metric-card"><div class="metric-label"><span>数据湖完整性</span></div><div class="metric-value sm ' + (lake.integrity_ok ? "fin-up" : "fin-down") + '">' + (lake.integrity_ok ? "校验通过" : "发现异常") + '</div><div class="metric-meta">已校验 ' + A.esc(lake.verified_files) + " 个 Parquet 文件</div></div>" +
        '<div class="metric-card"><div class="metric-label"><span>已入库本地标的</span></div><div class="metric-value sm">' + lake.symbols.length + "</div></div>" +
        '<div class="metric-card"><div class="metric-label"><span>当前抽检质量分</span></div><div class="metric-value sm">' + A.esc(qa.quality_score ?? "N/A") + '</div><div class="metric-meta">' + A.esc(qa.symbol) + " · 洁净 " + A.esc(qa.clean_records) + " / 隔离 " + A.esc(qa.quarantined_records) + "</div></div>" +
      "</div>" +
      '<div class="card">' +
        '<div class="card-header"><div><h2 class="card-title">本地行情导入（Dry Run 预览与正式入库）</h2><p class="card-subtitle">支持直接选择本地 .csv / .json / .parquet 文件或粘贴文本内容</p></div></div>' +
        '<div class="form-grid" style="margin-bottom:12px;">' +
          '<div class="field"><label for="imp-symbol">标的代码</label><input id="imp-symbol" type="text" value="LOCAL_DEMO.US" /></div>' +
          '<div class="field"><label for="imp-market">市场</label><select id="imp-market"><option value="US">美股 US</option><option value="HK">港股 HK</option></select></div>' +
          '<div class="field"><label for="imp-fmt">文件格式</label><select id="imp-fmt"><option value="csv">CSV</option><option value="json">JSON</option><option value="parquet">Parquet (Base64)</option></select></div>' +
          '<div class="field"><label for="imp-origin">数据来源标签</label><select id="imp-origin"><option value="SYNTHETIC">SYNTHETIC (合成示例)</option><option value="HISTORICAL_SAMPLE">HISTORICAL_SAMPLE (历史样本)</option><option value="PUBLIC_DATA">PUBLIC_DATA (公开行情)</option><option value="LICENSED_DATA">LICENSED_DATA (获许可行情)</option></select></div>' +
          '<div class="field"><label for="imp-ver">数据版本</label><input id="imp-ver" type="text" value="local-import-v1" /></div>' +
        "</div>" +
        '<div class="field" style="margin-bottom:12px;">' +
          '<label for="imp-file">选择本地文件（自动识别扩展名）</label>' +
          '<input type="file" id="imp-file" accept=".csv,.json,.parquet,.txt" />' +
        "</div>" +
        '<div class="field" style="margin-bottom:12px;">' +
          '<label for="imp-content">行情内容预览 / 编辑</label>' +
          '<textarea id="imp-content" rows="5">' + sampleCsv + "</textarea>" +
        "</div>" +
        '<div style="display:flex;gap:8px;flex-wrap:wrap;">' +
          '<button class="btn btn-secondary" type="button" id="btn-imp-preview">质量检查与预览 (Dry Run)</button>' +
          '<button class="btn btn-primary" type="button" id="btn-imp-commit">正式导入 Parquet 数据湖</button>' +
        "</div>" +
        '<div id="imp-result" style="margin-top:12px;"></div>' +
      "</div>" +
      '<div class="card">' +
        '<div class="card-header" style="gap:8px;flex-wrap:wrap;">' +
          '<div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">' +
            '<h2 class="card-title">Parquet 数据湖资产目录</h2>' +
            '<span class="status-pill status-info" id="lake-sym-count">共 ' + lake.symbols.length + " 项</span>" +
          "</div>" +
          '<div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">' +
            '<input id="lake-sym-search" type="search" placeholder="筛选标的 / 版本 / 来源..." aria-label="筛选数据湖标的" style="width:200px;min-width:140px;" />' +
            '<select id="lake-mkt-filter" aria-label="按市场筛选" style="width:auto;min-width:100px;">' +
              '<option value="ALL">全部市场</option><option value="US">美股 US</option><option value="HK">港股 HK</option>' +
            "</select>" +
          "</div>" +
        "</div>" +
        (lake.symbols.length === 0
          ? A.emptyState("数据湖暂无已导入标的", "在上方完成 Dry Run 检查后点击「正式导入」，即可写入本地 Parquet 数据湖并直接用于回测。")
          : '<div class="table-wrap"><table class="data-table" id="lake-symbols-table" data-no-paginate="1"><thead><tr><th>标的</th><th>市场</th><th class="num">记录数</th><th>日期覆盖</th><th>最近入库 (UTC)</th><th>数据版本</th><th>来源标签</th></tr></thead><tbody id="lake-symbols-tbody">' +
            "</tbody></table></div>") +
      "</div>";

    function renderLakeTable() {
      const tbody = document.getElementById("lake-symbols-tbody");
      const countEl = document.getElementById("lake-sym-count");
      if (!tbody) return;
      const qText = String(document.getElementById("lake-sym-search")?.value || "").trim().toLowerCase();
      const mktFilter = String(document.getElementById("lake-mkt-filter")?.value || "ALL");
      const filtered = lake.symbols.filter(function (s) {
        if (mktFilter !== "ALL" && s.market !== mktFilter) return false;
        if (!qText) return true;
        return (
          String(s.symbol || "").toLowerCase().includes(qText) ||
          String(s.provider || "").toLowerCase().includes(qText) ||
          String(s.data_version || "").toLowerCase().includes(qText) ||
          String(s.origin_tag || "").toLowerCase().includes(qText)
        );
      });
      if (countEl) {
        countEl.textContent = filtered.length === lake.symbols.length
          ? "共 " + lake.symbols.length + " 项"
          : "显示 " + filtered.length + " / " + lake.symbols.length + " 项";
      }
      tbody.innerHTML = filtered.map(function (s) {
        return (
          "<tr><td><strong>" + A.esc(s.symbol) + "</strong></td><td>" + A.esc(s.market) + "</td>" +
          '<td class="num">' + s.row_count + "</td><td>" + A.esc(s.start_date) + " ~ " + A.esc(s.end_date) + "</td><td>" + A.esc(s.last_ingested_at_utc?.slice(0,19).replace("T"," ") || "暂无记录") + "</td>" +
          "<td><code>" + A.esc(s.data_version) + "</code></td><td>" + A.originPill(s.origin_tag) + "</td></tr>"
        );
      }).join("");
    }
    renderLakeTable();
    document.getElementById("lake-sym-search")?.addEventListener("input", renderLakeTable);
    document.getElementById("lake-mkt-filter")?.addEventListener("change", renderLakeTable);

    document.getElementById("imp-file").addEventListener("change", function (ev) {
      const f = ev.target.files[0];
      if (!f) return;
      const reader = new FileReader();
      const format = f.name.split(".").pop().toLowerCase();
      const binary = format === "parquet";
      if (["csv", "json", "parquet"].includes(format)) document.getElementById("imp-fmt").value = format;
      reader.onload = function () {
        const value = String(reader.result || "");
        document.getElementById("imp-content").value = binary ? value.slice(value.indexOf(",") + 1) : value;
      };
      if (binary) reader.readAsDataURL(f);
      else reader.readAsText(f);
    });

    let importInFlight = false;
    async function doImport(dryRun) {
      if (importInFlight) return;
      const box = document.getElementById("imp-result");
      const previewBtn = document.getElementById("btn-imp-preview");
      const commitBtn = document.getElementById("btn-imp-commit");
      importInFlight = true;
      if (previewBtn) previewBtn.disabled = true;
      if (commitBtn) commitBtn.disabled = true;
      A.setTaskStatus(dryRun ? "质量检查中..." : "导入数据中...", "info");
      try {
        const res = await A.api("/api/data/import", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            symbol: document.getElementById("imp-symbol").value,
            market: document.getElementById("imp-market").value,
            format: document.getElementById("imp-fmt").value,
            data_version: document.getElementById("imp-ver").value,
            content: document.getElementById("imp-content").value,
            origin_tag: document.getElementById("imp-origin").value,
            dry_run: dryRun,
          }),
        });
        if (!el.isConnected) return;
        box.innerHTML =
          '<div class="disclosure-banner disclosure-ok"><div><strong>' + (dryRun ? "Dry Run 预览通过" : "正式入库成功") +
          "</strong>：洁净记录 " + A.esc(res.clean_records) + " 条 · 隔离 " + A.esc(res.quarantined_records) +
          " 条 · 解析错误 " + A.esc((res.parse_errors || []).length) + " 条 · 质量分 " + A.esc(res.quality_score ?? "N/A") +
          " · 写入 Parquet 文件 " + A.esc(res.written_parquet_files) + " 个。</div></div>";
        A.setTaskStatus("IDLE", "ok");
        if (!dryRun && res.written_parquet_files > 0) {
          A.toast("已导入 " + res.symbol + " (" + res.clean_records + " 条)", "ok");
          await A.bootstrap();
          if (!el.isConnected) return;
          await window.AQTSPages.data_lake(el);
          const refreshedBox = document.getElementById("imp-result");
          if (refreshedBox) {
            refreshedBox.innerHTML = '<div class="disclosure-banner disclosure-ok"><div>已入库 <strong>' + A.esc(res.symbol) + "</strong>（" + A.esc(res.clean_records) + " 条，来源 " + A.esc(res.origin_tag) + "）。</div></div>";
          }
        }
      } catch (e) {
        if (!el.isConnected) return;
        A.setTaskStatus("ERROR", "danger");
        if (box) box.innerHTML = A.errorState(e);
      } finally {
        importInFlight = false;
        const pBtn = document.getElementById("btn-imp-preview");
        const cBtn = document.getElementById("btn-imp-commit");
        if (pBtn) pBtn.disabled = false;
        if (cBtn) cBtn.disabled = false;
      }
    }

    document.getElementById("btn-imp-preview").onclick = function () { doImport(true); };
    document.getElementById("btn-imp-commit").onclick = function () { doImport(false); };
  };

  window.AQTSPages.backtest = async function renderBacktest(el) {
    if (A.refreshCustomStrategies) await A.refreshCustomStrategies();
    if (!el.isConnected) return;
    const customList = A.state.customStrategies || [];
    const customOpts = customList.length
      ? '<optgroup label="我的自定义策略 (DSL)">' +
        customList.map(function (c) {
          return '<option value="' + A.esc(c.full_strategy_id) + '">' + A.esc(c.full_strategy_id) + " · " + A.esc(c.name) + " (v" + A.esc(c.current_version) + ")</option>";
        }).join("") +
        "</optgroup>"
      : "";
    const builtinOpts =
      '<optgroup label="内置研究策略 (' + A.state.strategies.length + ' 个)">' +
      A.state.strategies.map(function (s) {
        return '<option value="' + A.esc(s.strategy_id) + '">' + A.esc(s.strategy_id) + " · " + A.esc(s.name) + "</option>";
      }).join("") +
      "</optgroup>";

    el.innerHTML =
      '<div class="page-header"><div class="page-title-group"><h1 class="page-title">历史回测工作台</h1><p class="page-subtitle">事件驱动 Decimal 状态机 · 严格 T 日信号 → T+1 开盘成交防前视偏差</p></div></div>' +
      '<div class="page-guide-bar"><strong>回测 3 步：</strong> 1. 输入或保留默认股票（支持多只逗号分隔如 <code>NVDA.US,TSLA.US</code>）→ 2. 选择自定义 DSL 或内置策略 → 3. 点「运行确定性回测」，重点看最大回撤、夏普比率与交易成本。</div>' +
      '<div class="workbench-split">' +
        '<aside class="panel" aria-label="回测参数配置">' +
          '<h2 class="card-title" style="margin-bottom:14px;">回测参数配置</h2>' +
          '<div style="display:flex;flex-direction:column;gap:12px;">' +
            '<div class="field"><label for="bt-syms">标的列表（逗号分隔）</label><input id="bt-syms" type="text" value="' + A.esc(A.state.selectedSymbol) + '" /></div>' +
            '<div class="field"><label for="bt-strat">策略选择（含自定义策略）</label><select id="bt-strat">' +
              customOpts + builtinOpts +
            "</select></div>" +
            '<div class="field"><label for="bt-params">策略参数 / DSL 覆盖 (JSON)</label><input id="bt-params" type="text" value=\'{"fast":5,"slow":15}\' /></div>' +
            '<div class="field"><label for="bt-cash">初始资金</label><input id="bt-cash" type="text" value="100000.00" /></div>' +
            '<div class="field"><label for="bt-cost">交易成本模型</label><select id="bt-cost"><option value="BASE">BASE (标准成本)</option><option value="ZERO">ZERO (零摩擦对照)</option><option value="STRESS_2X">STRESS_2X (2倍压力测试)</option></select></div>' +
            '<div class="form-grid">' +
              '<div class="field"><label for="bt-start">开始日期</label><input id="bt-start" type="date" value="' + A.esc(A.state.startDate) + '" /></div>' +
              '<div class="field"><label for="bt-end">结束日期</label><input id="bt-end" type="date" value="' + A.esc(A.state.endDate) + '" /></div>' +
            "</div>" +
            '<div class="field"><label for="bt-cap">单标的仓位上限（0–1）</label><input id="bt-cap" type="number" value="0.95" min="0.01" max="1" step="0.01"></div>' +
            '<div class="field"><label for="bt-benchmark">基准（限所选标的）</label><input id="bt-benchmark" placeholder="默认使用首个标的"></div>' +
            '<button class="btn btn-primary" type="button" id="btn-run-bt" style="width:100%;margin-top:4px;">' + I.icon("backtest", 16) + "运行确定性回测</button>" +
            '<p class="muted" style="margin:0;font-size:12px;">所有指标均直接来自后端回测 API；后端未返回的指标明确标注 N/A。</p>' +
          "</div>" +
        "</aside>" +
        '<section id="bt-output" aria-live="polite">' +
          A.emptyState("准备运行确定性回测", "在左侧确认标的、策略与交易成本模型后点击「运行确定性回测」，系统将展示净值、回撤、月度热力图、K线成交点与订单账本。") +
        "</section>" +
      "</div>";

    const strategy=el.querySelector("#bt-strat");
    const wantedStrat = A.state.selectedStrategy || "sma_crossover";
    const baseStrat = wantedStrat.includes("@v") ? wantedStrat.split("@v")[0] : wantedStrat;
    if (wantedStrat.includes("@v") && !Array.from(strategy.options).some(o => o.value === wantedStrat)) {
      const opt = document.createElement("option");
      opt.value = wantedStrat;
      opt.textContent = wantedStrat + " (指定历史版本)";
      strategy.prepend(opt);
    }
    strategy.value = Array.from(strategy.options).some(o => o.value === wantedStrat) ? wantedStrat : (Array.from(strategy.options).some(o => o.value === baseStrat) ? baseStrat : "sma_crossover");
    strategy.onchange=()=>{
      A.state.selectedStrategy=strategy.value;
      if (strategy.value.startsWith("custom:")) {
        const cid = strategy.value.slice(7).split("@v")[0];
        const found = (A.state.customStrategies || []).find(c => c.strategy_id === cid);
        const sp = found?.spec || {};
        el.querySelector("#bt-params").value = JSON.stringify({
          position_weight: sp.position_weight || "0.95",
          take_profit_pct: sp.take_profit_pct ?? null,
          stop_loss_pct: sp.stop_loss_pct ?? null,
        });
        if (sp.position_weight) el.querySelector("#bt-cap").value = sp.position_weight;
      } else {
        el.querySelector("#bt-params").value=JSON.stringify(A.state.strategies.find(s=>s.strategy_id===strategy.value)?.params||{});
      }
    };
    strategy.onchange();

    let btSeq = 0;

    document.getElementById("btn-run-bt").onclick = async function () {
      const seq = ++btSeq;
      const out = document.getElementById("bt-output");
      const btn = document.getElementById("btn-run-bt");
      btn.disabled = true;
      A.setTaskStatus("回测运行中...", "info");
      out.innerHTML = A.loadingState("正在执行事件驱动回测（无伪造进度百分比）...");
      try {
        const syms = document.getElementById("bt-syms").value.split(",").map(function (s) { return s.trim(); }).filter(Boolean);
        const params = JSON.parse(document.getElementById("bt-params").value || "{}");
        const cap=el.querySelector("#bt-cap").value, benchmark=el.querySelector("#bt-benchmark").value.trim().toUpperCase();
        const capNum = A.parseFiniteNumber(cap);
        if(capNum===null||capNum<=0||capNum>1)throw new Error("仓位上限须大于 0 且不超过 1。");
        if(benchmark && !syms.some(v=>v.toUpperCase()===benchmark))throw new Error("基准须包含在所选标的中。");
        const res = await A.api("/api/backtests/run", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            symbols: syms, max_position_weight:cap, benchmark_symbol:benchmark||null,
            strategy_id: document.getElementById("bt-strat").value,
            params: params,
            initial_cash: document.getElementById("bt-cash").value,
            cost_mode: document.getElementById("bt-cost").value,
            start_date: document.getElementById("bt-start").value,
            end_date: document.getElementById("bt-end").value,
          }),
        });
        if (seq !== btSeq || !el.isConnected) return;
        await showResult(res, out, seq);
        if (seq !== btSeq || !el.isConnected) return;
        A.setTaskStatus("IDLE", "ok");
        A.toast("回测完成：" + res.run_id, "ok");
      } catch (e) {
        if (seq !== btSeq || !el.isConnected) return;
        A.setTaskStatus("ERROR", "danger");
        out.innerHTML = A.errorState(e);
      } finally {
        btn.disabled = false;
      }
    };
    if(A.state.openRun){
      const id=A.state.openRun;A.state.openRun=null;
      const seq = ++btSeq;
      const res=await A.api("/api/backtests/"+encodeURIComponent(id));
      if(seq === btSeq && el.isConnected)await showResult(res,el.querySelector("#bt-output"), seq);
    }
    async function showResult(res, out, seq){
      const syms = res.symbols || res.request?.symbols || [];
        A.state.lastBacktest = res;
        const m = res.metrics || {};
        const cur = res.base_currency || res.request?.base_currency || "USD";
        const fxSource = res.fx_source || "—";
        const retFmt = A.formatSignedPct(m.cumulative_return_pct);
        const ddFmt = A.formatSignedPct(m.max_drawdown_pct);
        const exFmt = A.formatSignedPct(m.excess_return_pct);
        const annRetNum = A.parseFiniteNumber(m.annualized_return_pct);
        const annRetText = annRetNum === null ? "—" : A.formatNum(annRetNum) + "%";
        const winRateNum = A.parseFiniteNumber(m.win_rate_pct);
        const winRateText = winRateNum === null ? "—" : A.formatNum(winRateNum) + "%";
        const closedTradesNum = A.parseFiniteNumber(m.closed_trades_count);
        const closedTradesText = closedTradesNum !== null ? A.esc(closedTradesNum) : "—";
        const filledCount = (res.orders || []).filter(function (o) { return o.status === "FILLED" || o.status === "PARTIALLY_FILLED"; }).length;
        const rejectedLotCount = (res.orders || []).filter(function (o) { return o.status === "REJECTED_LOT"; }).length;
        const sampleBanner = filledCount === 0
          ? '<div class="banner banner-warn"><strong>无效回测（0 笔成交）：</strong>本次回测没有任何成交记录' +
            (rejectedLotCount > 0 ? "（其中 " + rejectedLotCount + " 笔买入因资金不足 1 手被港股整手规则拦截）" : "") +
            "，累计收益、超额收益与最大回撤均显示为「—」，不给出结论。</div>"
          : (closedTradesNum !== null && closedTradesNum < 30
            ? '<div class="banner banner-warn"><strong>样本不足提示：</strong>本次回测平仓仅 ' + closedTradesNum + " 笔（低于 30 笔），统计结果不可靠，仅供参考。</div>"
            : "");
        const months=await A.api("/api/backtests/"+encodeURIComponent(res.run_id)+"/months");
        if((seq !== undefined && seq !== btSeq) || !out.isConnected)return;
        const monthly=months.map(x=>({month:x.month,pct:x.return_pct}));

        out.innerHTML =
          A.syntheticBanner(res.origin_tag, "历史回测结果") +
          sampleBanner +
          '<div class="kpi-grid">' +
            '<div class="metric-card"><div class="metric-label"><span>最终净值</span>' + A.originPill(res.origin_tag) + '</div><div class="metric-value sm">' + A.formatMoney(m.final_nav, cur) + '</div><div class="metric-meta">基准币种 ' + A.esc(cur) + " · FX: " + A.esc(fxSource) + "</div></div>" +
            '<div class="metric-card"><div class="metric-label"><span>累计收益</span></div><div class="metric-value sm ' + retFmt.cls + '">' + retFmt.text + '</div><div class="metric-meta">年化：' + A.esc(annRetText) + " · 超额：" + exFmt.text + "</div></div>" +
            '<div class="metric-card"><div class="metric-label"><span>最大回撤</span></div><div class="metric-value sm ' + ddFmt.cls + '">' + ddFmt.text + "</div></div>" +
            '<div class="metric-card"><div class="metric-label"><span>夏普 / 索提诺</span></div><div class="metric-value sm">' + A.formatNum(m.sharpe_ratio) + '</div><div class="metric-meta">Sortino: ' + A.formatNum(m.sortino_ratio) + "</div></div>" +
            '<div class="metric-card"><div class="metric-label"><span>总交易成本</span></div><div class="metric-value sm">' + A.formatMoney(m.total_trading_cost, cur) + '</div><div class="metric-meta">成交 ' + filledCount + " 笔 / 总记录 " + res.orders.length + (rejectedLotCount > 0 ? " / 不足1手 " + rejectedLotCount : "") + "</div></div>" +
          '<div class="metric-card"><div class="metric-label">胜率 / 平仓次数</div><div class="metric-value sm">'+A.esc(winRateText)+' / '+closedTradesText+'</div></div>' +
          (function () {
            const imp = res.impact_cost_summary || {};
            const bpsTxt = imp.available ? (A.esc(String(imp.estimated_impact_bps)) + " bps") : "—";
            const reasonTxt = imp.reason
              ? (imp.available ? A.esc(imp.reason) : ("原因：" + A.esc(imp.reason)))
              : "原因：成交量数据缺失或存在 0 成交量交易日，无法计算 ADV 市场冲击成本（不填默认值）";
            return '<div class="metric-card"><div class="metric-label"><span>估算市场冲击成本</span></div><div class="metric-value sm" title="' + reasonTxt + '">' + bpsTxt + '</div><div class="metric-meta">' + reasonTxt + "</div></div>";
          })() +
          "</div>" +
          (res.regime_breakdown ? (function () {
            const labels = { BULL: "牛市 (>+3%/20日)", BEAR: "熊市 (<-3%/20日)", SIDEWAYS: "震荡市 ([-3%,+3%])" };
            const rows = ["BULL", "BEAR", "SIDEWAYS"].map(function (k) {
              const r = res.regime_breakdown[k] || {};
              const retT = (r.cumulative_return_pct && r.cumulative_return_pct !== "—") ? (A.esc(String(r.cumulative_return_pct)) + "%") : "—";
              const shT = (r.annualized_sharpe && r.annualized_sharpe !== "—") ? A.esc(String(r.annualized_sharpe)) : "—";
              const ddT = (r.max_drawdown_pct && r.max_drawdown_pct !== "—") ? (A.esc(String(r.max_drawdown_pct)) + "%") : "—";
              return "<tr><td>" + A.esc(labels[k]) + '</td><td class="num">' + A.esc(String(r.days != null ? r.days : 0)) + '</td><td class="num">' + retT + '</td><td class="num">' + shT + '</td><td class="num">' + ddT + "</td></tr>";
            }).join("");
            return '<div class="card"><div class="card-header"><h2 class="card-title">分市场状态表现（严格历史 20 日滚动基准）</h2></div><table class="data-table"><thead><tr><th>市场状态</th><th class="num">天数</th><th class="num">累计收益</th><th class="num">年化夏普</th><th class="num">最大回撤</th></tr></thead><tbody>' + rows + "</tbody></table></div>";
          })() : "") +
          '<div class="card">'  +
            '<div class="card-header"><div><h2 class="card-title">净值曲线与水下回撤 (' + A.esc(res.run_id) + ")</h2></div>" +
              '<div style="display:flex;gap:6px;flex-wrap:wrap;">' +
                '<a class="btn btn-secondary btn-sm" href="/api/reports/' + A.esc(res.run_id) + '/export?fmt=html" target="_blank">HTML</a>' +
                '<a class="btn btn-secondary btn-sm" href="/api/reports/' + A.esc(res.run_id) + '/export?fmt=md" target="_blank">MD</a>' +
                '<a class="btn btn-secondary btn-sm" href="/api/reports/' + A.esc(res.run_id) + '/export?fmt=csv" target="_blank">CSV</a>' +
                '<a class="btn btn-secondary btn-sm" href="/api/reports/' + A.esc(res.run_id) + '/export?fmt=json" target="_blank">JSON</a>' +
              "</div></div>" +
            '<div class="chart-readout" id="bt-eq-readout"></div><div class="chart-surface"><canvas id="bt-eq-canvas"></canvas></div>' +
          "</div>" +
          '<div class="card"><div class="card-header"><h2 class="card-title">主标的 K 线与买卖成交点</h2></div>' +
            '<div class="chart-readout" id="bt-kl-readout"></div><div class="chart-surface"><canvas id="bt-kl-canvas"></canvas></div>' +
          "</div>" +
          (monthly.length ? '<div class="card"><div class="card-header"><h2 class="card-title">月度区间收益（首尾月按实际覆盖天数）</h2></div><div class="heatmap-grid">' +
            monthly.map(function (item) {
              const pf = A.formatSignedPct(item.pct);
              const pctNum = A.parseFiniteNumber(item.pct);
              const bg = pctNum !== null && pctNum > 0 ? "var(--color-up-bg)" : pctNum !== null && pctNum < 0 ? "var(--color-down-bg)" : "var(--bg-surface-secondary)";
              return '<div class="heatmap-cell" style="background:' + bg + ';"><span class="heatmap-month">' + A.esc(item.month) + '</span><span class="heatmap-val ' + pf.cls + '">' + pf.text + "</span></div>";
            }).join("") + "</div></div>" : "") +
          '<div class="card"><div class="card-header"><h2 class="card-title">订单记录（共 ' + res.orders.length + " 条，成交 " + filledCount + " 笔）</h2></div>" +
            '<div class="table-wrap"><table class="data-table"><thead><tr><th>ID</th><th>标的</th><th>方向</th><th>状态</th><th>信号日</th><th>成交日</th><th class="num">数量</th><th class="num">成交价</th><th class="num">总成本</th></tr></thead><tbody>' +
            res.orders.map(function (o) {
              const ordCur = o.currency || A.inferCurrency(o.symbol);
              const qtyText = A.parseFiniteNumber(o.quantity) !== null ? A.esc(o.quantity) : "N/A";
              const pxText = o.fill_price != null && A.parseFiniteNumber(o.fill_price) !== null ? A.formatMoney(o.fill_price, ordCur) : "-";
              return (
                "<tr><td><code>" + A.esc(o.order_id) + "</code></td><td>" + A.esc(o.symbol) + "</td><td><strong>" + A.esc(o.side) + "</strong></td>" +
                '<td><span class="status-pill ' + (o.status === "FILLED" ? "status-ok" : "status-neutral") + '">' + A.esc(o.status) + "</span></td>" +
                "<td>" + A.esc(o.signal_date) + "</td><td>" + A.esc(o.fill_date || "-") + '</td><td class="num">' + qtyText + "</td>" +
                '<td class="num">' + pxText + "</td>" +
                '<td class="num">' + A.formatMoney(o.all_in_cost, ordCur) + "</td></tr>"
              );
            }).join("") +
            "</tbody></table></div></div>";

        const eqChart = window.AQTSCharts.createEquityView({
          canvas: document.getElementById("bt-eq-canvas"),
          readoutEl: document.getElementById("bt-eq-readout"),
          dates: res.series.dates,
          series: [
            { label: "策略净值", values: res.series.nav, color: "#007AFF", width: 2.2 },
            { label: "基准净值", values: res.series.benchmark_nav, color: "#8E8E93", width: 1.4, dashed: true },
          ],
          drawdowns: [{ label: "水下回撤", values: res.series.drawdown_pct, color: "#C92A2A" }],
          height: 310,
        });
        A.registerCleanup(eqChart.destroy);

        const fills = res.orders.filter(function (o) {
          return o.status === "FILLED" && syms[0] && String(o.symbol).toUpperCase() === syms[0].toUpperCase();
        });
        const klChart = window.AQTSCharts.createKlineView({
          canvas: document.getElementById("bt-kl-canvas"),
          readoutEl: document.getElementById("bt-kl-readout"),
          bars: res.series.primary_bars || [],
          orders: fills,
          layers: { ma10: true, ma30: true, bb: false, sr: false, volume: true, fills: true, macd: false, rsi: false },
          heightMode: "compact",
        });
        A.registerCleanup(klChart.destroy);

    }
  };

  window.AQTSPages.compare = async function renderCompare(el) {
    if (A.refreshCustomStrategies) await A.refreshCustomStrategies();
    if (!el.isConnected) return;
    const customList = A.state.customStrategies || [];
    const defaultIds = ["buy_and_hold", "sma_crossover", "rsi_mean_reversion"];
    const cmpOptions = [
      ...customList.map(function (c) { return { id: c.full_strategy_id, label: c.name + " (自定义 v" + c.current_version + ")", checked: true }; }),
      ...A.state.strategies.map(function (s) { return { id: s.strategy_id, label: s.strategy_id + " · " + s.name, checked: defaultIds.includes(s.strategy_id) }; }),
    ];

    el.innerHTML =
      '<div class="page-header"><div class="page-title-group"><h1 class="page-title">策略研究与参数优化</h1><p class="page-subtitle">' + A.state.strategies.length + ' 内置策略 + ' + customList.length + ' 自定义策略对比 · 样本内外（IS/OOS）受限网格优化</p></div></div>' +
      '<div class="page-guide-bar"><strong>避免过拟合原则：</strong> 先勾选要对比的策略（含你的自定义策略）点「对比所选策略」，再用「运行 IS/OOS 网格优化」——只有样本外 (OOS) 收益依然稳健的参数才值得进入下一轮。</div>' +
      '<div class="card">' +
        '<div class="card-header"><h2 class="card-title">多策略对比与参数网格优化</h2></div>' +
        '<div class="form-row">' +
          '<div class="field"><label for="cmp-sym">研究标的</label><select id="cmp-sym">' + A.symbolOptions(A.state.selectedSymbol) + "</select></div>" +
          '<div class="field"><label for="opt-strat">优化策略</label><select id="opt-strat"><option value="sma_crossover">sma_crossover</option><option value="rsi_mean_reversion">rsi_mean_reversion</option><option value="bollinger_breakout">bollinger_breakout</option></select></div>' +
          '<div class="field"><label for="opt-budget">优化预算上限</label><input id="opt-budget" type="number" min="1" max="50" value="12" /></div>' +
          '<button class="btn btn-primary" type="button" id="btn-cmp-run">对比所选策略</button>' +
          '<button class="btn btn-secondary" type="button" id="btn-opt-run">运行 IS/OOS 网格优化</button>' +
        "</div>" +
        '<div style="margin-top:10px;display:flex;gap:10px;flex-wrap:wrap;align-items:center;" id="cmp-strat-box">' +
          '<span class="muted" style="font-size:12px;">参与对比策略：</span>' +
          cmpOptions.map(function (o) {
            return '<label class="checkbox-label" style="font-size:12.5px;"><input type="checkbox" class="cmp-strat-chk" value="' + A.esc(o.id) + '"' + (o.checked ? " checked" : "") + " /> " + A.esc(o.label) + "</label>";
          }).join("") +
        "</div>" +
        '<div id="cmp-out" style="margin-top:16px;"></div>' +
      "</div>" +
      '<div class="card">' +
        '<div class="card-header"><h2 class="card-title">策略注册目录（共 ' + A.state.strategies.length + " 个）</h2>" +
          '<input id="strat-search" type="search" placeholder="筛选策略名称或 ID..." aria-label="筛选策略" style="width:220px;" /></div>' +
        '<div class="table-wrap"><table class="data-table"><thead><tr><th>策略 ID</th><th>名称</th><th>类别 / 说明</th><th>默认参数</th></tr></thead><tbody id="strat-catalog-body"></tbody></table></div>' +
      "</div>";

    function renderCatalog(filter) {
      const q = String(filter || "").trim().toLowerCase();
      const rows = A.state.strategies.filter(function (s) {
        return !q || (s.strategy_id + " " + s.name + " " + (s.description || "")).toLowerCase().includes(q);
      });
      document.getElementById("strat-catalog-body").innerHTML = rows.map(function (s) {
        return (
          "<tr><td><code>" + A.esc(s.strategy_id) + "</code></td><td><strong>" + A.esc(s.name) + "</strong></td>" +
          '<td class="muted">' + A.esc(s.description || s.category || "确定性日线策略") + "</td>" +
          "<td><code>" + A.esc(JSON.stringify(s.default_params || {})) + "</code></td></tr>"
        );
      }).join("");
    }

    renderCatalog("");
    document.getElementById("strat-search").oninput = function (ev) { renderCatalog(ev.target.value); };

    let cmpSeq = 0;

    document.getElementById("btn-cmp-run").onclick = async function () {
      const seq = ++cmpSeq;
      const out = document.getElementById("cmp-out");
      out.innerHTML = A.loadingState("正在运行多策略基准对比...");
      try {
        const sym = document.getElementById("cmp-sym").value;
        const selectedIds = Array.from(el.querySelectorAll(".cmp-strat-chk:checked")).map(function (c) { return c.value; });
        const idsToRun = selectedIds.length ? selectedIds : ["buy_and_hold", "sma_crossover", "rsi_mean_reversion"];
        const res = await A.api("/api/backtests/compare", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ symbol: sym, strategy_ids: idsToRun }),
        });
        if (seq !== cmpSeq || !el.isConnected) return;
        const cur = res.base_currency || A.inferCurrency(sym);
        const fxSource = res.fx_source || "N/A";
        out.innerHTML =
          '<div class="muted" style="margin-bottom:8px;font-size:12px;">基准币种：<code>' + A.esc(cur) + "</code> · FX: " + A.esc(fxSource) + "</div>" +
          '<div class="table-wrap"><table class="data-table"><thead><tr><th>策略</th><th>Run ID</th><th class="num">最终净值</th><th class="num">累计收益</th><th class="num">最大回撤</th><th class="num">夏普比率</th><th class="num">总成本</th></tr></thead><tbody>' +
          res.comparisons.map(function (r) {
            const rf = A.formatSignedPct(r.cumulative_return_pct);
            const df = A.formatSignedPct(r.max_drawdown_pct);
            const rowCur = r.base_currency || cur;
            return (
              "<tr><td><strong>" + A.esc(r.strategy_id) + "</strong></td><td><code>" + A.esc(r.run_id) + "</code></td>" +
              '<td class="num">' + A.formatMoney(r.final_nav, rowCur) + '</td><td class="num ' + rf.cls + '">' + rf.text + "</td>" +
              '<td class="num ' + df.cls + '">' + df.text + '</td><td class="num">' + A.formatNum(r.sharpe_ratio) + "</td>" +
              '<td class="num">' + A.formatMoney(r.total_trading_cost, rowCur) + "</td></tr>"
            );
          }).join("") +
          "</tbody></table></div>";
      } catch (e) {
        if (seq !== cmpSeq || !el.isConnected) return;
        out.innerHTML = A.errorState(e);
      }
    };

    document.getElementById("btn-opt-run").onclick = async function () {
      const seq = ++cmpSeq;
      const out = document.getElementById("cmp-out");
      const budgetRaw = String(document.getElementById("opt-budget").value || "").trim();
      if (!/^[1-9]\d*$/.test(budgetRaw)) {
        out.innerHTML = A.errorState(new Error("优化预算上限必须为正整数。"));
        return;
      }
      out.innerHTML = A.loadingState("正在执行样本内外（IS/OOS）参数网格搜索...");
      try {
        const res = await A.api("/api/optimize/params", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            symbol: document.getElementById("cmp-sym").value,
            strategy_id: document.getElementById("opt-strat").value,
            max_budget: Number(budgetRaw),
          }),
        });
        if (seq !== cmpSeq || !el.isConnected) return;
        const bestIs = A.formatNum(res.best_is_score);
        const bestOos = A.formatNum(res.best_oos_score);
        out.innerHTML =
          '<div class="disclosure-banner disclosure-ok"><div>最优参数：<code>' + A.esc(JSON.stringify(res.best_params)) +
          "</code> · 样本内 IS=" + (bestIs === "N/A" ? "N/A" : bestIs + "%") + " · 样本外 OOS=" + (bestOos === "N/A" ? "N/A" : bestOos + "%") + "</div></div>" +
          '<div class="table-wrap"><table class="data-table"><thead><tr><th>参数组合</th><th class="num">样本内收益 (IS)</th><th class="num">样本外收益 (OOS)</th></tr></thead><tbody>' +
          res.trials.map(function (t) {
            const isF = A.formatSignedPct(t.is_score);
            const oosF = A.formatSignedPct(t.oos_score);
            return "<tr><td><code>" + A.esc(JSON.stringify(t.params)) + '</code></td><td class="num ' + isF.cls + '">' + isF.text + '</td><td class="num ' + oosF.cls + '">' + oosF.text + "</td></tr>";
          }).join("") +
          "</tbody></table></div>";
      } catch (e) {
        if (seq !== cmpSeq || !el.isConnected) return;
        out.innerHTML = A.errorState(e);
      }
    };
  };
})();
