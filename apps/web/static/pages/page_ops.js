/* AQTS Pages: Portfolio, Risk, Local Simulation OMS, V2 AI Research & Adapters, Scheduler, Settings */
window.AQTSPages = window.AQTSPages || {};

(function () {
  "use strict";
  const A = window.AQTS;
  const I = window.AQTSIcons;

  const HK_KNOWN_LOTS = {
    "5.HK": 400,
    "1810.HK": 200,
    "3033.HK": 200,
    "9618.HK": 50,
    "1211.HK": 500,
    "2318.HK": 500,
    "9999.HK": 100,
    "700.HK": 100,
    "9988.HK": 100,
    "3690.HK": 100,
    "9888.HK": 50,
  };

  function resolveClientHkLotSize(symbol) {
    const up = String(symbol || "").trim().toUpperCase();
    const m = /^0*(\d+)\.HK$/.exec(up);
    const canon = m ? String(Number(m[1])) + ".HK" : up;
    return HK_KNOWN_LOTS[canon] || 100;
  }

  function validateOrderQuantity(rawValue, market, symbol) {
    const raw = String(rawValue ?? "").trim();
    if (!/^[1-9]\d*$/.test(raw)) {
      return { ok: false, message: "数量必须为正整数（禁止小数、0、负数或科学计数法）。" };
    }
    const qty = Number(raw);
    if (!Number.isSafeInteger(qty) || qty <= 0) {
      return { ok: false, message: "数量超出安全正整数范围。" };
    }
    if (String(market || "").toUpperCase() === "HK") {
      const lotSize = resolveClientHkLotSize(symbol);
      if (qty % lotSize !== 0) {
        return {
          ok: false,
          message: "港股 (HK) 下单数量必须为 " + lotSize + " 股的整数倍。",
        };
      }
    }
    return { ok: true, quantity: qty };
  }

  function formatPctText(val) {
    const num = A.parseFiniteNumber(val);
    return num === null ? "N/A" : A.formatNum(num) + "%";
  }

  window.AQTSPages.portfolio = async function renderPortfolio(el) {
    const history = await A.api("/api/portfolio/history");
    const realSyms = A.state.watchlist.filter(function (w) { return w.source && w.source !== "SYNTHETIC"; }).slice(0, 4).map(function (w) { return w.symbol; });
    const defaultPortSyms = realSyms.length >= 2 ? realSyms.join(",") : "SYN_AAPL.US,SYN_MSFT.US,SYN_SPY.US";
    el.innerHTML =
      '<div class="page-header"><div class="page-title-group"><h1 class="page-title">投资组合优化与相关性分析</h1><p class="page-subtitle">严格执行单资产权重硬上限与现金保留约束可行性检查</p></div></div>' +
      '<div class="page-guide-bar"><strong>为什么做组合配置？</strong> 把低相关资产（如科技股 + 长债 ETF <code>TLT.US</code>）放一起，点击「执行组合优化」计算风险平价/最小方差权重，观察预期年化波动率是否低于等权基准。</div>' +
      '<div class="card">' +
        '<div class="card-header"><h2 class="card-title">组合优化配置</h2></div>' +
        '<div class="form-row">' +
          '<div class="field" style="min-width:260px;flex:1;"><label for="port-syms">组合标的（逗号分隔）</label><input id="port-syms" type="text" value="' + A.esc(defaultPortSyms) + '" /></div>' +
          '<div class="field"><label for="port-method">优化方法</label><select id="port-method"><option value="RISK_PARITY">RISK_PARITY (风险平价)</option><option value="EQUAL_WEIGHT">EQUAL_WEIGHT (等权)</option><option value="MIN_VARIANCE">MIN_VARIANCE (最小方差)</option><option value="MEAN_VARIANCE">MEAN_VARIANCE (均值方差)</option></select></div>' +
          '<div class="field"><label for="port-cap">单资产硬上限</label><input id="port-cap" type="number" step="0.05" min="0.1" max="1" value="0.6" /></div>' +
          '<label class="checkbox-label"><input id="port-cash" type="checkbox" checked /> 允许保留现金</label>' +
          '<button class="btn btn-primary" type="button" id="btn-port-run">执行组合优化</button>' +
        "</div>" +
      "</div>" +
      '<div id="port-out"></div>' +
      (history.length
        ? '<div class="card"><div class="card-header"><h2 class="card-title">历史优化记录（' + history.length + " 次）</h2></div>" +
          '<div class="table-wrap"><table class="data-table"><thead><tr><th>方法</th><th>标的</th><th class="num">预期年化波动%</th><th class="num">现金权重%</th></tr></thead><tbody>' +
          history.slice(0, 6).map(function (h) {
            const cw = A.parseFiniteNumber(h.cash_weight);
            const cwText = cw === null ? "N/A" : (cw * 100).toFixed(2) + "%";
            return "<tr><td><strong>" + A.esc(h.method) + "</strong></td><td>" + A.esc((h.symbols || Object.keys(h.weights || {})).join(", ")) + '</td><td class="num">' + A.formatNum(h.expected_annual_vol_pct) + '</td><td class="num">' + cwText + "</td></tr>";
          }).join("") +
          "</tbody></table></div></div>"
        : "");

    document.getElementById("btn-port-run").onclick = async function () {
      const out = document.getElementById("port-out");
      out.innerHTML = A.loadingState("正在计算组合权重与相关性矩阵...");
      try {
        const syms = document.getElementById("port-syms").value.split(",").map(function (s) { return s.trim(); }).filter(Boolean);
        const res = await A.api("/api/portfolio/optimize", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            symbols: syms,
            method: document.getElementById("port-method").value,
            max_single_weight: parseFloat(document.getElementById("port-cap").value),
            allow_cash_remainder: document.getElementById("port-cash").checked,
          }),
        });
        const cwNum = A.parseFiniteNumber(res.cash_weight);
        const cashPct = cwNum === null ? "N/A" : (cwNum * 100).toFixed(2);
        const corrSyms = Object.keys(res.correlation_matrix || {});
        const bars = Object.entries(res.weights || {}).map(function (pair) {
          const wNum = A.parseFiniteNumber(pair[1]);
          const pct = wNum === null ? "0.00" : (wNum * 100).toFixed(2);
          const labelPct = wNum === null ? "N/A" : pct + "%";
          return '<div class="bar-row"><div class="bar-label">' + A.esc(pair[0]) + '</div><div class="bar-track"><div class="bar-fill" style="width:' + pct + '%;"></div></div><div class="bar-pct">' + labelPct + "</div></div>";
        }).join("");
        out.innerHTML =
          '<div class="kpi-grid">' +
            '<div class="metric-card"><div class="metric-label"><span>优化方法</span></div><div class="metric-value sm">' + A.esc(res.method) + "</div></div>" +
            '<div class="metric-card"><div class="metric-label"><span>预期年化波动率</span></div><div class="metric-value sm">' + formatPctText(res.expected_annual_vol_pct) + "</div></div>" +
            '<div class="metric-card"><div class="metric-label"><span>等权基准波动率</span></div><div class="metric-value sm">' + formatPctText(res.equal_weight_vol_pct) + "</div></div>" +
            '<div class="metric-card"><div class="metric-label"><span>未配置现金比例</span></div><div class="metric-value sm">' + (cashPct === "N/A" ? "N/A" : cashPct + "%") + "</div></div>" +
          "</div>" +
          '<div class="grid-2col">' +
            '<div class="card"><div class="card-header"><h2 class="card-title">目标资产权重</h2></div>' + bars +
              (cwNum !== null && cwNum > 0 ? '<div class="bar-row"><div class="bar-label">CASH (现金)</div><div class="bar-track"><div class="bar-fill" style="width:' + cashPct + '%;background:var(--status-ok);"></div></div><div class="bar-pct">' + cashPct + "%</div></div>" : "") +
            "</div>" +
            '<div class="card"><div class="card-header"><h2 class="card-title">资产相关性矩阵</h2></div>' +
              '<div class="table-wrap"><table class="data-table"><thead><tr><th>标的</th>' + corrSyms.map(function (s) { return '<th class="num">' + A.esc(s) + "</th>"; }).join("") + "</tr></thead><tbody>" +
              corrSyms.map(function (r) {
                return "<tr><td><strong>" + A.esc(r) + "</strong></td>" + corrSyms.map(function (c) { return '<td class="num">' + A.formatNum(res.correlation_matrix[r][c]) + "</td>"; }).join("") + "</tr>";
              }).join("") +
              "</tbody></table></div></div>" +
          "</div>";
        A.toast("组合优化完成", "ok");
      } catch (e) {
        out.innerHTML = A.errorState(e);
      }
    };
  };

  window.AQTSPages.risk = async function renderRisk(el) {
    const r = await A.api("/api/risk/rules");
    if (!el.isConnected) return;
    const lim = r.limits;
    const maxSinglePosNum = A.parseFiniteNumber(lim.max_single_position_weight);
    el.innerHTML =
      '<div class="page-header"><div class="page-title-group"><h1 class="page-title">风险管理与合规审计</h1><p class="page-subtitle">硬性金融风控规则由独立风险引擎强制执行，前端仅展示与预检，不可放宽限制</p></div></div>' +
      '<div class="page-guide-bar"><strong>硬风控铁律：</strong> 单笔、单票、总敞口、单日亏损与最大回撤阈值均由后端不可绕过风控引擎强制锁定，策略与 AI 研究模块无权修改。可用下方模拟器测试超大单拦截。</div>' +
      '<div class="kpi-grid">' +
        '<div class="metric-card"><div class="metric-label"><span>单笔最大名义金额</span></div><div class="metric-value sm">' + A.esc(lim.max_single_order_notional || "N/A") + "</div></div>" +
        '<div class="metric-card"><div class="metric-label"><span>单标的最大仓位</span></div><div class="metric-value sm">' + (maxSinglePosNum === null ? "N/A" : (maxSinglePosNum * 100).toFixed(0) + "%") + "</div></div>" +
        '<div class="metric-card"><div class="metric-label"><span>单日亏损硬熔断</span></div><div class="metric-value sm fin-down">-' + A.esc(lim.max_daily_loss_pct) + "%</div></div>" +
        '<div class="metric-card"><div class="metric-label"><span>最大回撤硬熔断</span></div><div class="metric-value sm fin-down">-' + A.esc(lim.max_drawdown_pct) + "%</div></div>" +
        '<div class="metric-card"><div class="metric-label"><span>KillSwitch 状态</span></div><div class="metric-value sm ' + (r.kill_switch_active ? "fin-down" : "fin-up") + '">' + (r.kill_switch_active ? "已激活" : "正常") + "</div></div>" +
      "</div>" +
      '<div class="card">' +
        '<div class="card-header"><h2 class="card-title">盘前风控预检模拟器</h2></div>' +
        '<div class="form-row">' +
          '<div class="field"><label for="rk-sym">标的</label><input id="rk-sym" type="text" value="SYN_AAPL.US" /></div>' +
          '<div class="field"><label for="rk-qty">数量</label><input id="rk-qty" type="text" inputmode="numeric" value="50" /></div>' +
          '<div class="field"><label for="rk-px">委托参考价</label><input id="rk-px" type="text" value="200.00" /></div>' +
          '<button class="btn btn-primary" type="button" id="btn-rk-eval">执行盘前风控校验</button>' +
        "</div>" +
        '<div id="rk-eval-out" style="margin-top:12px;"></div>' +
      "</div>" +
      '<div class="card"><div class="card-header"><h2 class="card-title">近期风控与熔断审计日志</h2></div>' +
        (r.recent_events.length === 0
          ? A.emptyState("暂无风控拦截或熔断事件", "系统运行期间所有被拦截订单与熔断记录均会持久化归档。")
          : '<div class="table-wrap"><table class="data-table"><thead><tr><th>时间 (UTC)</th><th>事件类型</th><th>详情</th></tr></thead><tbody>' +
            r.recent_events.map(function (ev) {
              return '<tr><td>' + A.esc(ev.timestamp_utc) + '</td><td><span class="status-pill status-warn">' + A.esc(ev.event_type) + "</span></td><td><code>" + A.esc(JSON.stringify(ev.detail)) + "</code></td></tr>";
            }).join("") +
            "</tbody></table></div>") +
      "</div>";

    let rkInFlight = false;
    const rkBtn = document.getElementById("btn-rk-eval");
    rkBtn.onclick = async function () {
      if (rkInFlight) return;
      const box = document.getElementById("rk-eval-out");
      const sym = document.getElementById("rk-sym").value.trim();
      const mkt = sym.toUpperCase().endsWith(".HK") ? "HK" : "US";
      const qtyRaw = document.getElementById("rk-qty").value;
      const pxRaw = document.getElementById("rk-px").value.trim();

      const qCheck = validateOrderQuantity(qtyRaw, mkt, sym);
      if (!qCheck.ok) {
        box.innerHTML = A.errorState(new Error(qCheck.message));
        return;
      }
      const pxNum = A.parseFiniteNumber(pxRaw);
      if (pxNum === null || pxNum <= 0) {
        box.innerHTML = A.errorState(new Error("委托参考价必须为大于 0 的有效数字。"));
        return;
      }

      rkInFlight = true;
      rkBtn.disabled = true;
      try {
        const res = await A.api("/api/risk/evaluate", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            symbol: sym,
            market: mkt,
            quantity: qCheck.quantity,
            price: pxRaw,
          }),
        });
        box.innerHTML =
          '<div class="disclosure-banner ' + (res.approved ? "disclosure-ok" : "disclosure-danger") + '"><div><strong>' +
          (res.approved ? "风控通过" : "风控拦截") + "</strong> (" + A.esc(res.reason_code) + ")：" + A.esc(res.detail) + "</div></div>";
      } catch (e) {
        box.innerHTML = A.errorState(e);
      } finally {
        rkInFlight = false;
        rkBtn.disabled = false;
      }
    };
  };

  window.AQTSPages.sim = async function renderSim(el) {
    const [acc, val, paStatus] = await Promise.all([
      A.api("/api/sim/account"),
      A.api("/api/sim/valuation"),
      A.api("/api/paper-auto/status").catch(function () { return null; }),
    ]);
    if (!el.isConnected) return;
    const posEntries = Object.entries(acc.positions || {});
    const paCfg = (paStatus && paStatus.config) || {};
    const paHealth = (paStatus && paStatus.sidecar_health) || {};
    const paStats = (paStatus && paStatus.gateway_stats) || {};
    const paArmed = Boolean(paCfg.armed && !paCfg.kill_switch_active);
    const paVerified = Boolean(paHealth.paper_sandbox_verified);
    const paStrategies = [
      ["sma_crossover", "双均线交叉 (SMA Crossover)"],
      ["ema_crossover", "指数均线交叉 (EMA Crossover)"],
      ["ma_macd", "均线 + MACD (MA MACD)"],
      ["rsi_mean_reversion", "RSI 均值回归 (RSI Mean Reversion)"],
      ["donchian_breakout", "唐奇安通道突破 (Donchian Breakout)"],
      ["bollinger_reversion", "布林带回归 (Bollinger Reversion)"],
      ["momentum_rotation", "动量轮动 (Momentum Rotation)"],
    ];
    const paRuns = (paStatus && paStatus.recent_runs) || [];
    const paOrders = (paStatus && paStatus.recent_orders) || [];
    const paSectionHtml = paStatus
      ? '<div class="card" id="paper-auto-console">' +
          '<div class="card-header">' +
            '<h2 class="card-title">长桥模拟盘全自动下单控制台 (BROKER_PAPER · ' + A.esc(paHealth.masked_account_id || "lb_papertrading_****0000") + ')</h2>' +
            '<div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center;">' +
              '<span class="status-pill ' + (paVerified ? "status-ok" : "status-warn") + '">' + (paVerified ? "PAPER SANDBOX VERIFIED (" + A.esc(paHealth.region || "HK") + ")" : "SIDECAR OFFLINE") + '</span>' +
              '<span class="status-pill ' + (paArmed ? "status-ok" : "status-danger") + '" id="pa-state-pill">' + (paArmed ? "全自动运行中 (ARMED)" : "已暂停 / KILL-SWITCH") + '</span>' +
              '<span class="status-pill status-neutral">LIVE/REAL 永久禁止</span>' +
            '</div>' +
          '</div>' +
          '<div class="disclosure-banner ' + (paArmed ? "disclosure-ok" : "disclosure-warn") + '" role="note">' + I.icon("alert", 18) +
            '<div><strong>长桥模拟盘硬风控声明</strong>：仅连接服务端验签通过的 <code>lb_papertrading</code> 沙盒通道；仅允许 <strong>LIMIT 限价单</strong>、<strong>常规交易时段 (RTH)</strong>、<strong>正股持仓池</strong>；严禁期权/衍生品、融资、做空与实盘。默认暂停，需人工点击「启动全自动下单」生效。</div>' +
          '</div>' +
          '<div class="kpi-grid" style="margin-top:12px;">' +
            '<div class="metric-card"><div class="metric-label"><span>巡检周期</span></div><div class="metric-value sm">' + A.esc(String(paCfg.interval_seconds || 300)) + ' 秒</div></div>' +
            '<div class="metric-card"><div class="metric-label"><span>单笔 / 累计上限</span></div><div class="metric-value sm">' + A.esc(String(paCfg.max_order_notional || "20000")) + ' / ' + A.esc(String(paCfg.max_cumulative_notional || "100000")) + '</div></div>' +
            '<div class="metric-card"><div class="metric-label"><span>在途挂单 / 上限</span></div><div class="metric-value sm">' + A.esc(String(paStats.open_order_count || 0)) + ' / ' + A.esc(String(paCfg.max_open_orders || 10)) + '</div></div>' +
            '<div class="metric-card"><div class="metric-label"><span>已用累计名义额</span></div><div class="metric-value sm">' + A.esc(String(paStats.cumulative_notional || "0")) + '</div></div>' +
          '</div>' +
          '<div class="form-row" style="margin-top:12px;">' +
            '<button class="btn btn-primary" type="button" id="btn-pa-arm">启动全自动下单</button>' +
            '<button class="btn btn-secondary" type="button" id="btn-pa-disarm">暂停自动下单</button>' +
            '<button class="btn btn-danger" type="button" id="btn-pa-kill">一键熔断 Kill-Switch</button>' +
            '<button class="btn btn-secondary" type="button" id="btn-pa-sync">同步模拟盘持仓标的</button>' +
            '<button class="btn btn-secondary" type="button" id="btn-pa-dry">立即巡检一次（演练）</button>' +
          '</div>' +
          '<div class="form-row" style="margin-top:12px;">' +
            '<div class="field"><label for="pa-strategy">执行策略</label><select id="pa-strategy">' +
              paStrategies.map(function (st) {
                return '<option value="' + A.esc(st[0]) + '"' + (paCfg.strategy_id === st[0] ? " selected" : "") + '>' + A.esc(st[1]) + '</option>';
              }).join("") +
            '</select></div>' +
            '<div class="field"><label for="pa-interval">巡检间隔(秒)</label><input id="pa-interval" type="number" min="60" max="3600" value="' + A.esc(String(paCfg.interval_seconds || 300)) + '" /></div>' +
            '<div class="field"><label for="pa-target-notional">单笔目标下单额</label><input id="pa-target-notional" type="text" value="' + A.esc(String(paCfg.order_notional_target || "5000")) + '" /></div>' +
            '<div class="field"><label for="pa-max-order">单笔上限</label><input id="pa-max-order" type="text" value="' + A.esc(String(paCfg.max_order_notional || "20000")) + '" /></div>' +
            '<div class="field"><label for="pa-max-cum">累计上限</label><input id="pa-max-cum" type="text" value="' + A.esc(String(paCfg.max_cumulative_notional || "100000")) + '" /></div>' +
            '<div class="field"><label for="pa-max-open">最大在途单</label><input id="pa-max-open" type="number" min="1" max="50" value="' + A.esc(String(paCfg.max_open_orders || 10)) + '" /></div>' +
            '<div class="field"><label for="pa-max-loss">日亏熔断比例</label><input id="pa-max-loss" type="text" value="' + A.esc(String(paCfg.max_daily_loss_pct || "0.03")) + '" /></div>' +
          '</div>' +
          '<div class="form-row" style="margin-top:8px;">' +
            '<div class="field" style="flex:1;min-width:260px;"><label for="pa-symbols">允许自动下单正股标的池（逗号分隔，自动排除期权）</label><input id="pa-symbols" type="text" value="' + A.esc((paCfg.allowed_symbols || []).join(", ")) + '" /></div>' +
            '<button class="btn btn-secondary" type="button" id="btn-pa-save">保存风控与策略配置</button>' +
          '</div>' +
          '<div id="pa-msg" style="margin-top:10px;"></div>' +
          (paRuns.length
            ? '<div style="margin-top:12px;"><h3 style="font-size:13px;margin:0 0 6px;">最近巡检记录</h3><div class="table-wrap"><table class="data-table"><thead><tr><th>巡检 ID</th><th>时间 (UTC)</th><th>策略</th><th>模式</th><th>状态</th><th class="num">评估/下单/跳过/拦截</th></tr></thead><tbody>' +
              paRuns.slice(0, 5).map(function (r) {
                return '<tr><td><code>' + A.esc(r.run_id) + '</code></td><td>' + A.esc((r.started_at_utc || "").slice(0, 19)) + '</td><td>' + A.esc(r.strategy_id) + '</td><td>' + (r.dry_run ? "演练" : "自动") + '</td><td><span class="status-pill status-neutral">' + A.esc(r.status) + '</span></td><td class="num">' + r.evaluated_count + " / " + r.submitted_count + " / " + r.skipped_count + " / " + r.rejected_count + '</td></tr>';
              }).join("") +
              '</tbody></table></div></div>'
            : "") +
          (paOrders.length
            ? '<div style="margin-top:12px;"><h3 style="font-size:13px;margin:0 0 6px;">模拟盘自动委托记录</h3><div class="table-wrap"><table class="data-table"><thead><tr><th>券商单号</th><th>标的</th><th>方向</th><th class="num">数量</th><th class="num">限价</th><th>状态</th><th>说明</th></tr></thead><tbody>' +
              paOrders.slice(0, 10).map(function (o) {
                return '<tr><td><code>' + A.esc(o.broker_order_id || o.intent_id) + '</code></td><td><strong>' + A.esc(o.symbol) + '</strong></td><td>' + A.esc(o.side) + '</td><td class="num">' + A.esc(String(o.quantity)) + '</td><td class="num">' + A.esc(String(o.limit_price)) + '</td><td><span class="status-pill ' + (o.status === "REJECTED" ? "status-danger" : "status-ok") + '">' + A.esc(o.status) + '</span></td><td>' + A.esc(o.message) + '</td></tr>';
              }).join("") +
              '</tbody></table></div></div>'
            : "") +
        '</div>'
      : "";
    el.innerHTML =
      '<div class="page-header"><div class="page-title-group"><h1 class="page-title">模拟账户与长桥 Paper 自动交易</h1><p class="page-subtitle">本地 SQLite 模拟账本 + 长桥 HK 模拟盘沙盒 (lb_papertrading_****0000) · 严禁任何实盘交易</p></div>' +
      '<div class="page-actions"><span class="status-pill status-warn"><span class="status-dot" aria-hidden="true"></span>PAPER / LOCAL SIM ONLY</span></div></div>' +
      paSectionHtml +
      '<div class="disclosure-banner disclosure-warn" role="note">' + I.icon("alert", 18) +
        "<div><strong>LOCAL SIMULATION 隔离声明</strong>：本页面仅操作本机 SQLite 虚拟模拟账本，无外部券商连接、无实盘路由、不产生真实资金变动。</div></div>" +
      '<div class="kpi-grid">' +
        '<div class="metric-card"><div class="metric-label"><span>USD 虚拟现金</span><span class="status-pill status-neutral">USD</span></div><div class="metric-value sm">' + A.formatMoney(acc.cash_usd, "USD") + "</div></div>" +
        '<div class="metric-card"><div class="metric-label"><span>HKD 虚拟现金</span><span class="status-pill status-neutral">HKD</span></div><div class="metric-value sm">' + A.formatMoney(acc.cash_hkd, "HKD") + "</div></div>" +
        '<div class="metric-card"><div class="metric-label"><span>模拟持仓标的数</span></div><div class="metric-value sm">' + posEntries.length + "</div></div>" +
        '<div class="metric-card"><div class="metric-label"><span>风控门禁状态</span></div><div class="metric-value sm ' + (acc.kill_switch_active || acc.frozen ? "fin-down" : "fin-up") + '">' + (acc.kill_switch_active ? "KILL_SWITCH" : acc.frozen ? "FROZEN" : "NORMAL") + "</div></div>" +
      "</div>" +
      '<div class="card">' +
        '<div class="card-header"><h2 class="card-title">本地模拟下单与账实对账（含幂等键与独立风控校验）</h2></div>' +
        '<div class="form-row">' +
          '<div class="field"><label for="sim-sym">标的</label><input id="sim-sym" type="text" value="SYN_AAPL.US" /></div>' +
          '<div class="field"><label for="sim-mkt">市场</label><select id="sim-mkt"><option value="US">US (USD)</option><option value="HK">HK (HKD)</option></select></div>' +
          '<div class="field"><label for="sim-side">方向</label><select id="sim-side"><option value="BUY">BUY 买入</option><option value="SELL">SELL 卖出</option></select></div>' +
          '<div class="field"><label for="sim-qty">数量</label><input id="sim-qty" type="text" inputmode="numeric" value="10" /></div>' +
          '<div class="field"><label for="sim-px">价格</label><input id="sim-px" type="text" value="200.00" /></div>' +
          '<button class="btn btn-primary" type="button" id="btn-sim-order">提交本地模拟单</button>' +
          '<button class="btn btn-secondary" type="button" id="btn-sim-reconcile">账实对账</button>' +
          '<button class="btn btn-danger" type="button" id="btn-sim-ks">触发 KillSwitch</button>' +
          '<button class="btn btn-secondary" type="button" id="btn-sim-ks-reset">人工解除 KillSwitch</button>' +
        "</div>" +
        '<div id="sim-msg" style="margin-top:12px;"></div>' +
      "</div>" +
      '<div class="card"><h2 class="card-title">平均成本估值</h2><p>持仓敞口 ' + A.formatMoney(val.exposure, val.base_currency) + " · 基准币种 " + A.esc(val.base_currency) + " · FX: " + A.esc(val.fx_source || "SYNTHETIC_FX") + "。今日及未实现盈亏缺少盯市价格。</p>" +
      val.lots.map(function (l) { return "<p>" + A.esc(l.symbol) + " · 已实现盈亏 " + A.formatMoney(l.realized_pnl, l.currency) + "</p>"; }).join("") + "</div>" +
      '<div class="card"><div class="card-header"><h2 class="card-title">模拟持仓与历史成交（重启自动恢复）</h2></div>' +
        '<p class="muted" style="margin-top:0;">当前持仓：' + (posEntries.length ? posEntries.map(function (p) { return "<strong>" + A.esc(p[0]) + "</strong>: " + p[1] + " 股"; }).join(" · ") : "空仓") + "</p>" +
        (acc.recent_orders.length === 0
          ? A.emptyState("暂无模拟订单记录", "在上方提交一笔本地模拟单以测试幂等保护与风控拦截。")
          : '<div class="table-wrap"><table class="data-table"><thead><tr><th>订单 ID</th><th>标的</th><th>方向</th><th class="num">数量</th><th class="num">价格</th><th>状态</th><th>原因说明</th></tr></thead><tbody>' +
            acc.recent_orders.map(function (o) {
              return "<tr><td><code>" + A.esc(o.client_order_id) + "</code></td><td><strong>" + A.esc(o.symbol) + "</strong></td><td>" + A.esc(o.side) + '</td><td class="num">' + A.esc(o.quantity) + '</td><td class="num">' + A.esc(o.price) + '</td><td><span class="status-pill ' + (o.status === "FILLED" ? "status-ok" : "status-danger") + '">' + A.esc(o.status) + "</span></td><td>" + A.esc(o.reason) + "</td></tr>";
            }).join("") +
            "</tbody></table></div>") +
      "</div>";

    function newIntentId() {
      return "UI-" + Date.now() + "-" + Math.random().toString(36).slice(2, 8);
    }

    let draftIntentId = newIntentId();
    let inFlight = false;

    ["sim-sym", "sim-mkt", "sim-side", "sim-qty", "sim-px"].forEach(function (id) {
      const inp = document.getElementById(id);
      if (inp) {
        const resetIntent = function () {
          if (!inFlight) draftIntentId = newIntentId();
        };
        inp.addEventListener("input", resetIntent);
        inp.addEventListener("change", resetIntent);
      }
    });

    const orderBtn = document.getElementById("btn-sim-order");
    orderBtn.onclick = async function () {
      if (inFlight) return;
      const msgEl = document.getElementById("sim-msg");
      const sym = document.getElementById("sim-sym").value.trim();
      const mkt = document.getElementById("sim-mkt").value;
      const side = document.getElementById("sim-side").value;
      const qtyRaw = document.getElementById("sim-qty").value;
      const pxRaw = document.getElementById("sim-px").value.trim();

      const qCheck = validateOrderQuantity(qtyRaw, mkt, sym);
      if (!qCheck.ok) {
        if (msgEl) msgEl.innerHTML = A.errorState(new Error(qCheck.message));
        return;
      }
      const pxNum = A.parseFiniteNumber(pxRaw);
      if (pxNum === null || pxNum <= 0) {
        if (msgEl) msgEl.innerHTML = A.errorState(new Error("价格必须为大于 0 的有效数字。"));
        return;
      }

      inFlight = true;
      orderBtn.disabled = true;
      const currentIntentId = draftIntentId;

      try {
        const res = await A.api("/api/sim/orders", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            symbol: sym,
            market: mkt,
            side: side,
            quantity: qCheck.quantity,
            price: pxRaw,
            idempotency_key: currentIntentId,
          }),
        });
        draftIntentId = newIntentId();
        A.toast("模拟单 " + res.status + " (" + res.reason + ")", res.status === "FILLED" ? "ok" : "warn");
        await window.AQTSPages.sim(el);
        const msg = document.getElementById("sim-msg");
        if (msg) {
          msg.innerHTML =
            '<div class="disclosure-banner ' + (res.status === "FILLED" ? "disclosure-ok" : "disclosure-danger") + '"><div>订单 <code>' +
            A.esc(res.client_order_id) + "</code>：" + A.esc(res.status) + " (" + A.esc(res.reason) + ")" +
            (res.idempotent_replay ? " · 幂等重放" : "") + "</div></div>";
        }
      } catch (e) {
        if (e && e.status == null) {
          try {
            const existing = await A.api("/api/sim/orders/" + encodeURIComponent(currentIntentId));
            draftIntentId = newIntentId();
            A.toast("网络恢复，已确认订单状态：" + existing.status, existing.status === "FILLED" ? "ok" : "warn");
            await window.AQTSPages.sim(el);
            const msg = document.getElementById("sim-msg");
            if (msg) {
              msg.innerHTML =
                '<div class="disclosure-banner ' + (existing.status === "FILLED" ? "disclosure-ok" : "disclosure-danger") + '"><div>重连确认订单 <code>' +
                A.esc(existing.client_order_id) + "</code>：" + A.esc(existing.status) + " (" + A.esc(existing.reason) + ")</div></div>";
            }
            return;
          } catch (lookupErr) {
            if (msgEl) {
              if (lookupErr && lookupErr.status === 404) {
                msgEl.innerHTML = A.errorState(new Error("网络异常且服务端尚未记录订单 " + currentIntentId + "，请重试提交。"));
              } else {
                msgEl.innerHTML = A.errorState(lookupErr);
              }
            }
            return;
          }
        }
        if (e && (e.status === 409 || e.status === 403)) {
          draftIntentId = newIntentId();
        }
        if (msgEl) msgEl.innerHTML = A.errorState(e);
      } finally {
        inFlight = false;
        orderBtn.disabled = false;
        const currentBtn = document.getElementById("btn-sim-order");
        if (currentBtn) currentBtn.disabled = false;
      }
    };

    document.getElementById("btn-sim-reconcile").onclick = async function () {
      const msgEl = document.getElementById("sim-msg");
      try {
        const r = await A.api("/api/sim/reconcile", { method: "POST" });
        if (msgEl) {
          msgEl.innerHTML =
            '<div class="disclosure-banner ' + (r.ok ? "disclosure-ok" : "disclosure-danger") + '"><div>对账结果：<strong>' +
            (r.ok ? "账实一致" : A.esc(r.discrepancies.join("; "))) + "</strong> · 汇率来源：" + A.esc(r.fx_source) + "</div></div>";
        }
      } catch (e) {
        if (msgEl) msgEl.innerHTML = A.errorState(e);
      }
    };

    document.getElementById("btn-sim-ks").onclick = async function () {
      try {
        const ok = await A.confirmDialog({
          title: "确认触发本地 KillSwitch？",
          message: "触发后将立即冻结本地模拟账户的所有模拟下单，直至人工确认解除。",
          confirmText: "确认触发 KillSwitch",
          tone: "danger",
        });
        if (!ok) return;
        await A.api("/api/sim/kill-switch", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ reason: "UI Operator Emergency Stop" }),
        });
        A.toast("已触发本地 KillSwitch", "warn");
        await window.AQTSPages.sim(el);
      } catch (e) {
        const msgEl = document.getElementById("sim-msg");
        if (msgEl) msgEl.innerHTML = A.errorState(e);
        A.toast(e.message || String(e), "danger");
      }
    };

    document.getElementById("btn-sim-ks-reset").onclick = async function () {
      try {
        const ok = await A.confirmDialog({
          title: "确认人工解除 KillSwitch？",
          message: "系统将提交人工确认指令 CONFIRM_MANUAL_RESUME 以恢复本地模拟账户状态。",
          confirmText: "确认人工恢复",
          tone: "primary",
        });
        if (!ok) return;
        await A.api("/api/sim/reset-kill-switch", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ operator_confirmation: "CONFIRM_MANUAL_RESUME" }),
        });
        A.toast("已解除本地 KillSwitch", "ok");
        await window.AQTSPages.sim(el);
      } catch (e) {
        const msgEl = document.getElementById("sim-msg");
        if (msgEl) msgEl.innerHTML = A.errorState(e);
        A.toast(e.message || String(e), "danger");
      }
    };

    const paArmBtn = document.getElementById("btn-pa-arm");
    if (paArmBtn) {
      paArmBtn.onclick = async function () {
        const paMsg = document.getElementById("pa-msg");
        try {
          const ok = await A.confirmDialog({
            title: "确认启动长桥模拟盘全自动下单？",
            message: "将仅针对服务端验签通过的长桥模拟盘 (lb_papertrading_****0000) 在常规交易时段每 5 分钟执行限价单巡检，严格遵守标准档风控上限。实盘永远禁止。",
            confirmText: "确认启动模拟盘自动下单",
            tone: "primary",
          });
          if (!ok) return;
          await A.api("/api/paper-auto/arm", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ confirm_paper_only: true }),
          });
          A.toast("已启动长桥模拟盘全自动下单", "ok");
          await window.AQTSPages.sim(el);
        } catch (e) {
          if (paMsg) paMsg.innerHTML = A.errorState(e);
          A.toast(e.message || String(e), "danger");
        }
      };
    }

    const paDisarmBtn = document.getElementById("btn-pa-disarm");
    if (paDisarmBtn) {
      paDisarmBtn.onclick = async function () {
        const paMsg = document.getElementById("pa-msg");
        try {
          await A.api("/api/paper-auto/disarm", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ reason: "UI_OPERATOR_PAUSED" }),
          });
          A.toast("已暂停长桥模拟盘自动下单", "warn");
          await window.AQTSPages.sim(el);
        } catch (e) {
          if (paMsg) paMsg.innerHTML = A.errorState(e);
        }
      };
    }

    const paKillBtn = document.getElementById("btn-pa-kill");
    if (paKillBtn) {
      paKillBtn.onclick = async function () {
        const paMsg = document.getElementById("pa-msg");
        try {
          const ok = await A.confirmDialog({
            title: "确认触发长桥模拟盘一键熔断 (Kill-Switch)？",
            message: "将立即停止所有自动下单并尝试撤销由 AQTS 提交的在途模拟盘挂单。",
            confirmText: "立即熔断",
            tone: "danger",
          });
          if (!ok) return;
          const res = await A.api("/api/paper-auto/kill-switch", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ reason: "UI_OPERATOR_KILL_SWITCH", cancel_open_orders: true }),
          });
          A.toast("已触发熔断，撤单数：" + ((res.cancelled_orders || []).length), "warn");
          await window.AQTSPages.sim(el);
        } catch (e) {
          if (paMsg) paMsg.innerHTML = A.errorState(e);
        }
      };
    }

    const paSyncBtn = document.getElementById("btn-pa-sync");
    if (paSyncBtn) {
      paSyncBtn.onclick = async function () {
        const paMsg = document.getElementById("pa-msg");
        try {
          const res = await A.api("/api/paper-auto/sync-holdings", { method: "POST" });
          A.toast("已同步 " + res.count + " 只正股持仓（已排除 " + (res.excluded_option_symbols || []).length + " 个期权）", "ok");
          await window.AQTSPages.sim(el);
        } catch (e) {
          if (paMsg) paMsg.innerHTML = A.errorState(e);
        }
      };
    }

    const paDryBtn = document.getElementById("btn-pa-dry");
    if (paDryBtn) {
      paDryBtn.onclick = async function () {
        const paMsg = document.getElementById("pa-msg");
        try {
          const res = await A.api("/api/paper-auto/tick", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ dry_run: true }),
          });
          const run = res.run || {};
          A.toast("演练巡检完成：评估 " + run.evaluated_count + " 只标的", "ok");
          await window.AQTSPages.sim(el);
          const msg2 = document.getElementById("pa-msg");
          if (msg2) {
            msg2.innerHTML = '<div class="disclosure-banner disclosure-ok"><div>演练巡检 <code>' + A.esc(run.run_id) + '</code>：评估 ' + run.evaluated_count + ' 只，跳过(含休市/观望) ' + run.skipped_count + ' 只。</div></div>';
          }
        } catch (e) {
          if (paMsg) paMsg.innerHTML = A.errorState(e);
        }
      };
    }

    const paSaveBtn = document.getElementById("btn-pa-save");
    if (paSaveBtn) {
      paSaveBtn.onclick = async function () {
        const paMsg = document.getElementById("pa-msg");
        try {
          const syms = (document.getElementById("pa-symbols").value || "")
            .split(",")
            .map(function (s) { return s.trim().toUpperCase(); })
            .filter(Boolean);
          await A.api("/api/paper-auto/config", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              strategy_id: document.getElementById("pa-strategy").value,
              interval_seconds: parseInt(document.getElementById("pa-interval").value, 10) || 300,
              order_notional_target: document.getElementById("pa-target-notional").value.trim(),
              max_order_notional: document.getElementById("pa-max-order").value.trim(),
              max_cumulative_notional: document.getElementById("pa-max-cum").value.trim(),
              max_open_orders: parseInt(document.getElementById("pa-max-open").value, 10) || 10,
              max_daily_loss_pct: document.getElementById("pa-max-loss").value.trim(),
              allowed_symbols: syms,
            }),
          });
          A.toast("已保存模拟盘自动交易配置", "ok");
          await window.AQTSPages.sim(el);
        } catch (e) {
          if (paMsg) paMsg.innerHTML = A.errorState(e);
        }
      };
    }
  };

  window.AQTSPages.ai_research = async function renderAiResearch(el) {
    const [regRes, propsRes, auditRes, adaptersRes, intelSched, intelItems, intelReports] = await Promise.all([
      A.api("/api/agents/registry").catch(function () { return { count: 0, agents: [] }; }),
      A.api("/api/agents/proposals?limit=50").catch(function () { return { count: 0, proposals: [] }; }),
      A.api("/api/agents/audit-log?limit=30").catch(function () { return { count: 0, entries: [] }; }),
      A.api("/api/v2/adapters").catch(function () { return { adapters: [], policy_blocked_projects: {} }; }),
      A.api("/api/intel/scheduler/status").catch(function () { return { recent_runs: [], alerts: [] }; }),
      A.api("/api/intel/items").catch(function () { return []; }),
      A.api("/api/intel/reports").catch(function () { return []; }),
    ]);
    if (!el.isConnected) return;

    const adapters = adaptersRes.adapters || [];
    const blocked = adaptersRes.policy_blocked_projects || {};
    const proposals = propsRes.proposals || [];
    const auditEntries = auditRes.entries || [];
    const intelRuns = intelSched.recent_runs || [];
    const intelAlerts = intelSched.alerts || [];

    el.innerHTML =
      '<div class="page-header"><div class="page-title-group"><h1 class="page-title">V2 多智能体研究与统一适配器中心</h1>' +
      '<p class="page-subtitle">PIT 证据链多智能体编排 (/api/agents/*) · Risk OS 硬门禁 · 6 引擎隔离 Subprocess 适配器 (/api/v2/adapters)</p></div>' +
      '<div class="page-actions"><span class="status-pill status-ok"><span class="status-dot" aria-hidden="true"></span>V2 AGENT PLATFORM · READ-ONLY</span></div></div>' +
      '<div class="disclosure-banner disclosure-ok" role="note">' + I.icon("shield", 18) +
        "<div><strong>风控与许可隔离边界</strong>：所有多智能体工作流与外部开源框架（Backtrader / NautilusTrader / Qlib / Zipline / vn.py / TradingAgents）均运行于去密钥隔离环境，禁止直连实盘或绕过 AQTS Risk OS；<code>ai-trader</code> 因无 LICENSE 已硬拦截。</div></div>" +
      '<div class="card">' +
        '<div class="card-header"><h2 class="card-title">1. V2 多智能体 PIT 研究闭环</h2><span class="status-pill status-info" id="v2-agent-reg-count">已注册节点 ' + A.esc(regRes.count || 0) + " 个</span></div>" +
        '<div class="form-row">' +
          '<div class="field"><label for="ai-sym">研究标的（来自本地 Parquet 湖）</label><select id="ai-sym">' + A.symbolOptions(A.state.selectedSymbol) + "</select></div>" +
          '<div class="field" style="flex:1;min-width:260px;"><label for="ai-goal">研究目标</label><input id="ai-goal" type="text" value="评估量价动量、波动率回撤与 Risk OS 建议仓位" /></div>' +
          '<button class="btn btn-primary" type="button" id="btn-v2-agent-run">运行 V2 多智能体研究 (/api/agents/research/run)</button>' +
        "</div>" +
        '<div id="ai-out" style="margin-top:14px;"></div>' +
      "</div>" +
      '<div class="card" id="adapter-gateway-card">' +
        '<div class="card-header"><h2 class="card-title">2. 开源量化引擎统一适配器网关与跨引擎对照</h2><span class="status-pill status-info">' + adapters.length + " 个隔离可用 / " + Object.keys(blocked).length + " 个隔离或仅研究</span></div>" +
        '<div class="form-row" style="margin-bottom:12px;">' +
          '<div class="field"><label for="cmp-referee">隔离裁判引擎</label><select id="cmp-referee"><option value="backtrader">Backtrader (GPL-3.0 隔离裁判)</option><option value="nautilus_trader">NautilusTrader (LGPL-3.0 事件裁判)</option></select></div>' +
          '<div class="field"><label for="cmp-strat">对照策略</label><select id="cmp-strat"><option value="buy_and_hold">buy_and_hold</option><option value="sma_crossover">sma_crossover (5/15)</option></select></div>' +
          '<button class="btn btn-secondary" type="button" id="btn-adapter-compare">运行 AQTS vs 隔离裁判回测对照</button>' +
        "</div>" +
        '<div id="adapter-compare-out" style="margin-bottom:14px;"></div>' +
        '<div class="table-wrap"><table class="data-table" id="adapter-inventory-table" data-no-paginate="1"><thead><tr><th>适配器 ID</th><th>健康状态</th><th>版本 / 上游提交</th><th>许可证</th><th>支持能力</th><th>核心下单写权</th></tr></thead><tbody>' +
          adapters.map(function (a) {
            return (
              "<tr><td><strong>" + A.esc(a.project_id) + "</strong></td>" +
              '<td><span class="status-pill ' + (a.healthy ? "status-ok" : "status-danger") + '">' + (a.healthy ? "READY" : A.esc(a.detail)) + "</span></td>" +
              "<td><code>" + A.esc(a.installed_version) + "</code> · <code>" + A.esc(a.upstream_commit) + "</code></td>" +
              "<td>" + A.esc(a.license_spdx) + "</td>" +
              "<td>" + (a.supports_backtest ? "回测裁判 + 研究" : "研究 / 事件 / CLI") + "</td>" +
              '<td><span class="status-pill status-neutral">禁止 (false)</span></td></tr>'
            );
          }).join("") +
        "</tbody></table></div>" +
        '<details style="margin-top:10px;"><summary style="cursor:pointer;font-size:13px;color:var(--text-secondary);">查看 7 个隔离拦截 / 仅研究开源项目清单</summary>' +
          '<ul style="margin:8px 0 0 18px;font-size:12.5px;">' +
            Object.entries(blocked).map(function (entry) {
              return "<li><code>" + A.esc(entry[0]) + "</code> [<strong>" + A.esc(entry[1].status) + "</strong>]：" + A.esc(entry[1].reason) + "</li>";
            }).join("") +
          "</ul></details>" +
      "</div>" +
      '<div class="card"><div class="card-header"><h2 class="card-title">3. V2 策略提案与审计记录（' + proposals.length + " 条提案 / " + auditEntries.length + " 条审计）</h2></div>" +
        (proposals.length === 0
          ? A.emptyState("暂无 V2 研究提案", "点击上方「运行 V2 多智能体研究」即可生成带 SHA-256 数据快照与证据引用的研究提案。")
          : '<div class="table-wrap"><table class="data-table"><thead><tr><th>Proposal ID</th><th>标的</th><th>方向/数量</th><th>目标权重</th><th>状态</th><th>摘要理由</th></tr></thead><tbody>' +
            proposals.slice(0, 12).map(function (p) {
              return (
                "<tr><td><code>" + A.esc(p.proposal_id) + "</code></td><td>" + A.esc(p.symbol) + "</td>" +
                "<td>" + A.esc(p.side) + " × " + A.esc(p.quantity) + "</td><td>" + A.esc(p.target_weight) + "</td>" +
                '<td><span class="status-pill status-info">' + A.esc(p.status) + "</span></td><td>" + A.esc(p.rationale) + "</td></tr>"
              );
            }).join("") +
            "</tbody></table></div>") +
      "</div>" +
      '<div class="card" id="intel-evidence-card">' +
        '<div class="card-header"><h2 class="card-title">4. 服务端新闻采集调度、检索与中文证据情报</h2><span class="status-pill status-info" id="intel-runs-summary">周期运行 ' + A.esc(intelRuns.length) + " 次 · 告警 " + A.esc(intelAlerts.length) + " 条</span></div>" +
        '<div class="form-row" style="margin-bottom:12px;">' +
          '<button class="btn btn-secondary" type="button" id="btn-intel-tick">触发服务端新闻增量采集</button>' +
          '<button class="btn btn-primary" type="button" id="btn-intel-synth">生成标的证据分析报告</button>' +
          '<button class="btn btn-secondary" type="button" id="btn-intel-daily">生成自选股日报</button>' +
        "</div>" +
        '<div id="intel-out" style="margin-bottom:12px;"></div>' +
        '<div class="table-wrap"><table class="data-table" id="intel-items-table"><thead><tr><th>标题 / 聚类</th><th>标的</th><th>修订</th><th>入库时间 (UTC)</th><th>许可与来源</th></tr></thead><tbody>' +
          (intelItems.length === 0
            ? '<tr><td colspan="5">暂无已入库新闻证据；请先在「诊断与设置」添加 RSS/News 来源并执行采集。</td></tr>'
            : intelItems.slice(0, 10).map(function (it) {
                const url0 = it.canonical_url || "";
                return (
                  "<tr><td><strong>" + A.esc(it.title) + "</strong></td>" +
                  "<td>" + A.esc((it.symbols || []).join(", ") || "--") + "</td>" +
                  "<td>v" + A.esc(it.revision_number) + (it.corrected_at_utc ? " (已更正)" : "") + "</td>" +
                  "<td><code>" + A.esc(String(it.ingested_at_utc || "").slice(0, 19)) + "</code></td>" +
                  '<td><span class="status-pill status-neutral">' + A.esc(it.license_status) + "</span> " + (url0 ? '<a href="' + A.esc(url0) + '" target="_blank" rel="noopener noreferrer">原文</a>' : "") + "</td></tr>"
                );
              }).join("")) +
        "</tbody></table></div>" +
        (intelReports.length > 0
          ? '<div style="margin-top:10px;font-size:12.5px;color:var(--text-secondary);">最近情报归档：<code>' + A.esc(intelReports[0].report_id) + "</code> · 模型 <code>" + A.esc(intelReports[0].model_id) + "</code> · 状态 <strong>" + A.esc(intelReports[0].call_status) + "</strong> · " + A.esc(intelReports[0].summary_zh) + "</div>"
          : "") +
      "</div>";

    document.getElementById("btn-v2-agent-run").onclick = async function () {
      const out = document.getElementById("ai-out");
      const sym = document.getElementById("ai-sym").value;
      A.selectSymbol(sym);
      out.innerHTML = A.loadingState("正在执行 V2 多智能体 PIT 研究流水线...");
      A.setTaskStatus("V2 研究流水线运行中...", "info");
      try {
        const res = await A.api("/api/agents/research/run", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            symbol: sym,
            research_goal: document.getElementById("ai-goal").value,
          }),
        });
        const prop = res.proposal || {};
        out.innerHTML =
          '<div class="disclosure-banner disclosure-ok"><div><strong>工作流 ' + A.esc(res.workflow_id) + " 完成</strong> · 标的 <code>" + A.esc(res.symbol) +
          "</code> · 数据快照 SHA-256 <code>" + A.esc(String(res.dataset_sha256 || "").slice(0, 16)) + "</code> · 证据数 " + A.esc((res.evidence_ids || []).length) +
          " 条 · 建议：" + A.esc(prop.side || "--") + " " + A.esc(prop.quantity ?? "--") + " 股 (" + A.esc(prop.status || "--") + ")</div></div>";
        A.setTaskStatus("IDLE", "ok");
        A.toast("V2 多智能体研究完成", "ok");
      } catch (e) {
        A.setTaskStatus("ERROR", "danger");
        out.innerHTML = A.errorState(e);
      }
    };

    document.getElementById("btn-adapter-compare").onclick = async function () {
      const box = document.getElementById("adapter-compare-out");
      const sym = document.getElementById("ai-sym").value;
      const referee = document.getElementById("cmp-referee").value;
      const strat = document.getElementById("cmp-strat").value;
      const wlItem = A.state.watchlist.find(function (x) { return x.symbol === sym; });
      const mkt = wlItem ? wlItem.market : (sym.toUpperCase().endsWith(".HK") ? "HK" : "US");
      box.innerHTML = A.loadingState("正在通过隔离进程运行 AQTS vs " + referee + " 对照回测...");
      A.setTaskStatus("跨引擎对照中...", "info");
      try {
        const cmp = await A.api("/api/v2/adapters/compare-backtest", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ symbol: sym, market: mkt, strategy_id: strat, referee: referee }),
        });
        const aq = cmp.aqts_engine || {};
        const rf = cmp.referee_adapter || {};
        const rm = rf.metrics || {};
        box.innerHTML =
          '<div class="disclosure-banner disclosure-ok"><div><strong>跨引擎回测对照 (' + A.esc(cmp.symbol) + " · " + A.esc(cmp.strategy_id) +
          ")</strong>：AQTS 净值 <strong>" + A.esc(aq.final_nav) + "</strong> (" + A.esc(aq.cumulative_return_pct) + "%, 成交 " + A.esc(aq.filled_orders) +
          " 笔) vs " + A.esc(rf.project_id) + " 净值 <strong>" + A.esc(rm.final_nav) + "</strong> (" + A.esc(rm.cumulative_return_pct) + "%) · 净值差 <code>" + A.esc(cmp.nav_diff) + "</code></div></div>";
        A.setTaskStatus("IDLE", "ok");
      } catch (e) {
        A.setTaskStatus("ERROR", "danger");
        box.innerHTML = A.errorState(e);
      }
    };

    document.getElementById("btn-intel-tick").onclick = async function () {
      const box = document.getElementById("intel-out");
      box.innerHTML = A.loadingState("正在执行服务端新闻增量采集...");
      try {
        const r = await A.api("/api/intel/scheduler/tick", { method: "POST" });
        box.innerHTML = '<div class="disclosure-banner disclosure-ok"><div><strong>采集周期 ' + A.esc(r.run_id) + " 完成 (" + A.esc(r.status) + ")</strong>：新增 " + A.esc(r.added_count) + " · 去重 " + A.esc(r.deduped_count) + " · 更正 " + A.esc(r.corrected_count) + " · 失败 " + A.esc(r.failed_count) + "</div></div>";
      } catch (e) {
        box.innerHTML = A.errorState(e);
      }
    };

    async function runIntelReport(endpoint) {
      const box = document.getElementById("intel-out");
      const sym = document.getElementById("ai-sym").value;
      box.innerHTML = A.loadingState("正在检索历史 PIT 证据并生成中文情报报告...");
      try {
        const rep = await A.api(endpoint, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ symbol: sym, use_live_llm: true }),
        });
        box.innerHTML =
          '<div class="disclosure-banner disclosure-ok"><div><strong>' + A.esc(rep.report_id) + " (" + A.esc(rep.call_status) + " · 模型 " + A.esc(rep.model_id) + ")</strong><br/>" +
          A.esc(rep.summary_zh) + "<br/><small>事实 " + A.esc((rep.facts || []).length) + " 条 · 反证 " + A.esc((rep.counter_evidence || []).length) + " 条 · 传闻 " + A.esc((rep.rumors || []).length) + " 条 · 费用状态 " + A.esc(rep.cost_status) + "</small></div></div>";
      } catch (e) {
        box.innerHTML = A.errorState(e);
      }
    }
    document.getElementById("btn-intel-synth").onclick = function () { return runIntelReport("/api/intel/reports/synthesize"); };
    document.getElementById("btn-intel-daily").onclick = function () { return runIntelReport("/api/intel/reports/daily"); };
  };

  window.AQTSPages.scheduler = async function renderScheduler(el) {
    const [jobs, diag] = await Promise.all([A.api("/api/scheduler/jobs"), A.api("/api/diagnostics")]);
    el.innerHTML =
      '<div class="page-header"><div class="page-title-group"><h1 class="page-title">自动化调度与运维备份</h1><p class="page-subtitle">保留 Snapshot 008 本地作业调度与 SHA-256 全量状态备份能力</p></div></div>' +
      '<div class="card">' +
        '<div class="card-header"><h2 class="card-title">创建本地研究作业 & 状态备份</h2></div>' +
        '<div class="form-row">' +
          '<div class="field" style="flex:1;min-width:220px;"><label for="job-name">作业名称</label><input id="job-name" type="text" value="每日合成美股回测巡检" /></div>' +
          '<div class="field"><label for="job-type">作业类型</label><select id="job-type"><option value="BACKTEST">BACKTEST (确定性回测)</option><option value="AI_RESEARCH">AI_RESEARCH (MOCK 研究)</option></select></div>' +
          '<button class="btn btn-primary" type="button" id="btn-job-create">创建作业</button>' +
          '<button class="btn btn-secondary" type="button" id="btn-ops-backup">' + I.icon("download", 15) + "一键 SHA-256 状态备份</button>" +
        "</div>" +
        '<div id="ops-msg" style="margin-top:12px;"></div>' +
      "</div>" +
      '<div class="card"><div class="card-header"><h2 class="card-title">本地调度作业队列（' + jobs.length + " 项）</h2><span class=\"status-pill status-neutral\">SQLite 状态库 " + (diag.sqlite_state_db ? "在线" : "未初始化") + "</span></div>" +
        (jobs.length === 0
          ? A.emptyState("暂无调度作业", "在上方创建一个本地研究作业，支持手动触发与安全取消。")
          : '<div class="table-wrap"><table class="data-table"><thead><tr><th>Job ID</th><th>名称</th><th>类型</th><th>状态</th><th>结果摘要</th><th>操作</th></tr></thead><tbody>' +
            jobs.map(function (j) {
              return (
                "<tr><td><code>" + A.esc(j.job_id) + "</code></td><td><strong>" + A.esc(j.name) + "</strong></td><td>" + A.esc(j.task_type) + "</td>" +
                '<td><span class="status-pill status-info">' + A.esc(j.status) + "</span></td><td><code>" + A.esc(JSON.stringify(j.result || {})) + "</code></td>" +
                '<td><button class="btn btn-secondary btn-sm btn-run-job" data-id="' + A.esc(j.job_id) + '">执行</button> ' +
                '<button class="btn btn-danger btn-sm btn-cancel-job" data-id="' + A.esc(j.job_id) + '">取消</button></td></tr>'
              );
            }).join("") +
            "</tbody></table></div>") +
      "</div>";

    document.getElementById("btn-job-create").onclick = async function () {
      const msgEl = document.getElementById("ops-msg");
      try {
        await A.api("/api/scheduler/jobs", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ name: document.getElementById("job-name").value, task_type: document.getElementById("job-type").value, payload: {} }),
        });
        A.toast("已创建调度作业", "ok");
        await window.AQTSPages.scheduler(el);
      } catch (e) {
        const errMsg = e && e.message ? e.message : String(e);
        if (msgEl) msgEl.innerHTML = A.errorState(e);
        A.toast(errMsg, "danger");
      }
    };

    let backupInFlight = false;
    const backupBtn = document.getElementById("btn-ops-backup");
    backupBtn.onclick = async function () {
      if (backupInFlight) return;
      backupInFlight = true;
      backupBtn.disabled = true;
      const msgEl = document.getElementById("ops-msg");
      try {
        const b = await A.api("/api/ops/backup", { method: "POST" });
        if (msgEl) {
          msgEl.innerHTML =
            '<div class="disclosure-banner disclosure-ok"><div>备份成功：共 <strong>' + A.esc(b.file_count) + "</strong> 个文件 · SHA-256：<code>" + A.esc(b.archive_sha256) + "</code></div></div>";
        }
        A.toast("本地状态备份已完成", "ok");
      } catch (e) {
        const errMsg = e && e.message ? e.message : String(e);
        if (msgEl) {
          msgEl.innerHTML =
            '<div class="disclosure-banner disclosure-danger" role="alert"><div><strong>备份失败</strong>：' + A.esc(errMsg) + "</div></div>";
        }
        A.toast(errMsg, "danger");
      } finally {
        backupInFlight = false;
        backupBtn.disabled = false;
      }
    };

    el.querySelectorAll(".btn-run-job").forEach(function (b) {
      b.onclick = async function () {
        const msgEl = document.getElementById("ops-msg");
        try {
          await A.api("/api/scheduler/jobs/" + encodeURIComponent(b.dataset.id) + "/run", { method: "POST" });
          A.toast("作业执行完成", "ok");
          await window.AQTSPages.scheduler(el);
        } catch (e) {
          const errMsg = e && e.message ? e.message : String(e);
          if (msgEl) msgEl.innerHTML = A.errorState(e);
          A.toast(errMsg, "danger");
        }
      };
    });

    el.querySelectorAll(".btn-cancel-job").forEach(function (b) {
      b.onclick = async function () {
        const msgEl = document.getElementById("ops-msg");
        try {
          const ok = await A.confirmDialog({
            title: "确认取消该调度作业？",
            message: "取消后该作业状态将被标记为 CANCELLED。",
            confirmText: "确认取消作业",
            tone: "danger",
          });
          if (!ok) return;
          await A.api("/api/scheduler/jobs/" + encodeURIComponent(b.dataset.id) + "/cancel", { method: "POST" });
          A.toast("作业已取消", "warn");
          await window.AQTSPages.scheduler(el);
        } catch (e) {
          const errMsg = e && e.message ? e.message : String(e);
          if (msgEl) msgEl.innerHTML = A.errorState(e);
          A.toast(errMsg, "danger");
        }
      };
    });
  };

  window.AQTSPages.settings = async function renderSettings(el) {
    const [diag, tasks, health, intelCfg, intelSources] = await Promise.all([
      A.api("/api/diagnostics"),
      A.api("/api/tasks"),
      A.api("/api/health"),
      A.api("/api/intel/config").catch(function () { return {}; }),
      A.api("/api/intel/sources").catch(function () { return []; }),
    ]);
    el.innerHTML =
      '<div class="page-header"><div class="page-title-group"><h1 class="page-title">系统诊断与偏好设置</h1><p class="page-subtitle">外观、涨跌配色、辅助功能（减少透明效果）及本机运行状态诊断</p></div></div>' +
      '<div class="grid-2col">' +
        '<section class="card">' +
          '<div class="card-header"><h2 class="card-title">界面与无障碍偏好</h2></div>' +
          '<div class="kv-list">' +
            '<div class="kv-row"><span class="kv-key">外观主题</span><div class="segmented-control"><button class="segmented-btn ' + (A.state.theme === "light" ? "active" : "") + '" id="set-theme-light" type="button">浅色</button><button class="segmented-btn ' + (A.state.theme === "dark" ? "active" : "") + '" id="set-theme-dark" type="button">深色</button></div></div>' +
            '<div class="kv-row"><span class="kv-key">金融涨跌配色</span><div class="segmented-control"><button class="segmented-btn ' + (A.state.colorScheme === "green-up" ? "active" : "") + '" id="set-cs-green" type="button">绿涨红跌</button><button class="segmented-btn ' + (A.state.colorScheme === "red-up" ? "active" : "") + '" id="set-cs-red" type="button">红涨绿跌</button></div></div>' +
            '<div class="kv-row"><span class="kv-key">减少透明效果 (关闭玻璃模糊)</span><label class="checkbox-label"><input type="checkbox" id="set-reduce-trans"' + (A.state.reduceTransparency ? " checked" : "") + ' /> 启用实体背景</label></div>' +
          "</div>" +
        "</section>" +
        '<section class="card">' +
          '<div class="card-header"><h2 class="card-title">本机健康诊断</h2><span class="status-pill status-ok">ONLINE · 127.0.0.1</span></div>' +
          '<div class="kv-list">' +
            '<div class="kv-row"><span class="kv-key">软件版本</span><span class="kv-val">v' + A.esc(A.state.version || tasks.baseline_version) + "</span></div>" +
            '<div class="kv-row"><span class="kv-key">Python / CPU</span><span class="kv-val">' + A.esc(diag.system.python_version) + " · " + diag.system.cpu_count + " 核</span></div>" +
            '<div class="kv-row"><span class="kv-key">可用磁盘空间</span><span class="kv-val">' + A.esc(diag.system.disk_free_mb) + " MB</span></div>" +
            '<div class="kv-row"><span class="kv-key">实盘交易 / 外部 CDN</span><span class="kv-val">' + (health.broker_live_trading_enabled ? "启用" : "已禁") + " / " + (health.external_cdn_required ? "依赖" : "零依赖") + "</span></div>" +
            '<div class="kv-row"><span class="kv-key">SQLite 状态库 / OMS 库</span><span class="kv-val">' + (diag.sqlite_state_db ? "正常" : "缺失") + " / " + (diag.sqlite_oms_db ? "正常" : "缺失") + "</span></div>" +
          "</div>" +
        "</section>" +
      "</div>" +
      '<div class="card" id="intel-config-card">' +
        '<div class="card-header"><h2 class="card-title">AI 提供商、模型与新闻源密钥配置 (服务端加密存储)</h2><span class="status-pill status-neutral">Key 仅掩码展示</span></div>' +
        '<div class="form-row">' +
          '<div class="field"><label for="cfg-provider">提供商类型</label><select id="cfg-provider">' +
            '<option value="openai_compatible"' + (intelCfg.provider === "openai_compatible" ? " selected" : "") + '>OpenAI Compatible</option>' +
            '<option value="openrouter"' + (intelCfg.provider === "openrouter" ? " selected" : "") + '>OpenRouter</option>' +
            '<option value="deepseek"' + (intelCfg.provider === "deepseek" ? " selected" : "") + '>DeepSeek</option>' +
            '<option value="local_evidence_only"' + (!intelCfg.provider || intelCfg.provider === "local_evidence_only" ? " selected" : "") + '>仅本地证据综合</option>' +
          "</select></div>" +
          '<div class="field" style="flex:1;min-width:200px;"><label for="cfg-base-url">OpenAI 兼容 Base URL</label><input id="cfg-base-url" type="text" value="' + A.esc(intelCfg.base_url || "") + '" placeholder="api.deepseek.com/v1（填写时需带协议头）" /></div>' +
          '<div class="field"><label for="cfg-model-id">模型 ID</label><input id="cfg-model-id" type="text" value="' + A.esc(intelCfg.model_id || "deepseek-chat") + '" /></div>' +
          '<div class="field"><label for="cfg-ai-key">AI API Key（当前：' + A.esc(intelCfg.ai_api_key_masked || "未配置") + '）</label><input id="cfg-ai-key" type="password" autocomplete="off" placeholder="留空保留；更换域名将自动清旧Key" /></div>' +
        "</div>" +
        '<div class="form-row" style="margin-top:8px;">' +
          '<div class="field"><label for="cfg-timeout">超时 (秒)</label><input id="cfg-timeout" type="number" min="1" max="120" value="' + A.esc(intelCfg.timeout_sec ?? 15) + '" /></div>' +
          '<div class="field"><label for="cfg-budget">单日预算上限 (USD)</label><input id="cfg-budget" type="number" min="0" step="0.5" value="' + A.esc(intelCfg.budget_limit_usd ?? 5) + '" /></div>' +
          '<div class="field" style="flex:1;min-width:180px;"><label for="cfg-news-url">新闻 API Base URL</label><input id="cfg-news-url" type="text" value="' + A.esc(intelCfg.news_base_url || "") + '" /></div>' +
          '<div class="field"><label for="cfg-news-key">新闻 Key（当前：' + A.esc(intelCfg.news_api_key_masked || "未配置") + '）</label><input id="cfg-news-key" type="password" autocomplete="off" /></div>' +
          '<button class="btn btn-primary" type="button" id="btn-intel-save">保存加密配置</button>' +
          '<button class="btn btn-secondary" type="button" id="btn-intel-test">测试模型连通性</button>' +
        "</div>" +
        '<div id="intel-cfg-msg" style="margin-top:10px;"></div>' +
        '<hr style="margin:14px 0;border:none;border-top:1px solid var(--border-subtle);" />' +
        '<div class="form-row">' +
          '<div class="field"><label for="cfg-src-name">新 RSS / 新闻源名称</label><input id="cfg-src-name" type="text" placeholder="HKEX / Reuters RSS" /></div>' +
          '<div class="field"><label for="cfg-src-type">类型</label><select id="cfg-src-type"><option value="RSS">RSS</option><option value="ATOM">ATOM</option><option value="JSON_FEED">JSON_FEED</option></select></div>' +
          '<div class="field" style="flex:1;min-width:220px;"><label for="cfg-src-url">订阅 URL (禁用私网 SSRF)</label><input id="cfg-src-url" type="text" placeholder="example.com/rss.xml（填写时需带协议头）" /></div>' +
          '<button class="btn btn-secondary" type="button" id="btn-src-add">添加新闻源</button>' +
        "</div>" +
        '<div style="margin-top:10px;font-size:12.5px;">已配置信源：' + A.esc(intelSources.length) + " 个" +
          (intelSources.length ? " — " + intelSources.map(function (s) { return A.esc(s.name) + " (" + A.esc(s.source_type) + ")"; }).join("；") : "") +
        "</div>" +
      "</div>" +
      '<div class="card"><div class="card-header"><h2 class="card-title">工程里程碑与门禁状态</h2></div>' +
        '<div class="table-wrap"><table class="data-table"><thead><tr><th>编号</th><th>模块名称</th><th>状态</th></tr></thead><tbody>' +
        (tasks.tasks || []).map(function (t) {
          const cls = t.status === "VERIFIED" ? "status-ok" : t.status === "MOCK_ONLY" ? "status-warn" : "status-neutral";
          return "<tr><td><code>" + A.esc(t.id) + "</code></td><td>" + A.esc(t.name) + '</td><td><span class="status-pill ' + cls + '">' + A.esc(t.status) + "</span></td></tr>";
        }).join("") +
        "</tbody></table></div></div>";

    document.getElementById("set-theme-light").onclick = function () { A.applyTheme("light"); window.AQTSPages.settings(el); };
    document.getElementById("set-theme-dark").onclick = function () { A.applyTheme("dark"); window.AQTSPages.settings(el); };
    document.getElementById("set-cs-green").onclick = function () { A.applyColorScheme("green-up"); window.AQTSPages.settings(el); };
    document.getElementById("set-cs-red").onclick = function () { A.applyColorScheme("red-up"); window.AQTSPages.settings(el); };
    document.getElementById("set-reduce-trans").onchange = function (ev) {
      A.applyReduceTransparency(ev.target.checked);
      A.toast(ev.target.checked ? "已启用实体背景（减少透明效果）" : "已恢复 Liquid Glass 控制层材质", "ok");
    };

    document.getElementById("btn-intel-save").onclick = async function () {
      const box = document.getElementById("intel-cfg-msg");
      try {
        const saved = await A.api("/api/intel/config", {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            provider: document.getElementById("cfg-provider").value,
            base_url: document.getElementById("cfg-base-url").value.trim(),
            model_id: document.getElementById("cfg-model-id").value.trim(),
            ai_api_key: document.getElementById("cfg-ai-key").value || null,
            timeout_sec: Number(document.getElementById("cfg-timeout").value || 15),
            budget_limit_usd: Number(document.getElementById("cfg-budget").value || 5),
            news_base_url: document.getElementById("cfg-news-url").value.trim(),
            news_api_key: document.getElementById("cfg-news-key").value || null,
          }),
        });
        box.innerHTML = '<div class="disclosure-banner disclosure-ok"><div>配置已加密落盘：模型 <code>' + A.esc(saved.model_id) + "</code> · AI Key <code>" + A.esc(saved.ai_api_key_masked || "未配置") + "</code>" + (saved.rotated_old_key_cleared ? " · 检测到域名变更，已自动清空旧域名 Key" : "") + "</div></div>";
      } catch (e) {
        box.innerHTML = A.errorState(e);
      }
    };

    document.getElementById("btn-intel-test").onclick = async function () {
      const box = document.getElementById("intel-cfg-msg");
      box.innerHTML = A.loadingState("正在使用配置的目标域名与模型执行连通测试...");
      try {
        const res = await A.api("/api/intel/config/test", { method: "POST" });
        box.innerHTML = '<div class="disclosure-banner ' + (res.ok ? "disclosure-ok" : "disclosure-warn") + '"><div>连通性测试 ' + (res.ok ? "成功" : "失败") + " (HTTP " + A.esc(res.status_code) + ") · 目标 <code>" + A.esc(res.endpoint) + "</code> · 模型 <code>" + A.esc(res.model_id) + "</code></div></div>";
      } catch (e) {
        box.innerHTML = A.errorState(e);
      }
    };

    document.getElementById("btn-src-add").onclick = async function () {
      const box = document.getElementById("intel-cfg-msg");
      try {
        await A.api("/api/intel/sources", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            name: document.getElementById("cfg-src-name").value.trim(),
            source_type: document.getElementById("cfg-src-type").value,
            url: document.getElementById("cfg-src-url").value.trim(),
          }),
        });
        A.toast("新闻源已添加", "ok");
        await window.AQTSPages.settings(el);
      } catch (e) {
        box.innerHTML = A.errorState(e);
      }
    };
  };
})();
