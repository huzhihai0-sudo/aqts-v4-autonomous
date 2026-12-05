window.AQTSWorkspace = (function () {
  const { icon, escape: e, num, metric, origin } = AQTSUI;
  const parseNum = (v) =>
    window.AQTS?.parseFiniteNumber ? window.AQTS.parseFiniteNumber(v) : null;
  const names = {
    sma_crossover: "双均线交叉 (SMA)",
    buy_and_hold: "买入并持有 (基准)",
    rsi_mean_reversion: "RSI 均值回归",
    donchian_breakout: "唐奇安通道突破",
    etf_rotation: "ETF 动量轮动",
    ma_macd: "均线 + MACD 趋势",
    bollinger_breakout: "布林带突破",
    momentum_rotation: "多标的动量轮动",
    risk_adjusted_momentum: "波动率调整动量",
  };
  const name = (id) => names[id] || id;
  const pct = (v) => {
    const p = parseNum(v);
    if (p === null) return "—";
    const safe = Object.is(p, -0) ? 0 : p;
    return `${safe > 0 ? "+" : ""}${num(safe)}%`;
  };
  const tone = (v) => {
    const p = parseNum(v);
    return p === null ? "" : p > 0 ? "gain" : p < 0 ? "loss" : "";
  };
  const empty = (t) =>
    `<div class="empty">${icon("layers")}<span>${e(t)}</span></div>`;
  const action = (route, label, i, cls = "btn-secondary") =>
    `<button class="${cls}" data-go="${route}">${icon(i)}${label}</button>`;
  const colors = [
    "#675bea",
    "#9c91ff",
    "#57bcb9",
    "#9bc4fd",
    "#dfa657",
    "#b990c9",
  ];
  function allocation(run) {
    if (!run) return empty("尚无组合优化记录。点下方或左侧「投资组合配置」即可生成。");
    const values = Object.entries({
      ...run.weights,
      现金: run.cash_weight,
    }).filter(([, v]) => (parseNum(v) ?? 0) > 0);
    if (!values.length) return empty("暂无配置权重");
    let angle = 0;
    const wedges = values.map(([, v], i) => {
      const from = angle;
      angle += (parseNum(v) ?? 0) * 360;
      return `${colors[i % colors.length]} ${from}deg ${angle}deg`;
    });
    return `<div class="allocation"><div class="donut" style="background:conic-gradient(${wedges.join(",")})"><div><strong>${Object.values(run.weights || {}).filter((v) => (parseNum(v) ?? 0) > 0).length}</strong><small>配置标的</small></div></div>
    <div class="alloc-legend">${values.map(([k, v], i) => `<div><i style="background:${colors[i % colors.length]}"></i><span>${e(k)}</span><b>${num((parseNum(v) ?? 0) * 100, 1)}%</b></div>`).join("")}</div></div><div class="panel-foot">${e(origin(run.origin_tag))} · ${e(run.method)} · 含现金余量</div>`;
  }
  function experimentTable(rows) {
    return rows.length
      ? `<table><thead><tr><th>策略 / 标的</th><th>时间 (UTC)</th><th>成交笔数</th><th>累计收益</th><th>最大回撤</th></tr></thead><tbody>${rows.map((r) => {
          const filled = r.filled_orders_count ?? 0;
          const rejLot = r.rejected_lot_count ?? 0;
          const tradeBadge = filled === 0
            ? `<span class="badge badge-warn">0 笔成交${rejLot > 0 ? ` (${rejLot}次不足1手)` : ""}</span>`
            : `${e(filled)} 笔${(r.closed_trades_count ?? 0) < 30 ? ' <span class="badge badge-neutral">样本不足</span>' : ""}`;
          return `<tr><td><button class="row-link" data-run="${e(r.run_id)}">${e(name(r.strategy_id || "unknown"))}</button><small>${e((r.symbols || []).join(", "))}</small></td><td>${e(r.created_at_utc?.slice(0, 16).replace("T", " "))}</td><td>${tradeBadge}</td><td class="${tone(r.cumulative_return_pct)}">${pct(r.cumulative_return_pct)}</td><td>${pct(r.max_drawdown_pct)}</td></tr>`;
        }).join("")}</tbody></table>`
      : empty("尚无回测实验，点击右上角「运行回测」或下方持仓的「一键回测」立即开始。");
  }
  function paperHoldingsSection(paper) {
    if (!paper || !paper.available) {
      return `<article class="card"><h3>长桥模拟仓同步状态</h3><p class="muted" style="margin-top:6px;">当前环境尚未导入长桥模拟仓本地快照。可使用预设或自行在「本地数据中心」导入 CSV/Parquet 行情。</p></article>`;
    }
    const bal = (paper.balances && paper.balances[0]) || {};
    const sum = paper.sync_summary || {};
    const rows = paper.holdings || [];
    return `<article class="card paper-holdings-card">
      <div class="section-head">
        <div>
          <div class="overline">长桥只读副本 · ${e(paper.masked_account_id || "")} (${e(paper.region || "HK")})</div>
          <h2>我的长桥模拟仓持仓与真实行情（已同步 ${e(sum.equities_synced_count || 0)} 只股票日线至 ${e(sum.date_max || "最新")}）</h2>
        </div>
        <span class="badge badge-ok">只读拷贝 · 0 实盘写调用</span>
      </div>
      <div class="paper-summary-row">
        <div><small>账户净资产 (${e(bal.currency || "HKD")})</small><strong>${num(bal.net_assets)}</strong></div>
        <div><small>可用现金 (${e(bal.currency || "HKD")})</small><strong>${num(bal.total_cash)}</strong></div>
        <div><small>购买力 (${e(bal.currency || "HKD")})</small><strong>${num(bal.buy_power)}</strong></div>
        <div><small>本地已拷贝 K 线</small><strong>${e(sum.total_bars_written || 0)} 条</strong></div>
      </div>
      <table>
        <thead><tr><th>代码 / 名称</th><th>数量</th><th>成本价</th><th>最新价</th><th>估算盈亏%</th><th>本地日线</th><th>快捷研究</th></tr></thead>
        <tbody>
          ${rows
            .map((h) => {
              const pnlCls = tone(h.unrealized_pnl_pct);
              const barBadge = h.is_option
                ? '<span class="badge badge-neutral">期权 (未含API日线)</span>'
                : h.has_local_bars
                  ? `<span class="badge badge-ok">${e(h.bar_count)} 日 (${e(h.start_date)}~${e(h.end_date)})</span>`
                  : '<span class="badge badge-neutral">未同步</span>';
              const actions = h.is_option
                ? '<span class="muted">仅持仓记录</span>'
                : `<div class="inline-actions"><button type="button" class="btn-secondary" data-sym-go="market" data-sym="${e(h.symbol)}">看K线</button><button type="button" class="btn" data-sym-go="backtest" data-sym="${e(h.symbol)}">一键回测</button></div>`;
              return `<tr>
                <td><strong>${e(h.symbol)}</strong><small>${e(h.symbol_name)}</small></td>
                <td>${e(h.quantity)}</td>
                <td>${num(h.cost_price)} ${e(h.currency)}</td>
                <td>${h.last_price ? num(h.last_price) + " " + e(h.currency) : "—"}</td>
                <td class="${pnlCls}">${pct(h.unrealized_pnl_pct)}</td>
                <td>${barBadge}</td>
                <td>${actions}</td>
              </tr>`;
            })
            .join("")}
        </tbody>
      </table>
    </article>`;
  }

  async function dashboard(el, api, state) {
    const [experiments, port, val, status, paper] = await Promise.all([
      api("/api/experiments"),
      api("/api/portfolio/history"),
      api("/api/sim/valuation"),
      api("/api/status"),
      api("/api/paper-snapshot").catch(() => ({ available: false, holdings: [], balances: [] })),
    ]);
    if (!el.isConnected) return;
    const latest = experiments[0],
      run = latest
        ? await api("/api/backtests/" + encodeURIComponent(latest.run_id))
        : null;
    if (!el.isConnected) return;
    const m = run?.metrics || {},
      s = run?.series;
    const runStratId = run ? (run.strategy_id || run.request?.strategy_id || "unknown") : "";
    const runSyms = run ? (run.symbols || run.request?.symbols || []) : [];
    const runBaseCcy = run ? (run.base_currency || run.request?.base_currency || "USD") : "USD";
    const runFxSource = run ? (run.fx_source || "SYNTHETIC_FX") : "";
    const hasSeries = !!(run && s && Array.isArray(s.dates) && s.dates.length > 0);
    const bal0 = (paper?.balances && paper.balances[0]) || null;
    const topAssetVal = bal0 ? num(bal0.net_assets) : num(val.nav);
    const topAssetLabel = bal0 ? "长桥模拟仓净资产" : "本地模拟账户净资产";
    const topAssetNote = bal0
      ? `${bal0.currency} · 账户 ${paper.masked_account_id} (只读副本)`
      : `${val.base_currency} · 平均成本 / ${val.fx_source || "SYNTHETIC_FX"}`;

    const filledOrders = m.filled_orders_count ?? 0;
    const rejLots = m.rejected_lot_count ?? 0;
    const latestTradeNote = !run
      ? "尚未运行回测"
      : filledOrders === 0
        ? `${name(runStratId)} · 0 笔成交（无效${rejLots > 0 ? `，${rejLots}次资金不足1手` : ""}）`
        : `${name(runStratId)} · ${runSyms.join(",")} · 成交 ${filledOrders} 笔${(m.closed_trades_count ?? 0) < 30 ? " (样本不足)" : ""}`;
    el.innerHTML = `<div class="page-heading"><div><div class="scope"><i></i> ${paper?.available ? "长桥真实行情本地副本 · 只读研究 + 离线回测" : "本地模拟环境 · 离线研究"}</div><h1>量化交易研究总览</h1></div><div class="actions">${action("strategies", "选策略模板", "sliders")}${action("sim", "模拟下单演练", "trade")}${action("backtest", "立即运行回测", "play", "btn")}</div></div>
    <section class="guide-strip" aria-label="4步量化实战指南">
      <div class="guide-strip-head"><strong>怎么用这个系统？按以下 4 步开展专业量化研究：</strong><span>所有操作均在本地隔离运行，绝不会向长桥实盘或模拟盘误发真实委托</span></div>
      <div class="guide-steps">
        <button type="button" class="guide-step" data-go="market"><b>① 看持仓与真K线</b><span>查看长桥持仓股与自选股的 400 日真实K线、均线与MACD</span></button>
        <button type="button" class="guide-step" data-go="backtest"><b>② 跑历史回测</b><span>选股票与策略，用 T日信号→T+1开盘成交 验算真实成本收益</span></button>
        <button type="button" class="guide-step" data-go="equity"><b>③ 多策略对比复盘</b><span>同屏按日期对齐对比多条净值曲线，并核查逐笔成交明细</span></button>
        <button type="button" class="guide-step" data-go="portfolio"><b>④ 组合配权与风控</b><span>多股相关性配权、单票硬上限拦截与 KillSwitch 演练</span></button>
      </div>
    </section>
    <div class="grid-kpi dash-kpis">${metric(topAssetLabel, topAssetVal, topAssetNote, "wallet", "violet")}${metric("最近回测累计收益", pct(m.cumulative_return_pct), latestTradeNote, "trend", "mint")}${metric("最大回撤 (越小越稳)", pct(m.max_drawdown_pct), filledOrders === 0 ? "0 笔成交，不计回撤" : "历史峰值到谷底的最大跌幅", "draw", "peach")}${metric("夏普比率 (>1 较优)", num(m.sharpe_ratio), filledOrders === 0 ? "0 笔成交，无统计意义" : "每承受1份波动换取的超额收益", "ratio", "blue")}</div>
    ${paperHoldingsSection(paper)}
    <div class="feature-grid"><article class="card equity"><div class="section-head"><div><div class="plot-label"><i></i> 最近策略净值曲线</div><h2>${run ? e(name(runStratId)) : "暂无回测"}</h2></div><div class="range" role="group" aria-label="图表区间">${[
      ["20", "20 日"],
      ["60", "60 日"],
      ["0", "全部"],
    ]
      .map(
        ([n, t]) =>
          `<button data-range="${n}" aria-pressed="${n === "0"}" ${hasSeries ? "" : "disabled"}>${t}</button>`,
      )
      .join("")}</div></div>
    ${hasSeries ? `<div class="equity-amount">${num(m.final_nav)} <small>${e(runBaseCcy)}</small></div><div class="plot-meta">${e(origin(run.origin_tag))} <span>·</span> ${e(runSyms.join(", "))} <span>·</span> ${e(runFxSource)}</div><canvas id="equity-plot" aria-label="回测净值与基准"></canvas><div class="plot-key"><span><i></i>策略净值</span><span><i></i>基准(买入持有)</span><small>${e(s.dates[0])} 至 ${e(s.dates.at(-1))}</small></div>` : empty("生成首次回测后显示净值曲线")}</article>
    <article class="card alloc-card"><div class="section-head"><div><div class="overline">投资组合配权</div><h2>多资产目标权重</h2></div><button class="icon-btn" aria-label="查看投资组合" data-go="portfolio">${icon("up")}</button></div>${allocation(port[0])}</article></div>
    <article class="card history-card"><div class="section-head"><div><div class="overline">实验档案</div><h2>最近策略运行记录（点击策略名直接看详情）</h2></div><span class="badge badge-neutral">${e(status.saved_experiments)} 个实验</span></div>${experimentTable(experiments)}</article>
    <div class="detail-grid"><article class="card"><h3>最近回测水下回撤 (%)</h3>${hasSeries ? '<canvas id="home-dd" aria-label="最近回测回撤百分比"></canvas>' : empty("暂无回测")}</article><article class="card"><h3>行业标准量化研究怎么做？（QuantConnect / OpenBB / 长桥规范）</h3><dl><dt>1. 数据防前视</dt><dd>严格按公告时间(PIT)读取，日线T日收盘出信号、T+1开盘成交</dd><dt>2. 样本外+压力测试</dt><dd>用65%历史调参、35%样本外验证，并必跑2倍手续费压力测试</dd><dt>3. 多重检验防过拟合</dt><dd>试错次数越多越要看夏普折减与回撤，拒绝只挑最好看的参数</dd><dt>4. 三层风控隔离</dt><dd>离线研究 → 只读Shadow盯盘 → 批额度限价模拟，硬风控不可绕过</dd></dl></article></div>`;
    if (!hasSeries) return;
    const canvas = el.querySelector("#equity-plot");
    function plot(n) {
      const clip = (v) => (n ? v.slice(-n) : v);
      AQTSGlassPlot.drawLineSeries(
        canvas,
        clip(s.dates),
        [
          {
            label: "策略",
            values: clip(s.nav),
            color: "#ffffff",
            fill: true,
            width: 2.8,
          },
          {
            label: "基准",
            values: clip(s.benchmark_nav),
            color: "#c7c7ff",
            dash: true,
          },
        ],
        180,
      );
      el.querySelectorAll("[data-range]").forEach((b) =>
        b.setAttribute("aria-pressed", Number(b.dataset.range) === n),
      );
    }
    plot(0);
    el.querySelectorAll("[data-range]").forEach(
      (b) => (b.onclick = () => plot(Number(b.dataset.range))),
    );
    AQTSGlassPlot.drawLineSeries(
      el.querySelector("#home-dd"),
      s.dates,
      [{ label: "回撤 %", values: s.drawdown_pct, color: "#bc657c" }],
      134,
    );
  }
  async function strategies(el, api, state) {
    const [runs, customList] = await Promise.all([
      api("/api/experiments"),
      window.AQTS.refreshCustomStrategies ? window.AQTS.refreshCustomStrategies() : api("/api/custom-strategies").catch(() => []),
    ]);

    const INDICATORS = [
      ["CLOSE", "收盘价 CLOSE", false],
      ["SMA", "简单均线 SMA", true],
      ["EMA", "指数均线 EMA", true],
      ["RSI", "相对强弱 RSI", true],
      ["MACD", "MACD 线", false],
      ["MACD_SIGNAL", "MACD 信号线", false],
      ["MACD_HIST", "MACD 柱", false],
      ["BOLLINGER_UPPER", "布林上轨", true],
      ["BOLLINGER_MIDDLE", "布林中轨", true],
      ["BOLLINGER_LOWER", "布林下轨", true],
      ["ROC", "动量变化率 ROC%", true],
      ["VOLUME", "成交量 VOLUME", false],
    ];
    const OPS = [
      [">", "大于 (>)"],
      [">=", "大于等于 (>=)"],
      ["<", "小于 (<)"],
      ["<=", "小于等于 (<=)"],
      ["CROSS_ABOVE", "上穿 (CROSS_ABOVE)"],
      ["CROSS_BELOW", "下穿 (CROSS_BELOW)"],
    ];
    const DEFAULT_SPEC = {
      name: "均线与RSI安全组合策略",
      description: "安全声明式规则示例：趋势金叉且不追高买入，死叉或超买或止盈止损离场",
      position_weight: "0.60",
      take_profit_pct: "12.0",
      stop_loss_pct: "5.0",
      buy_rules: {
        logic: "AND",
        conditions: [
          { left: { kind: "INDICATOR", indicator: "SMA", period: 5 }, op: "CROSS_ABOVE", right: { kind: "INDICATOR", indicator: "SMA", period: 20 } },
          { left: { kind: "INDICATOR", indicator: "RSI", period: 14 }, op: "<", right: { kind: "CONSTANT", value: "70" } },
        ],
      },
      sell_rules: {
        logic: "OR",
        conditions: [
          { left: { kind: "INDICATOR", indicator: "SMA", period: 5 }, op: "CROSS_BELOW", right: { kind: "INDICATOR", indicator: "SMA", period: 20 } },
          { left: { kind: "INDICATOR", indicator: "RSI", period: 14 }, op: ">", right: { kind: "CONSTANT", value: "75" } },
        ],
      },
    };

    let editingId = null;
    let draftSpec = JSON.parse(JSON.stringify(DEFAULT_SPEC));

    function opSummary(o) {
      if (!o) return "";
      if (o.kind === "CONSTANT") return String(o.value ?? "0");
      return o.period && !["CLOSE", "VOLUME", "MACD", "MACD_SIGNAL", "MACD_HIST"].includes(o.indicator)
        ? `${o.indicator}(${o.period})`
        : String(o.indicator);
    }

    function rulesSummary(grp) {
      if (!grp || !Array.isArray(grp.conditions)) return "—";
      const sep = grp.logic === "OR" ? " OR " : " AND ";
      return grp.conditions.map((c) => `${opSummary(c.left)} ${c.op} ${opSummary(c.right)}`).join(sep);
    }

    function indOptions(selected) {
      return INDICATORS.map(([k, lbl]) => `<option value="${k}" ${selected === k ? "selected" : ""}>${e(lbl)}</option>`).join("");
    }

    function opOptions(selected) {
      return OPS.map(([k, lbl]) => `<option value="${k}" ${selected === k ? "selected" : ""}>${e(lbl)}</option>`).join("");
    }

    function renderConditionRows(groupKey) {
      const grp = draftSpec[groupKey];
      return grp.conditions.map((c, idx) => {
        const lk = c.left.indicator || "SMA";
        const lp = c.left.period ?? 14;
        const rKind = c.right.kind || "CONSTANT";
        const rk = c.right.indicator || "SMA";
        const rp = c.right.period ?? 20;
        const rv = c.right.value ?? "70";
        return `<div class="cs-rule-row" data-group="${groupKey}" data-idx="${idx}" style="display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin-bottom:8px;padding:8px;border:1px solid var(--border);border-radius:10px;background:var(--panel-alt);">
          <select class="cs-l-ind" style="min-width:140px;">${indOptions(lk)}</select>
          <input class="cs-l-per" type="number" min="1" max="250" value="${e(lp)}" title="左指标周期" style="width:72px;" />
          <select class="cs-op" style="min-width:145px;">${opOptions(c.op)}</select>
          <select class="cs-r-kind" style="width:98px;"><option value="INDICATOR" ${rKind === "INDICATOR" ? "selected" : ""}>技术指标</option><option value="CONSTANT" ${rKind === "CONSTANT" ? "selected" : ""}>固定数值</option></select>
          ${rKind === "INDICATOR"
            ? `<select class="cs-r-ind" style="min-width:140px;">${indOptions(rk)}</select><input class="cs-r-per" type="number" min="1" max="250" value="${e(rp)}" title="右指标周期" style="width:72px;" />`
            : `<input class="cs-r-val" type="text" value="${e(rv)}" placeholder="阈值" style="width:92px;" />`}
          ${grp.conditions.length > 1 ? `<button type="button" class="btn-secondary cs-del-cond" data-group="${groupKey}" data-idx="${idx}" title="删除此条件">删</button>` : ""}
        </div>`;
      }).join("");
    }

    function buildRowsHtml(items) {
      if (!items.length) {
        return `<div class="muted" style="padding:10px 0;">尚无已保存的自定义策略，请在上方填写买入/卖出条件并点击「保存策略」。</div>`;
      }
      return `<div class="table-wrap"><table class="data-table"><thead><tr><th>名称 / ID</th><th>版本</th><th>仓位 / 止盈 / 止损</th><th>买入与卖出条件摘要</th><th>更新时间 (UTC)</th><th>操作</th></tr></thead><tbody>${items.map((cs) => {
        const sp = cs.spec || {};
        return `<tr>
          <td><b>${e(cs.name)}</b><br><small><code>${e(cs.full_strategy_id)}</code></small></td>
          <td><span class="status-pill status-info">v${e(cs.current_version)}</span></td>
          <td>仓位 ${e(sp.position_weight || "0.95")}<br><small>止盈 ${e(sp.take_profit_pct ?? "—")}% / 止损 ${e(sp.stop_loss_pct ?? "—")}%</small></td>
          <td style="max-width:340px;"><small><b>买:</b> ${e(rulesSummary(sp.buy_rules))}<br><b>卖:</b> ${e(rulesSummary(sp.sell_rules))}</small></td>
          <td><small>${e((cs.updated_at_utc || "").slice(0, 19).replace("T", " "))}</small></td>
          <td>
            <div style="display:flex;gap:6px;flex-wrap:wrap;">
              <button type="button" class="btn-secondary cs-act-edit" data-cid="${e(cs.strategy_id)}">编辑</button>
              <button type="button" class="btn-secondary cs-act-ver" data-cid="${e(cs.strategy_id)}">版本</button>
              <button type="button" class="btn-secondary cs-act-dup" data-cid="${e(cs.strategy_id)}">复制</button>
              <button type="button" class="btn-secondary cs-act-exp" data-cid="${e(cs.strategy_id)}">导出</button>
              <button type="button" class="btn" data-strategy="${e(cs.full_strategy_id)}">回测</button>
            </div>
          </td>
        </tr>`;
      }).join("")}</tbody></table></div>`;
    }

    el.innerHTML = `<div class="page-heading"><div><div class="scope"><i></i> 策略库 · 安全声明式 DSL + 注册模板</div><h1>量化策略编辑器与策略目录</h1></div></div>
    <div class="page-guide-bar"><strong>安全声明式策略说明：</strong> 可自由组合多技术指标买入/卖出条件、止盈止损与单标的仓位比例，支持版本迭代、复制、JSON 导出与历史回测。所有条件严格通过只读白名单 AST 求值，禁止任意 Python 执行与券商凭证访问。</div>
    <article class="card" id="cs-builder-card">
      <div class="card-header">
        <div>
          <h2 class="card-title" id="cs-editor-title">自定义策略编辑器（新建模式）</h2>
          <p class="card-subtitle">支持多指标 AND/OR 组合 · 参数校验 · 自动版本号递增</p>
        </div>
        <div style="display:flex;gap:6px;flex-wrap:wrap;">
          <button type="button" class="btn-secondary" id="cs-btn-reset">新建空白 / 重置</button>
          <button type="button" class="btn-secondary" id="cs-btn-dup" disabled>复制当前</button>
          <button type="button" class="btn-secondary" id="cs-btn-export" disabled>导出 JSON</button>
          <button type="button" class="btn" id="cs-btn-run-bt" disabled>一键回测此策略</button>
        </div>
      </div>
      <div class="form-grid" style="margin-bottom:12px;">
        <div class="field"><label for="cs-name">策略名称</label><input id="cs-name" type="text" value="${e(draftSpec.name)}" /></div>
        <div class="field"><label for="cs-weight">单标的仓位比例 (0.01~1.00)</label><input id="cs-weight" type="number" min="0.01" max="1" step="0.05" value="${e(draftSpec.position_weight)}" /></div>
        <div class="field"><label for="cs-tp">止盈比例 % (可选)</label><input id="cs-tp" type="number" min="0.1" max="500" step="0.5" value="${e(draftSpec.take_profit_pct ?? "")}" placeholder="如 12" /></div>
        <div class="field"><label for="cs-sl">止损比例 % (可选)</label><input id="cs-sl" type="number" min="0.1" max="99" step="0.5" value="${e(draftSpec.stop_loss_pct ?? "")}" placeholder="如 5" /></div>
      </div>
      <div class="form-grid" style="margin-bottom:12px;">
        <div class="field" style="grid-column:span 2;"><label for="cs-desc">策略说明</label><input id="cs-desc" type="text" value="${e(draftSpec.description)}" /></div>
        <div class="field"><label for="cs-note">版本变更备注</label><input id="cs-note" type="text" value="Initial version (v1)" /></div>
      </div>
      <div style="margin-bottom:14px;">
        <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:6px;flex-wrap:wrap;gap:8px;">
          <strong>买入条件组（满足即在 T+1 开盘买入）</strong>
          <div style="display:flex;gap:8px;align-items:center;">
            <select id="cs-buy-logic" aria-label="买入条件组合逻辑"><option value="AND" selected>全部满足 (AND)</option><option value="OR">任一满足 (OR)</option></select>
            <button type="button" class="btn-secondary" id="cs-add-buy">+ 添加买入条件</button>
          </div>
        </div>
        <div id="cs-buy-rows">${renderConditionRows("buy_rules")}</div>
      </div>
      <div style="margin-bottom:14px;">
        <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:6px;flex-wrap:wrap;gap:8px;">
          <strong>卖出条件组（配合止盈止损触发平仓）</strong>
          <div style="display:flex;gap:8px;align-items:center;">
            <select id="cs-sell-logic" aria-label="卖出条件组合逻辑"><option value="AND">全部满足 (AND)</option><option value="OR" selected>任一满足 (OR)</option></select>
            <button type="button" class="btn-secondary" id="cs-add-sell">+ 添加卖出条件</button>
          </div>
        </div>
        <div id="cs-sell-rows">${renderConditionRows("sell_rules")}</div>
      </div>
      <div style="display:flex;gap:10px;align-items:center;flex-wrap:wrap;">
        <button type="button" class="btn btn-primary" id="cs-btn-save">保存策略</button>
        <span class="muted" id="cs-edit-hint" style="font-size:12px;">当前为新建草稿，保存后将创建 v1 并可用于回测与对比。</span>
      </div>
      <div id="cs-feedback" style="margin-top:10px;"></div>
      <div id="cs-export-box" style="margin-top:10px;"></div>
    </article>

    <article class="card">
      <div class="card-header"><h2 class="card-title">我的自定义策略 (<span id="cs-count">${customList.length}</span>)</h2></div>
      <div id="cs-list-wrap">${buildRowsHtml(customList)}</div>
      <div id="cs-versions-panel" style="margin-top:12px;"></div>
    </article>

    <article class="card"><h3>内置注册研究策略清单（共 ${e(state.strategies.length)} 个）</h3><table><thead><tr><th>策略 / 类别</th><th>适用市场</th><th>版本</th><th>最近回测 (UTC)</th><th>区间收益</th><th>操作</th></tr></thead><tbody>${state.strategies
      .map((s) => {
        const r = runs.find((x) => x.strategy_id === s.strategy_id);
        return `<tr><td><b>${e(name(s.strategy_id))}</b><small>${e(s.name)} · ${e(s.lifecycle)}</small></td><td>${e(s.markets.join(" / "))}</td><td>${e(s.version)}</td><td>${e(r?.created_at_utc?.slice(0, 16).replace("T", " ") || "暂无记录")}</td><td class="${tone(r?.cumulative_return_pct)}">${pct(r?.cumulative_return_pct)}</td><td><button class="btn-secondary" data-strategy="${e(s.strategy_id)}">配置回测</button></td></tr>`;
      })
      .join("")}</tbody></table></article>`;

    let customItems = customList;

    function syncRowsFromDom() {
      ["buy_rules", "sell_rules"].forEach((gk) => {
        const container = el.querySelector(gk === "buy_rules" ? "#cs-buy-rows" : "#cs-sell-rows");
        const rows = Array.from(container.querySelectorAll(".cs-rule-row"));
        draftSpec[gk].conditions = rows.map((row) => {
          const lInd = row.querySelector(".cs-l-ind").value;
          const lPer = Number(row.querySelector(".cs-l-per").value || 10);
          const op = row.querySelector(".cs-op").value;
          const rKind = row.querySelector(".cs-r-kind").value;
          const left = { kind: "INDICATOR", indicator: lInd, period: lPer };
          const right = rKind === "INDICATOR"
            ? { kind: "INDICATOR", indicator: row.querySelector(".cs-r-ind").value, period: Number(row.querySelector(".cs-r-per").value || 20) }
            : { kind: "CONSTANT", value: String(row.querySelector(".cs-r-val").value || "0").trim() };
          return { left, op, right };
        });
      });
      draftSpec.buy_rules.logic = el.querySelector("#cs-buy-logic").value;
      draftSpec.sell_rules.logic = el.querySelector("#cs-sell-logic").value;
      draftSpec.name = el.querySelector("#cs-name").value;
      draftSpec.description = el.querySelector("#cs-desc").value;
      draftSpec.position_weight = el.querySelector("#cs-weight").value;
      const tpVal = String(el.querySelector("#cs-tp").value || "").trim();
      const slVal = String(el.querySelector("#cs-sl").value || "").trim();
      draftSpec.take_profit_pct = tpVal === "" ? null : tpVal;
      draftSpec.stop_loss_pct = slVal === "" ? null : slVal;
    }

    function rerenderRuleEditors() {
      el.querySelector("#cs-buy-rows").innerHTML = renderConditionRows("buy_rules");
      el.querySelector("#cs-sell-rows").innerHTML = renderConditionRows("sell_rules");
      bindRuleRowEvents();
    }

    function bindRuleRowEvents() {
      el.querySelectorAll(".cs-r-kind").forEach((sel) => {
        sel.onchange = () => {
          syncRowsFromDom();
          rerenderRuleEditors();
        };
      });
      el.querySelectorAll(".cs-del-cond").forEach((btn) => {
        btn.onclick = () => {
          syncRowsFromDom();
          const gk = btn.dataset.group;
          const idx = Number(btn.dataset.idx);
          if (draftSpec[gk].conditions.length > 1) {
            draftSpec[gk].conditions.splice(idx, 1);
            rerenderRuleEditors();
          }
        };
      });
    }

    function setEditorMode(rec) {
      editingId = rec ? rec.strategy_id : null;
      const sp = rec ? JSON.parse(JSON.stringify(rec.spec)) : JSON.parse(JSON.stringify(DEFAULT_SPEC));
      draftSpec = sp;
      el.querySelector("#cs-name").value = sp.name || "";
      el.querySelector("#cs-desc").value = sp.description || "";
      el.querySelector("#cs-weight").value = sp.position_weight ?? "0.95";
      el.querySelector("#cs-tp").value = sp.take_profit_pct ?? "";
      el.querySelector("#cs-sl").value = sp.stop_loss_pct ?? "";
      el.querySelector("#cs-buy-logic").value = sp.buy_rules?.logic || "AND";
      el.querySelector("#cs-sell-logic").value = sp.sell_rules?.logic || "OR";
      el.querySelector("#cs-note").value = rec ? `Update from v${rec.current_version}` : "Initial version (v1)";
      el.querySelector("#cs-editor-title").textContent = rec
        ? `自定义策略编辑器（编辑 ${rec.full_strategy_id} · 当前 v${rec.current_version}）`
        : "自定义策略编辑器（新建模式）";
      el.querySelector("#cs-btn-save").textContent = rec ? `保存为新版本 (v${rec.current_version + 1})` : "保存策略";
      el.querySelector("#cs-edit-hint").textContent = rec
        ? `正在编辑 ${rec.full_strategy_id}，每次保存会自动生成递增历史版本。`
        : "当前为新建草稿，保存后将创建 v1 并可用于回测与对比。";
      el.querySelector("#cs-btn-dup").disabled = !rec;
      el.querySelector("#cs-btn-export").disabled = !rec;
      const btBtn = el.querySelector("#cs-btn-run-bt");
      btBtn.disabled = !rec;
      if (rec) btBtn.dataset.strategy = rec.full_strategy_id;
      else delete btBtn.dataset.strategy;
      rerenderRuleEditors();
    }

    async function refreshList() {
      customItems = window.AQTS.refreshCustomStrategies
        ? await window.AQTS.refreshCustomStrategies()
        : await api("/api/custom-strategies");
      if (!el.isConnected) return;
      el.querySelector("#cs-count").textContent = String(customItems.length);
      el.querySelector("#cs-list-wrap").innerHTML = buildRowsHtml(customItems);
      bindListActions();
    }

    function showFeedback(html, isErr) {
      el.querySelector("#cs-feedback").innerHTML = isErr
        ? `<div class="error-state" role="alert"><p class="state-title">校验/保存失败</p><p class="state-desc">${e(html)}</p></div>`
        : `<div class="disclosure-banner disclosure-ok"><div>${html}</div></div>`;
    }

    async function showExport(cid, version) {
      const url = `/api/custom-strategies/${encodeURIComponent(cid)}/export` + (version ? `?version=${version}` : "");
      const payload = await api(url);
      if (!el.isConnected) return;
      const pretty = JSON.stringify(payload, null, 2);
      const blob = new Blob([pretty], { type: "application/json" });
      const dlUrl = URL.createObjectURL(blob);
      el.querySelector("#cs-export-box").innerHTML = `<div class="card" style="margin:0;">
        <div class="card-header"><strong>导出策略 JSON (${e(payload.versioned_strategy_id)}) · SHA-256: <code>${e(payload.spec_sha256.slice(0, 16))}...</code></strong>
          <a class="btn btn-secondary btn-sm" href="${dlUrl}" download="${e(cid)}_v${e(payload.version)}.json">下载 JSON 文件</a></div>
        <pre style="max-height:220px;overflow:auto;font-size:12px;margin:0;">${e(pretty)}</pre>
      </div>`;
    }

    async function showVersions(cid) {
      const vers = await api(`/api/custom-strategies/${encodeURIComponent(cid)}/versions`);
      if (!el.isConnected) return;
      el.querySelector("#cs-versions-panel").innerHTML = `<div class="card" style="margin:0;">
        <div class="card-header"><strong>历史版本记录 (${e(cid)}，共 ${vers.length} 个版本)</strong></div>
        <div class="table-wrap"><table class="data-table"><thead><tr><th>版本</th><th>变更说明</th><th>Spec SHA-256</th><th>创建时间 (UTC)</th><th>操作</th></tr></thead><tbody>${vers.map((v) => `<tr>
          <td><strong>v${e(v.version)}</strong></td>
          <td>${e(v.change_note)}</td>
          <td><code>${e(v.spec_sha256.slice(0, 16))}...</code></td>
          <td>${e(v.created_at_utc.slice(0, 19).replace("T", " "))}</td>
          <td><div style="display:flex;gap:6px;"><button type="button" class="btn-secondary cs-ver-load" data-cid="${e(cid)}" data-ver="${e(v.version)}">载入编辑</button><button type="button" class="btn" data-strategy="${e(v.versioned_strategy_id)}">回测此版本</button></div></td>
        </tr>`).join("")}</tbody></table></div>
      </div>`;
      el.querySelectorAll(".cs-ver-load").forEach((btn) => {
        btn.onclick = async () => {
          const rec = await api(`/api/custom-strategies/${encodeURIComponent(btn.dataset.cid)}?version=${encodeURIComponent(btn.dataset.ver)}`);
          if (!el.isConnected) return;
          setEditorMode(rec);
          showFeedback(`已载入 <code>${e(rec.versioned_strategy_id)}</code> 到编辑器（保存将创建新版本）。`, false);
        };
      });
    }

    function bindListActions() {
      el.querySelectorAll(".cs-act-edit").forEach((b) => {
        b.onclick = () => {
          const rec = customItems.find((x) => x.strategy_id === b.dataset.cid);
          if (rec) {
            setEditorMode(rec);
            showFeedback(`已载入策略 <strong>${e(rec.name)}</strong> (v${e(rec.current_version)})。`, false);
          }
        };
      });
      el.querySelectorAll(".cs-act-ver").forEach((b) => {
        b.onclick = () => showVersions(b.dataset.cid).catch((err) => showFeedback(err.message || String(err), true));
      });
      el.querySelectorAll(".cs-act-dup").forEach((b) => {
        b.onclick = async () => {
          try {
            const dup = await api(`/api/custom-strategies/${encodeURIComponent(b.dataset.cid)}/duplicate`, { method: "POST" });
            if (!el.isConnected) return;
            await refreshList();
            setEditorMode(dup);
            showFeedback(`已复制生成新策略 <strong>${e(dup.name)}</strong> (<code>${e(dup.full_strategy_id)}</code> v${e(dup.current_version)})。`, false);
          } catch (err) {
            showFeedback(err.message || String(err), true);
          }
        };
      });
      el.querySelectorAll(".cs-act-exp").forEach((b) => {
        b.onclick = () => showExport(b.dataset.cid).catch((err) => showFeedback(err.message || String(err), true));
      });
    }

    el.querySelector("#cs-add-buy").onclick = () => {
      syncRowsFromDom();
      draftSpec.buy_rules.conditions.push({ left: { kind: "INDICATOR", indicator: "RSI", period: 14 }, op: "<", right: { kind: "CONSTANT", value: "65" } });
      rerenderRuleEditors();
    };
    el.querySelector("#cs-add-sell").onclick = () => {
      syncRowsFromDom();
      draftSpec.sell_rules.conditions.push({ left: { kind: "INDICATOR", indicator: "RSI", period: 14 }, op: ">", right: { kind: "CONSTANT", value: "75" } });
      rerenderRuleEditors();
    };
    el.querySelector("#cs-btn-reset").onclick = () => {
      setEditorMode(null);
      el.querySelector("#cs-export-box").innerHTML = "";
      el.querySelector("#cs-feedback").innerHTML = "";
    };
    el.querySelector("#cs-btn-save").onclick = async () => {
      syncRowsFromDom();
      const note = String(el.querySelector("#cs-note").value || "").trim();
      const payload = {
        spec: {
          schema_version: "aqts-dsl-v1",
          name: draftSpec.name,
          description: draftSpec.description,
          markets: ["US", "HK"],
          position_weight: String(draftSpec.position_weight || "0.95"),
          take_profit_pct: draftSpec.take_profit_pct,
          stop_loss_pct: draftSpec.stop_loss_pct,
          buy_rules: draftSpec.buy_rules,
          sell_rules: draftSpec.sell_rules,
        },
        change_note: note,
      };
      try {
        const res = editingId
          ? await api(`/api/custom-strategies/${encodeURIComponent(editingId)}`, {
              method: "PUT",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify(payload),
            })
          : await api("/api/custom-strategies", {
              method: "POST",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify(payload),
            });
        if (!el.isConnected) return;
        await refreshList();
        setEditorMode(res);
        showFeedback(`已保存策略 <strong>${e(res.name)}</strong> · 版本 <code>${e(res.versioned_strategy_id)}</code> · SHA-256 <code>${e(res.spec_sha256.slice(0, 12))}</code>。`, false);
        window.AQTS?.toast?.(`已保存 ${res.name} (v${res.current_version})`, "ok");
      } catch (err) {
        if (!el.isConnected) return;
        showFeedback(err.message || String(err), true);
      }
    };
    el.querySelector("#cs-btn-dup").onclick = async () => {
      if (!editingId) return;
      try {
        const dup = await api(`/api/custom-strategies/${encodeURIComponent(editingId)}/duplicate`, { method: "POST" });
        if (!el.isConnected) return;
        await refreshList();
        setEditorMode(dup);
        showFeedback(`已复制策略为 <strong>${e(dup.name)}</strong> (<code>${e(dup.full_strategy_id)}</code>)。`, false);
      } catch (err) {
        showFeedback(err.message || String(err), true);
      }
    };
    el.querySelector("#cs-btn-export").onclick = () => {
      if (editingId) showExport(editingId).catch((err) => showFeedback(err.message || String(err), true));
    };

    bindRuleRowEvents();
    bindListActions();
  }
  async function logs(el, api) {
    const [r, jobs] = await Promise.all([
      api("/api/risk/rules"),
      api("/api/scheduler/jobs"),
    ]);
    const rows = [
      ...r.recent_events.map((x) => [
        x.timestamp_utc,
        x.event_type,
        JSON.stringify(x.detail),
      ]),
      ...jobs.map((j) => [j.created_at_utc, j.name, j.status]),
    ].sort((a, b) => String(b[0]).localeCompare(String(a[0])));
    el.innerHTML = `<h2>系统日志</h2><article class="card"><h3>风控事件与作业记录</h3>${rows.length ? `<table><thead><tr><th>时间 (UTC)</th><th>事件 / 作业</th><th>详情</th></tr></thead><tbody>${rows.map((r) => `<tr>${r.map((v) => `<td>${e(v || "—")}</td>`).join("")}</tr>`).join("")}</tbody></table>` : empty("暂无事件")}</article>`;
  }
  return { dashboard, strategies, logs };
})();
for (const [route, view] of Object.entries(AQTSWorkspace)) {
  AQTSPages[route] = async (host) => {
    const box = document.createElement("section");
    box.className = "glass-view";
    host.replaceChildren(box);
    await view(box, AQTS.api, AQTS.state);
    box.addEventListener("click", (ev) => {
      const button = ev.target.closest("button");
      if (!button) return;
      const { go, strategy, run, sym, symGo } = button.dataset;
      if (sym) AQTS.selectSymbol(sym);
      if (strategy) AQTS.state.selectedStrategy = strategy;
      if (run) AQTS.state.openRun = run;
      if (symGo || go || strategy || run) AQTSNavigate(symGo || go || "backtest");
    });
  };
}
