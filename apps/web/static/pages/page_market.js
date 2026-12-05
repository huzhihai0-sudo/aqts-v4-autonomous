/* AQTS Page: Professional Financial Chart Workspace (TradingView-style + Apple Liquid Glass Controls) */
window.AQTSPages = window.AQTSPages || {};

(function () {
  "use strict";
  const A = window.AQTS;
  const I = window.AQTSIcons;

  window.AQTSPages.market = async function renderMarket(el) {
    const exps = A.state.experiments.length ? A.state.experiments : await A.api("/api/experiments");
    A.state.experiments = exps;

    el.innerHTML =
      '<div class="page-header">' +
        '<div class="page-title-group">' +
          '<h1 class="page-title">专业金融图表工作区</h1>' +
          '<p class="page-subtitle">日线研究与实时行情遥测 · 原生 Canvas 2D 滚轮缩放、拖拽平移、WebSocket 实时推送与 HTTP 降级</p>' +
        "</div>" +
        '<div class="page-actions">' +
          '<button class="btn btn-secondary btn-sm" type="button" id="btn-toggle-inspector">' + I.icon("inspector", 15) + "检查器</button>" +
        "</div>" +
      "</div>" +
      '<div class="page-guide-bar"><strong>怎么看懂这一页？</strong> 下方下拉框选择已同步的长桥股票（或合成示例），上方实时行情遥测条展示推送来源、买卖盘口、市场时间与网络延迟；勾选指标可在右侧检查器查看每日精确开高低收。</div>' +
      '<div id="mkt-origin-banner"></div>' +
      '<section class="quote-telemetry-bar" id="mkt-quote-telemetry" aria-label="实时行情遥测条">' +
        '<div class="quote-telemetry-head">' +
          '<div class="quote-telemetry-title"><span>实时行情遥测</span><span class="status-pill status-neutral" id="qt-channel-pill">初始化中</span></div>' +
          '<div class="quote-telemetry-badges" id="qt-status-badges">' + A.quoteStatusBadge({ status_badge: "OFFLINE_DISABLED" }) + "</div>" +
        "</div>" +
        '<div class="quote-telemetry-grid" id="qt-telemetry-grid"></div>' +
      "</section>" +
      '<div class="glass-chart-bar" role="toolbar" aria-label="图表控制工具栏">' +
        '<div class="form-row" style="gap:8px;align-items:center;min-width:0;max-width:100%;">' +
          '<select id="mkt-sym" aria-label="选择标的" style="flex:1 1 180px;max-width:100%;min-width:0;">' + A.symbolOptions(A.state.selectedSymbol) + "</select>" +
          '<input id="mkt-start" type="date" aria-label="开始日期" value="' + A.esc(A.state.startDate) + '" style="flex:0 1 auto;max-width:100%;min-width:0;" />' +
          '<input id="mkt-end" type="date" aria-label="结束日期" value="' + A.esc(A.state.endDate) + '" style="flex:0 1 auto;max-width:100%;min-width:0;" />' +
          '<div class="segmented-control" role="group" aria-label="K线周期">' +
            '<button class="segmented-btn active" type="button" title="当前后端支持日线研究数据">日线 1D</button>' +
            '<button class="segmented-btn" type="button" disabled title="后端暂未提供分钟线数据">分钟 (未支持)</button>' +
          "</div>" +
          '<button class="btn btn-primary btn-sm" type="button" id="btn-mkt-load">加载行情</button>' +
        "</div>" +
        '<div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;min-width:0;max-width:100%;">' +
          '<select id="mkt-fill-run" aria-label="叠加回测成交点" style="flex:1 1 160px;max-width:100%;min-width:0;">' +
            '<option value="">不叠加买卖成交点</option>' +
            exps.slice(0, 12).map(function (e) {
              return '<option value="' + A.esc(e.run_id) + '">叠加: ' + A.esc(e.strategy_id) + " (" + A.esc(e.run_id.slice(-3)) + ")</option>";
            }).join("") +
          "</select>" +
          '<div class="segmented-control" role="group" aria-label="主图高度">' +
            '<button class="segmented-btn mkt-h-btn" data-h="compact" type="button">紧凑</button>' +
            '<button class="segmented-btn mkt-h-btn active" data-h="standard" type="button">标准</button>' +
            '<button class="segmented-btn mkt-h-btn" data-h="tall" type="button">扩展</button>' +
          "</div>" +
          '<button class="icon-btn" id="btn-zoom-in" type="button" title="放大 K 线" aria-label="放大 K 线">' + I.icon("plus", 15) + "</button>" +
          '<button class="icon-btn" id="btn-zoom-out" type="button" title="缩小 K 线" aria-label="缩小 K 线">' + I.icon("minus", 15) + "</button>" +
          '<button class="btn btn-secondary btn-sm" id="btn-zoom-reset" type="button">重置视图</button>' +
        "</div>" +
      "</div>" +
      '<div style="display:flex;flex-wrap:wrap;gap:6px;margin-bottom:12px;" aria-label="技术指标图层开关">' +
        '<button class="chip-toggle active" data-layer="ma10" type="button">MA10</button>' +
        '<button class="chip-toggle active" data-layer="ma30" type="button">MA30</button>' +
        '<button class="chip-toggle active" data-layer="bb" type="button">布林带 (20,2)</button>' +
        '<button class="chip-toggle active" data-layer="sr" type="button">20日支撑阻力</button>' +
        '<button class="chip-toggle active" data-layer="volume" type="button">成交量</button>' +
        '<button class="chip-toggle active" data-layer="macd" type="button">MACD</button>' +
        '<button class="chip-toggle active" data-layer="rsi" type="button">RSI(14)</button>' +
        '<button class="chip-toggle active" data-layer="fills" type="button">买卖成交点</button>' +
      "</div>" +
      '<div class="chart-workspace" id="mkt-workspace">' +
        '<section class="panel" style="padding:14px;">' +
          '<div class="chart-readout" id="mkt-readout">悬停图表查看 OHLC 与技术指标读数（支持滚轮缩放、拖拽平移、双击重置）</div>' +
          '<div class="chart-surface" id="mkt-canvas-wrap"><canvas id="canvas-kline" aria-label="专业金融K线与多指标图表"></canvas></div>' +
        "</section>" +
        '<aside class="panel chart-inspector" id="mkt-inspector" aria-label="标的信息与指标检查器">' +
          '<h2 class="card-title" style="margin-bottom:12px;">标的与信号检查器</h2>' +
          '<div id="mkt-inspector-body" class="kv-list"></div>' +
        "</aside>" +
      "</div>";

    let chart = null;
    let currentMeta = null;
    let loadSeq = 0;
    let quoteSeq = 0;
    let activeController = null;
    let quoteWs = null;
    let quotePollTimer = null;
    let quoteWsRetryTimer = null;
    let quoteStreamDisposed = false;

    function stopQuoteStream() {
      if (quotePollTimer) {
        clearTimeout(quotePollTimer);
        quotePollTimer = null;
      }
      if (quoteWsRetryTimer) {
        clearTimeout(quoteWsRetryTimer);
        quoteWsRetryTimer = null;
      }
      if (quoteWs) {
        try {
          quoteWs.onopen = null;
          quoteWs.onmessage = null;
          quoteWs.onerror = null;
          quoteWs.onclose = null;
          quoteWs.close();
        } catch (_e) {
          /* ignore close error */
        }
        quoteWs = null;
      }
    }

    A.registerCleanup(function () {
      loadSeq += 1;
      quoteStreamDisposed = true;
      stopQuoteStream();
      if (activeController) {
        activeController.abort();
        activeController = null;
      }
    });

    function renderQuoteTelemetry(quote, channelLabel) {
      const grid = document.getElementById("qt-telemetry-grid");
      const badgesEl = document.getElementById("qt-status-badges");
      const chEl = document.getElementById("qt-channel-pill");
      if (!grid || !badgesEl) return;

      const q = quote || {};
      const sym = q.symbol || document.getElementById("mkt-sym")?.value || A.state.selectedSymbol || "--";
      const cur = q.currency || A.inferCurrency(sym);
      const lastPx = q.last_price != null ? A.formatMoney(q.last_price, cur) : "--";
      const bidPx = q.bid != null ? A.formatMoney(q.bid, cur) + (q.bid_size != null ? " × " + q.bid_size : "") : "--";
      const askPx = q.ask != null ? A.formatMoney(q.ask, cur) + (q.ask_size != null ? " × " + q.ask_size : "") : "--";
      const volNum = A.parseFiniteNumber(q.volume);
      const volText = volNum !== null ? volNum.toLocaleString("en-US") : "--";
      const mktTime = A.formatTimestamp(q.market_time_exchange_tz || q.market_time_utc);
      const recvTime = A.formatTimestamp(q.received_at_utc);
      const latNum = A.parseFiniteNumber(q.latency_ms);
      const latText = latNum !== null ? latNum.toFixed(1) + " ms" : "--";

      if (chEl && channelLabel) {
        chEl.textContent = channelLabel;
        chEl.className = "status-pill " + (channelLabel.includes("WS") ? "status-ok" : "status-info");
      }

      const badgeParts = [A.quoteStatusBadge(q)];
      if (q.stale === true && String(q.status_badge || "").toUpperCase() !== "STALE") {
        badgeParts.push('<span class="status-pill status-warn">延迟</span>');
      }
      if (String(q.market_session_state || "").toUpperCase() === "CLOSED" && String(q.status_badge || "").toUpperCase() !== "MARKET_CLOSED") {
        badgeParts.push('<span class="status-pill status-warn">休市</span>');
      }
      if (String(q.entitlement_status || "").toUpperCase() === "PERMISSION_INSUFFICIENT" && String(q.status_badge || "").toUpperCase() !== "PERMISSION_INSUFFICIENT") {
        badgeParts.push('<span class="status-pill status-danger">权限不足</span>');
      }
      if (String(q.connection_state || "").toUpperCase() === "OFFLINE_DISABLED" && String(q.status_badge || "").toUpperCase() !== "OFFLINE_DISABLED") {
        badgeParts.push('<span class="status-pill status-neutral">离线模式</span>');
      }
      badgesEl.innerHTML = badgeParts.join("");

      const cells = [
        ["数据来源", q.source || "OFFLINE_DISABLED"],
        ["股票代码", sym],
        ["最新价", lastPx],
        ["Bid", bidPx],
        ["Ask", askPx],
        ["成交量", volText],
        ["市场时间", mktTime],
        ["本地接收时间", recvTime],
        ["延迟", latText],
        ["连接状态", q.connection_state || "OFFLINE_DISABLED"],
        ["权限状态", q.entitlement_status || "OFFLINE_DISABLED"],
      ];

      grid.innerHTML = cells.map(function (c) {
        return (
          '<div class="quote-telemetry-cell">' +
            '<span class="quote-telemetry-label">' + A.esc(c[0]) + "</span>" +
            '<span class="quote-telemetry-val" title="' + A.esc(c[1]) + '">' + A.esc(c[1]) + "</span>" +
          "</div>"
        );
      }).join("");
    }

    async function fetchQuoteHttpOnce(sym, seqToken) {
      if (quoteStreamDisposed || !el.isConnected) return;
      const activeSeq = seqToken ?? quoteSeq;
      try {
        const res = await fetch("/api/quotes/live?symbols=" + encodeURIComponent(sym));
        if (activeSeq !== quoteSeq || quoteStreamDisposed || !el.isConnected) return;
        if (!res.ok) {
          renderQuoteTelemetry({
            symbol: sym,
            source: "HTTP_UNAVAILABLE",
            connection_state: "DISCONNECTED",
            entitlement_status: "UNAVAILABLE",
            status_badge: "UNAVAILABLE",
          }, "HTTP 降级");
          return;
        }
        const rawText = typeof res.text === "function" ? await res.text() : "";
        const data = rawText ? JSON.parse(rawText) : (typeof res.json === "function" ? await res.json() : {});
        const first = Array.isArray(data.quotes) && data.quotes.length ? data.quotes[0] : null;
        if (first) {
          renderQuoteTelemetry(first, data.status === "OFFLINE_DISABLED" ? "离线模式" : "HTTP 降级");
        }
      } catch (_e) {
        renderQuoteTelemetry({
          symbol: sym,
          source: "HTTP_ERROR",
          connection_state: "DISCONNECTED",
          entitlement_status: "UNAVAILABLE",
          status_badge: "UNAVAILABLE",
        }, "HTTP 降级");
      }
    }

    function startHttpFallback(sym) {
      if (quotePollTimer || quoteStreamDisposed || !el.isConnected) return;
      fetchQuoteHttpOnce(sym);
      const hasBrowserLocation = typeof window !== "undefined" && window.location && window.location.host;
      if (!hasBrowserLocation) return;
      function schedulePoll() {
        quotePollTimer = setTimeout(async function () {
          quotePollTimer = null;
          if (quoteStreamDisposed || !el.isConnected) return;
          await fetchQuoteHttpOnce(sym);
          if (!quoteStreamDisposed && el.isConnected && !quoteWs) {
            schedulePoll();
          }
        }, 5000);
      }
      schedulePoll();
    }

    function startQuoteStream(sym) {
      stopQuoteStream();
      if (quoteStreamDisposed || !el.isConnected || !sym) return;

      renderQuoteTelemetry({
        symbol: sym,
        source: "CONNECTING",
        connection_state: "CONNECTING",
        entitlement_status: "UNKNOWN",
        status_badge: "OFFLINE_DISABLED",
      }, "连接 WS...");

      fetchQuoteHttpOnce(sym);

      const hasBrowserLocation = typeof window !== "undefined" && window.location && window.location.host;
      if (typeof WebSocket !== "function" || !hasBrowserLocation) {
        startHttpFallback(sym);
        return;
      }

      try {
        const ws = new WebSocket(A.wsUrl("/ws/quotes?symbols=" + encodeURIComponent(sym)));
        quoteWs = ws;

        ws.onopen = function () {
          if (quoteStreamDisposed || quoteWs !== ws) return;
          if (quotePollTimer) {
            clearTimeout(quotePollTimer);
            quotePollTimer = null;
          }
          try {
            ws.send(JSON.stringify({ action: "subscribe", symbols: [sym] }));
          } catch (_e) {
            /* ignore send error */
          }
        };

        ws.onmessage = function (ev) {
          if (quoteStreamDisposed || quoteWs !== ws) return;
          try {
            const msg = JSON.parse(ev.data);
            if (msg.type === "quote" && msg.quote) {
              renderQuoteTelemetry(msg.quote, "WS 实时");
            } else if (msg.type === "snapshot" && Array.isArray(msg.quotes) && msg.quotes.length) {
              const modeStr = String(msg.mode || "").toUpperCase();
              const label = modeStr === "OFFLINE_REPLAY" ? "离线模式" : "WS 快照";
              renderQuoteTelemetry(msg.quotes[0], label);
            } else if (msg.type === "status") {
              renderQuoteTelemetry({
                symbol: sym,
                source: msg.status || "STATUS",
                connection_state: msg.connection_state || "DISCONNECTED",
                entitlement_status: msg.status === "OFFLINE_DISABLED" ? "OFFLINE_DISABLED" : "UNKNOWN",
                status_badge: msg.status || "UNAVAILABLE",
              }, msg.status === "OFFLINE_DISABLED" ? "离线模式" : "WS 状态");
            }
          } catch (_e) {
            /* ignore malformed WS frame */
          }
        };

        ws.onerror = function () {
          if (quoteStreamDisposed || quoteWs !== ws) return;
          startHttpFallback(sym);
        };

        ws.onclose = function () {
          if (quoteStreamDisposed || quoteWs !== ws) return;
          quoteWs = null;
          startHttpFallback(sym);
        };
      } catch (_e) {
        startHttpFallback(sym);
      }
    }

    function clearStaleMarketView() {
      currentMeta = null;
      if (chart) {
        chart.destroy();
        chart = null;
      }
      const insp = document.getElementById("mkt-inspector-body");
      if (insp) insp.innerHTML = "";
      const readout = document.getElementById("mkt-readout");
      if (readout) readout.innerHTML = "";
      const banner = document.getElementById("mkt-origin-banner");
      if (banner) banner.innerHTML = "";
    }

    function updateInspector(bar, fills) {
      const box = document.getElementById("mkt-inspector-body");
      if (!box || !bar || !currentMeta) return;
      const cur = A.inferCurrency(currentMeta.symbol, currentMeta.market);
      const openPx = A.parseFiniteNumber(bar.open);
      const closePx = A.parseFiniteNumber(bar.close);
      const prevClosePx = A.parseFiniteNumber(bar.prev_close);
      const prevChg = typeof bar.pct_vs_prev_close === "number" && Number.isFinite(bar.pct_vs_prev_close)
        ? bar.pct_vs_prev_close
        : (prevClosePx !== null && prevClosePx !== 0 && closePx !== null ? ((closePx - prevClosePx) / prevClosePx) * 100 : null);
      const ocChg = typeof bar.pct_vs_open === "number" && Number.isFinite(bar.pct_vs_open)
        ? bar.pct_vs_open
        : (openPx !== null && openPx !== 0 && closePx !== null ? ((closePx - openPx) / openPx) * 100 : null);
      const prevChgFmt = A.formatSignedPct(prevChg);
      const ocChgFmt = A.formatSignedPct(ocChg);
      const volNum = A.parseFiniteNumber(bar.volume);
      const volText = volNum !== null ? volNum.toLocaleString("en-US") : "N/A";
      const finLabel = bar.finality === "PROVISIONAL_INTRADAY" ? "盘中临时快照 (未收盘)" : "FINAL_EOD (完整收盘)";
      const adjLabel = bar.adjustment_basis === "RAW_UNADJUSTED" ? "未复权" : (bar.adjustment_basis || "未复权");
      let trendNote = "均线数据不足";
      if (bar.ma10 != null && bar.ma30 != null) {
        trendNote = bar.ma10 > bar.ma30 ? "短均线位于长均线上方（偏多结构）" : "短均线位于长均线下方（偏空结构）";
      }
      let rsiNote = "中性区间";
      if (bar.rsi14 != null) {
        if (bar.rsi14 >= 70) rsiNote = "RSI ≥ 70（超买观察区）";
        else if (bar.rsi14 <= 30) rsiNote = "RSI ≤ 30（超卖观察区）";
      }

      box.innerHTML =
        '<div class="kv-row"><span class="kv-key">标的代码</span><span class="kv-val">' + A.esc(currentMeta.symbol) + "</span></div>" +
        '<div class="kv-row"><span class="kv-key">市场 / 币种</span><span class="kv-val">' + A.esc(currentMeta.market) + " · " + cur + "</span></div>" +
        '<div class="kv-row"><span class="kv-key">数据来源</span><span class="kv-val">' + A.originPill(currentMeta.origin_tag) + "</span></div>" +
        '<div class="kv-row"><span class="kv-key">数据状态 / 口径</span><span class="kv-val">' + A.esc(finLabel + " · " + adjLabel) + "</span></div>" +
        (bar.data_version ? '<div class="kv-row"><span class="kv-key">数据版本 / 可得时间</span><span class="kv-val"><code>' + A.esc(bar.data_version) + "</code> · " + A.esc(A.formatTimestamp(bar.available_at_utc)) + "</span></div>" : "") +
        '<div class="kv-row"><span class="kv-key">数据质量分</span><span class="kv-val">' + A.esc(currentMeta.quality_score ?? "N/A") + " / 100</span></div>" +
        '<div class="kv-row"><span class="kv-key">交易日</span><span class="kv-val">' + A.esc(bar.date) + "</span></div>" +
        '<div class="kv-row"><span class="kv-key">收盘价</span><span class="kv-val ' + prevChgFmt.cls + '">' + A.formatMoney(bar.close, cur) + "</span></div>" +
        '<div class="kv-row"><span class="kv-key">较前收涨跌 (未复权)</span><span class="kv-val ' + prevChgFmt.cls + '">' + prevChgFmt.text + (prevClosePx !== null ? " (前收 " + A.formatNum(prevClosePx) + ")" : " (缺前收)") + "</span></div>" +
        '<div class="kv-row"><span class="kv-key">日内收/开 (C/O)</span><span class="kv-val ' + ocChgFmt.cls + '">' + ocChgFmt.text + "</span></div>" +
        '<div class="kv-row"><span class="kv-key">开 / 高 / 低</span><span class="kv-val">' + A.formatNum(bar.open) + " / " + A.formatNum(bar.high) + " / " + A.formatNum(bar.low) + "</span></div>" +
        '<div class="kv-row"><span class="kv-key">成交量</span><span class="kv-val">' + A.esc(volText) + "</span></div>" +
        '<div class="kv-row"><span class="kv-key">MA10 / MA30</span><span class="kv-val">' + A.formatNum(bar.ma10) + " / " + A.formatNum(bar.ma30) + "</span></div>" +
        '<div class="kv-row"><span class="kv-key">布林上下轨</span><span class="kv-val">' + A.formatNum(bar.bb_upper) + " / " + A.formatNum(bar.bb_lower) + "</span></div>" +
        '<div class="kv-row"><span class="kv-key">MACD / Signal</span><span class="kv-val">' + A.formatNum(bar.macd, 3) + " / " + A.formatNum(bar.macd_signal, 3) + "</span></div>" +
        '<div class="kv-row"><span class="kv-key">RSI(14)</span><span class="kv-val">' + A.formatNum(bar.rsi14, 2) + "</span></div>" +
        '<div class="kv-row"><span class="kv-key">20日阻力 / 支撑</span><span class="kv-val">' + A.formatNum(bar.sr_high) + " / " + A.formatNum(bar.sr_low) + "</span></div>" +
        '<div style="margin-top:10px;padding:10px;border-radius:8px;background:var(--bg-surface-secondary);font-size:12.5px;color:var(--text-secondary);">' +
          "<strong>技术形态解读（仅供参考）</strong><br/>• " + A.esc(trendNote) + "<br/>• " + A.esc(rsiNote) +
          (fills && fills.length ? "<br/>• 当日成交：" + fills.map(function (f) { return A.esc(f.side + " " + f.quantity + "@" + f.fill_price); }).join("；") : "") +
        "</div>";
    }

    async function loadMarket() {
      const seq = ++loadSeq;
      if (activeController) {
        activeController.abort();
      }
      const controller = new AbortController();
      activeController = controller;

      const sym = document.getElementById("mkt-sym").value;
      const start = document.getElementById("mkt-start").value;
      const end = document.getElementById("mkt-end").value;
      const fillRunId = document.getElementById("mkt-fill-run").value;
      A.selectSymbol(sym);
      const nextHash = "#/market?symbol=" + encodeURIComponent(A.state.selectedSymbol || sym);
      if (typeof window !== "undefined" && window.location && window.location.hash !== nextHash && window.history && window.history.replaceState) {
        try { window.history.replaceState(null, "", nextHash); } catch (_e) { /* ignore */ }
      }
      const wlItem = A.state.watchlist.find(function (x) { return x.symbol === sym; });
      const mkt = wlItem ? wlItem.market : (sym.toUpperCase().endsWith(".HK") ? "HK" : "US");

      quoteSeq += 1;
      startQuoteStream(sym);

      A.setTaskStatus("加载行情...", "info");
      try {
        const data = await A.api(
          "/api/market-data/bars?symbol=" + encodeURIComponent(sym) +
          "&market=" + encodeURIComponent(mkt) +
          "&start_date=" + encodeURIComponent(start) +
          "&end_date=" + encodeURIComponent(end),
          { signal: controller.signal }
        );
        if (seq !== loadSeq || !el.isConnected) return;

        let orders = [];
        if (fillRunId) {
          try {
            const bt = await A.api(
              "/api/backtests/" + encodeURIComponent(fillRunId),
              { signal: controller.signal }
            );
            if (seq !== loadSeq || !el.isConnected) return;
            orders = (bt.orders || []).filter(function (o) {
              return o.status === "FILLED" && String(o.symbol).toUpperCase() === sym.toUpperCase();
            });
          } catch (fillErr) {
            if (fillErr && fillErr.name === "AbortError") throw fillErr;
            if (seq !== loadSeq || !el.isConnected) return;
            orders = [];
          }
        }

        if (seq !== loadSeq || !el.isConnected) return;

        if (!data.bars || !data.bars.length) {
          clearStaleMarketView();
          document.getElementById("mkt-origin-banner").innerHTML = A.syntheticBanner(data.origin_tag, "行情图表");
          document.getElementById("mkt-canvas-wrap").innerHTML = A.emptyState("所选区间无 K 线数据", "请调整日期范围或在「金融数据中心」导入该标的。");
          A.setTaskStatus("IDLE", "ok");
          return;
        }

        currentMeta = data;
        const warnParts = [];
        if (A.state.symbolWarning) {
          warnParts.push('<div class="disclosure-banner disclosure-warn" id="mkt-symbol-warning"><div><strong>标的切换提示：</strong>' + A.esc(A.state.symbolWarning) + "</div></div>");
        }
        if ((data.provisional_bar_count || 0) > 0) {
          const provBar = (data.bars || []).find(function (x) { return x.finality === "PROVISIONAL_INTRADAY"; }) || {};
          warnParts.push(
            '<div class="disclosure-banner disclosure-warn" id="mkt-provisional-banner"><div><strong>非完整收盘日线警示 (PROVISIONAL_INTRADAY)：</strong>当前区间包含 <strong>' +
            A.esc(data.provisional_bar_count) + "</strong> 条盘中临时快照（如 " + A.esc(provBar.date || "--") +
            " 采集于 <code>" + A.esc(provBar.available_at_utc || "--") + "</code>，早于常规收盘 <code>" + A.esc(provBar.expected_close_utc || "--") +
            "</code> · 版本 <code>" + A.esc(provBar.data_version || "--") + "</code>），禁止当作最终 EOD 收盘成交量使用。</div></div>"
          );
        }
        document.getElementById("mkt-origin-banner").innerHTML = A.syntheticBanner(data.origin_tag, "行情图表") + warnParts.join("");
        if (chart) chart.destroy();
        const wrap = document.getElementById("mkt-canvas-wrap");
        if (!document.getElementById("canvas-kline")) {
          wrap.innerHTML = '<canvas id="canvas-kline" aria-label="专业金融K线与多指标图表"></canvas>';
        }
        const activeLayers = {};
        el.querySelectorAll("[data-layer]").forEach(function (btn) {
          activeLayers[btn.dataset.layer] = btn.classList.contains("active");
        });
        chart = window.AQTSCharts.createKlineView({
          canvas: document.getElementById("canvas-kline"),
          readoutEl: document.getElementById("mkt-readout"),
          bars: data.bars,
          orders: orders,
          layers: activeLayers,
          onHover: updateInspector,
        });
        A.registerCleanup(chart.destroy);
        A.setTaskStatus("IDLE", "ok");
      } catch (e) {
        if ((e && e.name === "AbortError") || seq !== loadSeq || !el.isConnected) return;
        clearStaleMarketView();
        A.setTaskStatus("ERROR", "danger");
        document.getElementById("mkt-canvas-wrap").innerHTML = A.errorState(e);
      } finally {
        if (activeController === controller) {
          activeController = null;
        }
      }
    }

    document.getElementById("btn-mkt-load").onclick = loadMarket;
    document.getElementById("mkt-sym").onchange = loadMarket;
    document.getElementById("mkt-fill-run").onchange = loadMarket;
    document.getElementById("btn-zoom-in").onclick = function () { if (chart) chart.zoomIn(); };
    document.getElementById("btn-zoom-out").onclick = function () { if (chart) chart.zoomOut(); };
    document.getElementById("btn-zoom-reset").onclick = function () { if (chart) chart.reset(); };
    document.getElementById("btn-toggle-inspector").onclick = function () {
      document.getElementById("mkt-workspace").classList.toggle("inspector-hidden");
      if (chart) chart.reset();
    };

    el.querySelectorAll("[data-layer]").forEach(function (btn) {
      btn.onclick = function () {
        btn.classList.toggle("active");
        if (chart) chart.setLayer(btn.dataset.layer, btn.classList.contains("active"));
      };
    });

    el.querySelectorAll(".mkt-h-btn").forEach(function (btn) {
      btn.onclick = function () {
        el.querySelectorAll(".mkt-h-btn").forEach(function (b) { b.classList.remove("active"); });
        btn.classList.add("active");
        if (chart) chart.setHeightMode(btn.dataset.h);
      };
    });

    await loadMarket();
  };
})();
