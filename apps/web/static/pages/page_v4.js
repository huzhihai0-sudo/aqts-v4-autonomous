/* AQTS v4 Minimalist 5-Page Chinese UI: 概览 / AI 决策记录 / 策略实验室 / 设置 / 日志 */
window.AQTSPages = window.AQTSPages || {};

(function () {
  "use strict";
  const A = window.AQTS;
  const HKD_TO_USD = 1 / 7.8;

  function dash(v, suffix) {
    const n = A.parseFiniteNumber(v);
    if (n === null) return "—";
    return n.toFixed(2) + (suffix || "");
  }

  function toUsd(val, ccy) {
    const n = A.parseFiniteNumber(val);
    if (n === null) return null;
    return String(ccy || "USD").toUpperCase() === "HKD" ? n * HKD_TO_USD : n;
  }

  /* ================= 1. 概览 (Dashboard) ================= */
  window.AQTSPages.dashboard = async function renderDashboardV4(el) {
    const [safety, paper, exps] = await Promise.all([
      A.api("/api/v4/safety/status"),
      A.api("/api/paper-snapshot").catch(() => ({ available: false, holdings: [], balances: [] })),
      A.api("/api/experiments").catch(() => []),
    ]);
    if (!el.isConnected) return;

    const latest = exps[0] || null;
    const run = latest ? await A.api("/api/backtests/" + encodeURIComponent(latest.run_id)).catch(() => null) : null;
    if (!el.isConnected) return;

    const ksActive = !!safety.kill_switch_active;
    const dailyHalted = !!safety.daily_halted;
    const isDryRun = !!safety.dry_run;
    const alertH = safety.alert_health || { state: "unconfigured", label_zh: "未配置" };
    const alertPillCls =
      alertH.state === "ok"
        ? "status-ok"
        : (alertH.state === "last_test_failed" || alertH.state === "decrypt_failed")
          ? "status-danger"
          : "status-warn";
    const sysStatusText = ksActive
      ? "已停止（KillSwitch 激活）"
      : dailyHalted
        ? "已暂停（当日亏损熔断）"
        : isDryRun
          ? "运行中 · DRY-RUN（只记录不下单）"
          : "运行中 · 允许模拟盘下单";
    const sysStatusCls = ksActive || dailyHalted ? "status-danger" : isDryRun ? "status-warn" : "status-ok";

    // Unified USD conversion for HKD & USD holdings
    const balances = paper?.balances || [];
    let totalNavUsd = 0;
    balances.forEach(function (b) {
      const u = toUsd(b.net_assets, b.currency);
      if (u !== null) totalNavUsd += u;
    });
    const holdings = (paper?.holdings || []).filter(function (h) { return !h.is_option; });
    let totalPnlUsd = 0;
    const holdingRowsHtml = holdings.map(function (h) {
      const qty = A.parseFiniteNumber(h.quantity) || 0;
      const cost = A.parseFiniteNumber(h.cost_price) || 0;
      const px = A.parseFiniteNumber(h.last_price) ?? cost;
      const mvLocal = qty * px;
      const mvUsd = toUsd(mvLocal, h.currency) || 0;
      const pnlLocal = qty * (px - cost);
      const pnlUsd = toUsd(pnlLocal, h.currency) || 0;
      totalPnlUsd += pnlUsd;
      const pnlPct = cost > 0 ? ((px / cost - 1) * 100) : null;
      const weightPct = totalNavUsd > 0 ? (mvUsd / totalNavUsd * 100) : null;
      return (
        "<tr>" +
        "<td><strong>" + A.esc(h.symbol) + "</strong><div class='muted' style='font-size:12px;'>" + A.esc(h.symbol_name || "") + "</div></td>" +
        "<td>" + A.esc(qty) + "</td>" +
        "<td>$" + mvUsd.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 }) +
          "<div class='muted' style='font-size:11px;'>" + A.esc(h.currency) + " " + mvLocal.toLocaleString("en-US", { maximumFractionDigits: 0 }) + "</div></td>" +
        "<td>" + (weightPct === null ? "—" : weightPct.toFixed(1) + "%") + "</td>" +
        "<td class='" + (pnlUsd >= 0 ? "fin-up" : "fin-down") + "'>" + (pnlUsd >= 0 ? "+$" : "-$") + Math.abs(pnlUsd).toFixed(2) +
          " (" + (pnlPct === null ? "—" : (pnlPct >= 0 ? "+" : "") + pnlPct.toFixed(2) + "%") + ")</td>" +
        "</tr>"
      );
    }).join("");

    const m = run?.metrics || {};
    const s = run?.series || {};
    const hasSeries = Array.isArray(s.dates) && s.dates.length > 0;

    el.innerHTML =
      '<div class="page-header">' +
        '<div class="page-title-group">' +
          '<h1 class="page-title">系统概览</h1>' +
          '<p class="page-subtitle">严格纸面模拟（TRADING_MODE=paper）· 跑不赢买入持有一律不启用</p>' +
        '</div>' +
        '<div class="page-actions" style="display:flex;gap:10px;align-items:center;flex-wrap:wrap;">' +
          '<span class="status-pill ' + sysStatusCls + '"><span class="status-dot"></span>' + A.esc(sysStatusText) + '</span>' +
          '<span class="status-pill ' + alertPillCls + '" id="v4-alert-health-pill"><span class="status-dot"></span>告警：' + A.esc(alertH.label_zh || "未配置") + '</span>' +
          (ksActive
            ? '<button class="btn btn-secondary" type="button" id="v4-btn-ks-reset">人工核验并恢复</button>'
            : '<button class="btn btn-danger" type="button" id="v4-btn-ks-stop" style="font-weight:700;padding:10px 18px;">一键停止自动交易 (KillSwitch)</button>') +
        '</div>' +
      '</div>' +

      '<div class="kpi-grid">' +
        '<div class="metric-card"><div class="metric-label"><span>账户总净资产（折合美元）</span></div><div class="metric-value sm">' +
          (totalNavUsd > 0 ? "$" + totalNavUsd.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 }) : "—") +
          '</div><div class="metric-meta">港币按 7.80 统一折算美元 · 模拟账户 ' + A.esc(paper?.masked_account_id || "未同步") + '</div></div>' +
        '<div class="metric-card"><div class="metric-label"><span>持仓浮动盈亏（折合美元）</span></div><div class="metric-value sm ' + (totalPnlUsd >= 0 ? "fin-up" : "fin-down") + '">' +
          (holdings.length ? (totalPnlUsd >= 0 ? "+$" : "-$") + Math.abs(totalPnlUsd).toFixed(2) : "—") +
          '</div><div class="metric-meta">共 ' + holdings.length + ' 只股票持仓（不含期权）</div></div>' +
        '<div class="metric-card"><div class="metric-label"><span>自动交易总开关</span></div><div class="metric-value sm">' +
          (isDryRun ? "DRY-RUN（只记录）" : "已允许模拟盘下单") +
          '</div><div class="metric-meta"><label style="display:flex;align-items:center;gap:6px;cursor:pointer;"><input type="checkbox" id="v4-toggle-live-paper" ' + (!isDryRun ? "checked" : "") + ' style="width:auto;min-height:auto;" /> 允许模拟盘下单（默认关闭）</label></div></div>' +
        '<div class="metric-card"><div class="metric-label"><span>最近回测收益 / 回撤</span></div><div class="metric-value sm">' +
          dash(m.cumulative_return_pct, "%") + " / " + dash(m.max_drawdown_pct, "%") +
          '</div><div class="metric-meta">成交 ' + A.esc(m.filled_orders_count ?? 0) + ' 笔 · 不可篡改审计 ' + A.esc(safety.audit_events_count) + ' 条</div></div>' +
      '</div>' +

      '<div class="card">' +
        '<div class="card-header"><h2 class="card-title">净值曲线（叠加买入持有基准）</h2></div>' +
        (hasSeries
          ? '<div class="chart-readout" id="v4-ov-readout"></div><div class="chart-surface"><canvas id="v4-ov-canvas"></canvas></div>'
          : A.emptyState("暂无净值曲线", "请前往「策略实验室」运行策略体检或回测。")) +
      '</div>' +

      '<div class="card">' +
        '<div class="card-header"><h2 class="card-title">当前持仓（港币/美元统一折算 USD）</h2></div>' +
        (holdings.length
          ? '<div class="table-wrap"><table><thead><tr><th>标的</th><th>股数</th><th>市值 (USD / 原币)</th><th>仓位占比</th><th>盈亏金额与比例</th></tr></thead><tbody>' + holdingRowsHtml + '</tbody></table></div>'
          : A.emptyState("暂无股票持仓", "模拟账户当前无股票持仓。")) +
      '</div>' +

      '<div class="card">' +
        '<div class="card-header"><h2 class="card-title">趋势判断与模拟下单闸门自测</h2></div>' +
        '<div style="display:flex;gap:10px;flex-wrap:wrap;align-items:center;">' +
          '<input id="v4-trend-sym" value="NVDA.US" style="max-width:140px;" aria-label="测试标的" />' +
          '<select id="v4-trend-strat" style="max-width:220px;"><option value="sma_crossover">双简单均线交叉 (sma_crossover)</option><option value="ema_crossover">双指数均线交叉 (ema_crossover)</option><option value="donchian_breakout">唐奇安通道突破 (donchian_breakout)</option></select>' +
          '<button class="btn btn-primary" type="button" id="v4-btn-trend-run">判断趋势并过风控闸门</button>' +
        '</div>' +
        '<div id="v4-trend-out" style="margin-top:12px;"></div>' +
      '</div>';

    if (hasSeries && window.AQTSCharts && window.AQTSCharts.createEquityView) {
      window.AQTSCharts.createEquityView({
        canvas: document.getElementById("v4-ov-canvas"),
        readoutEl: document.getElementById("v4-ov-readout"),
        dates: s.dates,
        series: [
          { label: "策略净值", values: s.nav, color: "#007AFF", width: 2.2 },
          { label: "买入持有基准", values: s.benchmark_nav || [], color: "#8E8E93", width: 1.5, dashed: true },
        ],
        drawdowns: [{ label: "回撤%", values: s.drawdown_pct || [], color: "#D97706" }],
        height: 280,
      });
    }

    const ksStop = document.getElementById("v4-btn-ks-stop");
    if (ksStop) {
      ksStop.onclick = async function () {
        await A.api("/api/v4/safety/kill-switch", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ reason: "OPERATOR_CLICKED_HOME_KILL_SWITCH" }),
        });
        A.toast("KillSwitch 已触发，一切自动下单已立即停止！", "warn");
        window.AQTSPages.dashboard(el);
      };
    }
    const ksReset = document.getElementById("v4-btn-ks-reset");
    if (ksReset) {
      ksReset.onclick = async function () {
        await A.api("/api/v4/safety/kill-switch/reset", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ confirmation: "CONFIRM_MANUAL_RESUME" }),
        });
        A.toast("KillSwitch 已人工解除", "ok");
        window.AQTSPages.dashboard(el);
      };
    }
    const toggleDry = document.getElementById("v4-toggle-live-paper");
    if (toggleDry) {
      toggleDry.onchange = async function () {
        await A.api("/api/v4/safety/policy", {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ dry_run: !toggleDry.checked }),
        });
        A.toast(toggleDry.checked ? "已开启模拟盘下单许可（仍强制经过风控层）" : "已切回 DRY-RUN（只记录不下单）", "ok");
        window.AQTSPages.dashboard(el);
      };
    }
    const trendBtn = document.getElementById("v4-btn-trend-run");
    if (trendBtn) {
      trendBtn.onclick = async function () {
        const outEl = document.getElementById("v4-trend-out");
        outEl.innerHTML = '<span class="muted">正在分析最新前复权行情趋势并经过风控闸门...</span>';
        try {
          const r = await A.api("/api/v4/trade/trend-check", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              symbol: document.getElementById("v4-trend-sym").value.trim(),
              strategy_id: document.getElementById("v4-trend-strat").value,
              operator_approved_strategy: true,
            }),
          });
          outEl.innerHTML =
            '<div class="banner banner-info">' +
            "<strong>" + A.esc(r.symbol) + "</strong>（最新交易日 " + A.esc(r.latest_date) + "，收盘 " + A.esc(r.latest_close) + "）：" +
            "趋势 <strong>" + A.esc(r.trend) + "</strong>（SMA5=" + A.esc(r.sma5) + " / SMA20=" + A.esc(r.sma20) + "），" +
            "策略信号 <strong>" + A.esc(r.signal_side) + "</strong>，建议动作 " + A.esc(r.proposed_action) + " " + A.esc(r.proposed_quantity) + " 股 → " +
            "风控裁决：<strong>" + A.esc(r.gate_decision) + "</strong>（批准 " + A.esc(r.approved_quantity) + " 股，dry_run=" + A.esc(r.dry_run) + "，已发券商=" + A.esc(r.dispatched_to_broker) + "）。" +
            "<div class='muted' style='font-size:12px;margin-top:4px;'>依据：" + A.esc((r.reasons || []).join("；")) + " · 审计ID: " + A.esc(r.audit_id) + "</div></div>";
        } catch (err) {
          outEl.innerHTML = '<div class="banner banner-warn">' + A.esc(err.message) + "</div>";
        }
      };
    }
  };

  /* ================= 2. AI 决策记录 ================= */
  window.AQTSPages.ai_decisions = async function renderAiDecisionsV4(el) {
    const data = await A.api("/api/v4/ai/decisions");
    if (!el.isConnected) return;
    const qs = data.quality_stats || {};
    const rows = data.decisions || [];

    el.innerHTML =
      '<div class="page-header"><div class="page-title-group"><h1 class="page-title">AI 决策记录</h1><p class="page-subtitle">每次 AI 决策、引用新闻、风控裁决与后验胜率全程可追溯（前端不可修改）</p></div></div>' +
      '<div class="banner banner-warn"><strong>重要说明：</strong>' + A.esc(data.dry_run_notice) + "</div>" +
      (qs.warning ? '<div class="banner banner-info">' + A.esc(qs.warning) + "</div>" : "") +
      '<div class="kpi-grid">' +
        '<div class="metric-card"><div class="metric-label"><span>累计决策次数</span></div><div class="metric-value sm">' + A.esc(qs.total_decisions ?? 0) + '</div><div class="metric-meta">已评估非观望样本 ' + A.esc(qs.scored_non_hold_decisions ?? 0) + ' / 100</div></div>' +
        '<div class="metric-card"><div class="metric-label"><span>高置信度 1日胜率</span></div><div class="metric-value sm">' + dash(qs.high_confidence_hit_rate_1d_pct, "%") + '</div></div>' +
        '<div class="metric-card"><div class="metric-label"><span>高置信度 5日胜率</span></div><div class="metric-value sm">' + dash(qs.high_confidence_hit_rate_5d_pct, "%") + '</div></div>' +
        '<div class="metric-card"><div class="metric-label"><span>高置信度 20日胜率</span></div><div class="metric-value sm">' + dash(qs.high_confidence_hit_rate_20d_pct, "%") + '</div></div>' +
      '</div>' +
      '<div class="card"><div class="card-header"><h2 class="card-title">历史决策流水</h2></div>' +
      (rows.length
        ? '<div class="table-wrap"><table><thead><tr><th>时间 (UTC)</th><th>标的 / 动作</th><th>置信度</th><th>理由与引用新闻</th><th>风控结果</th><th>是否成交</th></tr></thead><tbody>' +
          rows.map(function (r) {
            const links = (r.cited_urls || []).map(function (u) {
              return '<a href="' + A.esc(u) + '" target="_blank" rel="noopener noreferrer">新闻链接</a>';
            }).join(" · ");
            return (
              "<tr>" +
              "<td>" + A.esc(String(r.created_at_utc || "").slice(0, 19).replace("T", " ")) + "</td>" +
              "<td><strong>" + A.esc(r.symbol) + "</strong> · " + A.esc(String(r.action).toUpperCase()) + " (" + A.esc(r.quantity) + "股)</td>" +
              "<td>" + (Number(r.confidence || 0) * 100).toFixed(0) + "%</td>" +
              "<td>" + A.esc(r.reason) + (links ? "<div style='font-size:12px;margin-top:4px;'>" + links + "</div>" : "") + "</td>" +
              "<td><span class='badge " + (r.risk_passed ? "badge-ok" : "badge-warn") + "'>" + A.esc(r.risk_decision) + "</span><div class='muted' style='font-size:11px;'>" + A.esc((r.risk_reasons || []).join("；")) + "</div></td>" +
              "<td>" + (r.executed ? "已模拟成交" : (r.dry_run ? "仅记录 (dry-run)" : "未成交")) + "</td>" +
              "</tr>"
            );
          }).join("") +
          "</tbody></table></div>"
        : A.emptyState("暂无 AI 决策记录", "在「设置」配置 AI 模型与新闻来源后，系统会在美港股交易时段自动按频率记录 dry-run 决策。")) +
      "</div>";
  };

  /* ================= 3. 策略实验室（体检 + 16 策略中文目录 + AI 流水线） ================= */
  window.AQTSPages.strategy_lab = async function renderStrategyLabV4(el) {
    const [strategies, healthData, labData] = await Promise.all([
      A.api("/api/strategies"),
      A.api("/api/v4/health-check/runs"),
      A.api("/api/v4/lab/overview"),
    ]);
    if (!el.isConnected) return;

    const latestHealth = (healthData.runs || [])[0] || null;
    const iso = labData.sandbox_isolation || {};
    const paused = !!labData.settings?.ai_research_paused;

    el.innerHTML =
      '<div class="page-header">' +
        '<div class="page-title-group"><h1 class="page-title">策略实验室</h1><p class="page-subtitle">16 策略中文百科 · 多标的样本外体检（对比买入持有）· AI 策略四道关卡流水线</p></div>' +
        '<div class="page-actions" style="display:flex;gap:8px;flex-wrap:wrap;">' +
          '<button class="btn btn-primary" type="button" id="v4-btn-run-health">运行多标的样本外策略体检</button>' +
          '<button class="btn ' + (paused ? "btn-primary" : "btn-secondary") + '" type="button" id="v4-btn-toggle-ai-lab">' + (paused ? "恢复 AI 研究" : "暂停 AI 研究") + '</button>' +
        '</div>' +
      '</div>' +

      '<div class="card">' +
        '<div class="card-header"><div><h2 class="card-title">AI 策略研究流水线（四道关卡 + 内核沙箱）</h2>' +
        '<p class="muted" style="font-size:12px;margin-top:4px;">沙箱隔离：网络命名空间=' + (iso.network_namespace_isolated ? "已隔离" : "不支持") +
        " · 非 root 用户(nobody)=" + (iso.non_root_nobody_execution ? "已启用" : "否") +
        " · 前向模拟最低周期=" + A.esc(labData.settings?.forward_min_days || 90) + " 天 · 总试验数=" + A.esc(labData.total_trials || 0) + "</p></div></div>" +
        ((labData.strategies || []).length
          ? '<div class="table-wrap"><table><thead><tr><th>策略中文名</th><th>当前关卡</th><th>代码版本/哈希</th><th>市场逻辑与去重说明</th><th>结论/淘汰原因</th></tr></thead><tbody>' +
            labData.strategies.map(function (s) {
              return (
                "<tr><td><strong>" + A.esc(s.name_zh) + "</strong><div class='muted' style='font-size:11px;'>" + A.esc(s.strategy_id) + "</div></td>" +
                "<td><span class='badge badge-neutral'>" + A.esc(s.stage) + "</span></td>" +
                "<td>v" + A.esc(s.version_num) + " · <code>" + A.esc(s.code_hash) + "</code></td>" +
                "<td>" + A.esc(s.market_logic_zh) + "<div class='muted' style='font-size:11px;'>与已淘汰差异：" + A.esc(s.diff_from_eliminated) + "</div></td>" +
                "<td>" + A.esc(s.verdict_reason || "待运行") + "</td></tr>"
              );
            }).join("") +
            "</tbody></table></div>"
          : A.emptyState("流水线暂无 AI 提案策略", "系统已就绪：支持开发集(65%) → 一次性锁定验证集(35%) → 前向模拟盘(默认90天) 四道关卡。")) +
      '</div>' +

      '<div class="card" id="v4-health-card">' +
        '<div class="card-header"><h2 class="card-title">最近一次多标的样本外策略体检</h2></div>' +
        (latestHealth
          ? '<div class="banner banner-info">' + A.esc(latestHealth.trials_banner) + " · 体检标的数：" + A.esc(latestHealth.universe_count) + " 只</div>" +
            '<pre style="white-space:pre-wrap;font-size:13px;line-height:1.6;background:rgba(0,0,0,0.03);padding:12px;border-radius:8px;">' + A.esc(latestHealth.report_zh) + "</pre>" +
            '<div class="muted" style="font-size:12px;margin-top:6px;">策略组合结论：' + A.esc(latestHealth.portfolio_combination?.conclusion || "—") + "</div>"
          : A.emptyState("尚未运行多标的策略体检", "点击右上角「运行多标的样本外策略体检」，系统将对 30+ 只主流标的扣除手续费滑点后逐只对比买入持有。")) +
      '</div>' +

      '<div class="card">' +
        '<div class="card-header"><h2 class="card-title">16 个内置策略中文说明与真实默认参数（逐代码核对）</h2></div>' +
        '<div class="table-wrap"><table><thead><tr><th>策略（中文优先）</th><th>它在做什么 / 适用与风险行情</th><th>真实默认参数</th><th>可用状态</th></tr></thead><tbody>' +
        strategies.map(function (st) {
          const pHtml = (st.default_params || []).length
            ? st.default_params.map(function (p) {
                return "<div><code>" + A.esc(p.name) + "=" + A.esc(p.value) + "</code> <span class='muted'>" + A.esc(p.meaning) + "</span></div>";
              }).join("")
            : '<span class="muted">无额外参数</span>';
          return (
            "<tr>" +
            "<td title='" + A.esc(st.name + " (" + st.strategy_id + ")") + "'><strong>" + A.esc(st.name_zh || st.name) + "</strong><div class='muted' style='font-size:11px;'>" + A.esc(st.name) + " · <code>" + A.esc(st.strategy_id) + "</code></div></td>" +
            "<td><div>" + A.esc(st.what_it_does) + "</div><div class='muted' style='font-size:12px;margin-top:4px;'>✅ 适合：" + A.esc(st.best_regime) + "<br/>⚠️ 易亏：" + A.esc(st.risk_regime) + "</div></td>" +
            "<td style='font-size:12px;'>" + pHtml + "</td>" +
            "<td>" + (st.available ? '<span class="badge badge-ok">可用</span>' : '<span class="badge badge-warn">不可用</span><div class="muted" style="font-size:11px;">' + A.esc(st.unavailable_reason) + "</div>") + "</td>" +
            "</tr>"
          );
        }).join("") +
        "</tbody></table></div>" +
      '</div>';

    document.getElementById("v4-btn-toggle-ai-lab").onclick = async function () {
      await A.api("/api/v4/lab/settings", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ ai_research_paused: !paused }),
      });
      A.toast(!paused ? "已暂停 AI 研究" : "已恢复 AI 研究", "ok");
      window.AQTSPages.strategy_lab(el);
    };
    document.getElementById("v4-btn-run-health").onclick = async function () {
      const btn = document.getElementById("v4-btn-run-health");
      btn.disabled = true;
      btn.textContent = "正在体检 30+ 只标的（约需 1-2 分钟）...";
      try {
        await A.api("/api/v4/health-check/run", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ strategy_ids: ["sma_crossover", "ema_crossover", "donchian_breakout", "rsi_mean_reversion", "volatility_targeting"] }),
        });
        A.toast("多标的样本外策略体检完成！", "ok");
        window.AQTSPages.strategy_lab(el);
      } catch (err) {
        A.toast(err.message, "danger");
        btn.disabled = false;
        btn.textContent = "运行多标的样本外策略体检";
      }
    };
  };

  /* ================= 4. 设置 ================= */
  window.AQTSPages.settings = async function renderSettingsV4(el) {
    const [safety, aiCfg, adapters, alertCfg] = await Promise.all([
      A.api("/api/v4/safety/status"),
      A.api("/api/v4/ai/config"),
      A.api("/api/v4/ai/news-adapters"),
      A.api("/api/v4/safety/alerts/config").catch(() => ({ state: "unconfigured", label_zh: "未配置" })),
    ]);
    if (!el.isConnected) return;
    const pol = safety.policy || {};

    el.innerHTML =
      '<div class="page-header"><div class="page-title-group"><h1 class="page-title">系统设置</h1><p class="page-subtitle">所有密钥加密保存在服务端，前端仅显示末四位；风控参数仅人工可改，AI 不可修改</p></div></div>' +

      '<div class="card"><div class="card-header"><h2 class="card-title">1. AI 模型接入与预算</h2></div>' +
        '<div class="form-grid">' +
          '<label>接口类型<small class="muted">支持 OpenAI 兼容、Anthropic 或外部 Agent Webhook</small>' +
            '<select id="s-ai-type"><option value="openai_compatible"' + (aiCfg.provider_type === "openai_compatible" ? " selected" : "") + '>OpenAI 兼容接口</option><option value="anthropic"' + (aiCfg.provider_type === "anthropic" ? " selected" : "") + '>Anthropic Claude</option><option value="webhook"' + (aiCfg.provider_type === "webhook" ? " selected" : "") + '>外部 Agent Webhook</option></select></label>' +
          '<label>API 地址 (Base URL)<small class="muted">例如 api.openai.com/v1（含协议头）</small><input id="s-ai-url" value="' + A.esc(aiCfg.base_url || "") + '" /></label>' +
          '<label>模型名称<small class="muted">如 gpt-4o-mini / claude-3-5-sonnet</small><input id="s-ai-model" value="' + A.esc(aiCfg.model_name || "") + '" /></label>' +
          '<label>API Key（当前：' + A.esc(aiCfg.api_key_masked || "未填写") + '）<small class="muted">留空保持原密钥不变，永不明文回传</small><input id="s-ai-key" type="password" placeholder="输入新 Key 更新" /></label>' +
          '<label>每日调用预算上限（次）<small class="muted">超出后当天自动停止调用，防止产生意外费用（今日已用 ' + A.esc(aiCfg.today_usage_calls || 0) + ' 次）</small><input id="s-ai-budget" type="number" value="' + A.esc(aiCfg.daily_budget_calls || 50) + '" /></label>' +
          '<label>运行频率（分钟）<small class="muted">仅在美股/港股交易时段按此间隔运行，休市不跑</small><input id="s-ai-interval" type="number" value="' + A.esc(aiCfg.run_interval_minutes || 30) + '" /></label>' +
        '</div>' +
        '<div style="display:flex;gap:8px;margin-top:12px;">' +
          '<button class="btn btn-primary" type="button" id="s-save-ai">保存 AI 设置</button>' +
          '<button class="btn btn-secondary" type="button" id="s-test-ai">测试连接</button>' +
        '</div>' +
      '</div>' +

      '<div class="card"><div class="card-header"><h2 class="card-title">2. 硬性风控参数与做空开关（TRADING_MODE=paper 锁定）</h2></div>' +
        '<div class="form-grid">' +
          '<label>单只股票最大仓位占比<small class="muted">例如 0.25 表示单票不超过净资产 25%</small><input id="s-max-sym" value="' + A.esc(pol.max_single_symbol_weight || "0.25") + '" /></label>' +
          '<label>总仓位上限<small class="muted">不使用杠杆，例如 0.90 表示最高 90% 仓位</small><input id="s-max-tot" value="' + A.esc(pol.max_total_exposure_weight || "0.90") + '" /></label>' +
          '<label>单笔最大下单金额<small class="muted">超额自动按整手向下缩减</small><input id="s-max-ord" value="' + A.esc(pol.max_single_order_notional || "20000.00") + '" /></label>' +
          '<label>每日最大下单次数<small class="muted">超过次数当天拒绝新订单</small><input id="s-max-cnt" type="number" value="' + A.esc(pol.max_daily_orders || 20) + '" /></label>' +
          '<label>单日最大亏损熔断线<small class="muted">例如 0.03 表示日亏 3% 当天自动停机并报警</small><input id="s-max-loss" value="' + A.esc(pol.max_daily_loss_pct || "0.03") + '" /></label>' +
          '<label>做空仓位上限<small class="muted">仅在做空开关开启后生效（默认 0.20）</small><input id="s-max-short" value="' + A.esc(pol.max_short_exposure_weight || "0.20") + '" /></label>' +
        '</div>' +
        '<div style="display:flex;gap:18px;margin-top:12px;flex-wrap:wrap;">' +
          '<label style="display:flex;align-items:center;gap:6px;"><input type="checkbox" id="s-allow-short" ' + (pol.allow_short ? "checked" : "") + ' style="width:auto;min-height:auto;" /> 开启做空（默认关闭）</label>' +
          '<label style="display:flex;align-items:center;gap:6px;"><input type="checkbox" id="s-dry-run" ' + (pol.dry_run ? "checked" : "") + ' style="width:auto;min-height:auto;" /> 保持 DRY-RUN 模式（只记录不下单，推荐默认开启）</label>' +
        '</div>' +
        '<div style="margin-top:12px;"><button class="btn btn-primary" type="button" id="s-save-risk">保存风控设置</button></div>' +
      '</div>' +

      '<div class="card"><div class="card-header"><h2 class="card-title">3. 可插拔新闻与搜索来源（Tavily / Brave / Serper / NewsAPI / RSS）</h2></div>' +
        '<div style="display:flex;gap:8px;flex-wrap:wrap;margin-bottom:12px;">' +
          '<select id="s-na-type" style="max-width:140px;"><option value="tavily">Tavily</option><option value="brave">Brave Search</option><option value="serper">Serper</option><option value="newsapi">NewsAPI</option><option value="rss">RSS 订阅</option></select>' +
          '<input id="s-na-name" placeholder="来源名称" style="max-width:160px;" />' +
          '<input id="s-na-url" placeholder="RSS URL（非 RSS 可留空）" style="max-width:220px;" />' +
          '<input id="s-na-key" type="password" placeholder="API Key（RSS 留空）" style="max-width:180px;" />' +
          '<button class="btn btn-secondary" type="button" id="s-add-na">添加来源</button>' +
        '</div>' +
        (adapters.length
          ? '<div class="table-wrap"><table><thead><tr><th>名称</th><th>类型</th><th>密钥（脱敏）</th><th>状态</th><th>操作</th></tr></thead><tbody>' +
            adapters.map(function (a) {
              return "<tr><td>" + A.esc(a.name) + "</td><td>" + A.esc(a.adapter_type) + "</td><td>" + A.esc(a.api_key_masked || "—") + "</td><td>" + (a.enabled ? "已启用" : "已停用") + "</td><td><button class='btn btn-secondary btn-sm v4-test-na' data-id='" + A.esc(a.adapter_id) + "'>测试连接</button> <button class='btn btn-danger btn-sm v4-del-na' data-id='" + A.esc(a.adapter_id) + "'>删除</button></td></tr>";
            }).join("") +
            "</tbody></table></div>"
          : '<p class="muted">暂未配置新闻适配器。</p>') +
      '</div>' +

      '<div class="card"><div class="card-header"><h2 class="card-title">4. 告警通知渠道（Telegram · 服务端加密存储 + 双重鉴权）</h2></div>' +
        '<div class="banner ' + (alertCfg.state === "ok" ? "banner-info" : "banner-warn") + '" style="margin-bottom:12px;">' +
          '<strong>状态：' + A.esc(alertCfg.label_zh || "未配置") + '</strong> · ' +
          A.esc(alertCfg.conflict_note || "设置页加密配置优先于环境变量兜底") +
          (alertCfg.last_test_at_utc ? (' · 最近测试：' + A.esc(String(alertCfg.last_test_at_utc).slice(0, 19).replace("T", " "))) : "") +
        '</div>' +
        '<div class="form-grid">' +
          '<label>Telegram Bot Token（当前：' + A.esc(alertCfg.bot_token_masked || "未填写") + '）<small class="muted">服务端主密钥 Fernet 加密存储；留空保持原值，永不明文回传</small><input id="s-tg-token" type="password" autocomplete="new-password" placeholder="输入新的 Bot Token" /></label>' +
          '<label>Telegram Chat ID（当前：' + A.esc(alertCfg.chat_id_masked || "未填写") + '）<small class="muted">修改目标时将先向旧目标发送变更告警通知</small><input id="s-tg-chat" type="text" autocomplete="off" placeholder="例如 -1001234567890" /></label>' +
          '<label>管理操作口令（必填 · 连续 5 次错误锁定 15 分钟）<small class="muted">仅服务端 scrypt 校验，前端与本地存储均不保存</small><input id="s-tg-admin-pwd" type="password" autocomplete="off" placeholder="每次保存或测试时手动输入" /></label>' +
        '</div>' +
        '<div style="display:flex;gap:8px;margin-top:12px;flex-wrap:wrap;">' +
          '<button class="btn btn-primary" type="button" id="s-save-alert">保存告警配置</button>' +
          '<button class="btn btn-secondary" type="button" id="s-test-alert">发送测试告警</button>' +
        '</div>' +
      '</div>';

    document.getElementById("s-save-ai").onclick = async function () {
      const body = {
        provider_type: document.getElementById("s-ai-type").value,
        base_url: document.getElementById("s-ai-url").value.trim(),
        model_name: document.getElementById("s-ai-model").value.trim(),
        daily_budget_calls: Number(document.getElementById("s-ai-budget").value),
        run_interval_minutes: Number(document.getElementById("s-ai-interval").value),
      };
      const k = document.getElementById("s-ai-key").value.trim();
      if (k) body.api_key = k;
      await A.api("/api/v4/ai/config", { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
      A.toast("AI 设置已加密保存", "ok");
      window.AQTSPages.settings(el);
    };
    document.getElementById("s-test-ai").onclick = async function () {
      const r = await A.api("/api/v4/ai/config/test", { method: "POST" });
      A.toast(r.ok ? "连接成功：" + r.detail : "连接失败：" + r.detail, r.ok ? "ok" : "warn");
    };
    document.getElementById("s-save-risk").onclick = async function () {
      await A.api("/api/v4/safety/policy", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          max_single_symbol_weight: document.getElementById("s-max-sym").value.trim(),
          max_total_exposure_weight: document.getElementById("s-max-tot").value.trim(),
          max_single_order_notional: document.getElementById("s-max-ord").value.trim(),
          max_daily_orders: Number(document.getElementById("s-max-cnt").value),
          max_daily_loss_pct: document.getElementById("s-max-loss").value.trim(),
          max_short_exposure_weight: document.getElementById("s-max-short").value.trim(),
          allow_short: document.getElementById("s-allow-short").checked,
          dry_run: document.getElementById("s-dry-run").checked,
        }),
      });
      A.toast("风控参数已保存并记入不可篡改审计日志", "ok");
      window.AQTSPages.settings(el);
    };
    document.getElementById("s-add-na").onclick = async function () {
      await A.api("/api/v4/ai/news-adapters", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          adapter_type: document.getElementById("s-na-type").value,
          name: document.getElementById("s-na-name").value.trim() || document.getElementById("s-na-type").value,
          endpoint_url: document.getElementById("s-na-url").value.trim(),
          api_key: document.getElementById("s-na-key").value.trim(),
          enabled: true,
        }),
      });
      A.toast("新闻来源已添加", "ok");
      window.AQTSPages.settings(el);
    };
    el.querySelectorAll(".v4-test-na").forEach(function (b) {
      b.onclick = async function () {
        const r = await A.api("/api/v4/ai/news-adapters/" + encodeURIComponent(b.dataset.id) + "/test", { method: "POST" });
        A.toast(r.ok ? "测试成功，抓取 " + r.items_fetched + " 条" : "测试失败：" + JSON.stringify(r.errors), r.ok ? "ok" : "warn");
      };
    });
    el.querySelectorAll(".v4-del-na").forEach(function (b) {
      b.onclick = async function () {
        await A.api("/api/v4/ai/news-adapters/" + encodeURIComponent(b.dataset.id), { method: "DELETE" });
        A.toast("已删除来源", "ok");
        window.AQTSPages.settings(el);
      };
    });
    const saveAlertBtn = document.getElementById("s-save-alert");
    if (saveAlertBtn) {
      saveAlertBtn.onclick = async function () {
        const tokEl = document.getElementById("s-tg-token");
        const chatEl = document.getElementById("s-tg-chat");
        const pwdEl = document.getElementById("s-tg-admin-pwd");
        try {
          await A.api("/api/v4/safety/alerts/config", {
            method: "PUT",
            headers: { "Content-Type": "application/json", "X-AQTS-CSRF": "1" },
            body: JSON.stringify({
              bot_token: tokEl.value.trim(),
              chat_id: chatEl.value.trim(),
              operator_password: pwdEl.value,
            }),
          });
          A.toast("Telegram 告警配置已加密保存，请点击发送测试告警验通", "ok");
          window.AQTSPages.settings(el);
        } finally {
          tokEl.value = "";
          pwdEl.value = "";
        }
      };
    }
    const testAlertBtn = document.getElementById("s-test-alert");
    if (testAlertBtn) {
      testAlertBtn.onclick = async function () {
        const pwdEl = document.getElementById("s-tg-admin-pwd");
        try {
          const r = await A.api("/api/v4/safety/alerts/test", {
            method: "POST",
            headers: { "Content-Type": "application/json", "X-AQTS-CSRF": "1" },
            body: JSON.stringify({ operator_password: pwdEl.value }),
          });
          A.toast(
            r.delivered ? "Telegram 测试告警发送成功" : ("发送失败：" + (r.error || "请检查网络与配置")),
            r.delivered ? "ok" : "warn"
          );
          window.AQTSPages.settings(el);
        } finally {
          pwdEl.value = "";
        }
      };
    }
  };

  /* ================= 5. 日志（不可篡改审计日志 + 系统日志） ================= */
  window.AQTSPages.logs = async function renderLogsV4(el) {
    const aud = await A.api("/api/v4/safety/audit?limit=100");
    if (!el.isConnected) return;
    const events = aud.events || [];
    el.innerHTML =
      '<div class="page-header"><div class="page-title-group"><h1 class="page-title">系统与安全审计日志</h1><p class="page-subtitle">底层 SQLite 触发器禁止修改/删除 + SHA-256 哈希链校验：' +
        (aud.chain_valid ? '<span class="badge badge-ok">哈希链完整 (' + aud.total_events + ' 条)</span>' : '<span class="badge badge-warn">哈希链异常</span>') +
      '</p></div></div>' +
      '<div class="card"><div class="card-header"><h2 class="card-title">最近 100 条安全/风控/告警记录</h2></div>' +
      (events.length
        ? '<div class="table-wrap"><table><thead><tr><th>时间 (UTC)</th><th>类型</th><th>级别</th><th>触发者</th><th>详情</th></tr></thead><tbody>' +
          events.map(function (ev) {
            return (
              "<tr><td>" + A.esc(String(ev.created_at_utc || "").slice(0, 19).replace("T", " ")) + "</td>" +
              "<td><code>" + A.esc(ev.event_type) + "</code></td>" +
              "<td><span class='badge " + (ev.severity === "ALERT" ? "badge-warn" : "badge-neutral") + "'>" + A.esc(ev.severity) + "</span></td>" +
              "<td>" + A.esc(ev.actor) + "</td>" +
              "<td style='font-size:12px;'><code>" + A.esc(JSON.stringify(ev.payload)) + "</code></td></tr>"
            );
          }).join("") +
          "</tbody></table></div>"
        : A.emptyState("暂无审计日志", "系统触发风控评估、KillSwitch 或设置变更后将自动持久化记录于此。")) +
      "</div>";
  };
})();
