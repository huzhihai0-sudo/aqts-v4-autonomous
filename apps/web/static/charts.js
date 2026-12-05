/* AQTS High-DPI Native HTML5 Canvas 2D Financial Chart Engine (Zero External Dependencies) */
window.AQTSCharts = (function () {
  "use strict";

  function readColors() {
    const cs = getComputedStyle(document.documentElement);
    const get = function (name, fallback) {
      const v = cs.getPropertyValue(name);
      return v ? v.trim() : fallback;
    };
    return {
      bg: get("--bg-canvas", "#ffffff"),
      grid: get("--chart-grid", "rgba(0,0,0,0.08)"),
      axis: get("--chart-axis", "#515154"),
      text: get("--text-primary", "#1d1d1f"),
      crosshair: get("--chart-crosshair", "rgba(0,0,0,0.35)"),
      up: get("--color-up", "#137a3a"),
      down: get("--color-down", "#c92a2a"),
      ma10: get("--chart-ma10", "#d97706"),
      ma30: get("--chart-ma30", "#0066cc"),
      bb: get("--chart-bb", "#7c3aed"),
      srHigh: get("--chart-sr-high", "#b45309"),
      srLow: get("--chart-sr-low", "#0f766e"),
      rsi: get("--chart-rsi", "#7c3aed"),
      macd: get("--chart-macd", "#0066cc"),
      macdSig: get("--chart-macd-sig", "#d97706"),
      volume: get("--chart-volume", "rgba(0,0,0,0.16)"),
      accent: get("--accent-bg", "#007aff"),
    };
  }

  function setupCanvas(canvas, cssHeight) {
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    const rect = canvas.getBoundingClientRect();
    const w = Math.max(300, Math.floor(rect.width || canvas.parentElement.clientWidth || 720));
    const h = cssHeight;
    canvas.width = Math.floor(w * dpr);
    canvas.height = Math.floor(h * dpr);
    canvas.style.height = h + "px";
    const ctx = canvas.getContext("2d");
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    return { ctx: ctx, w: w, h: h };
  }

  function fmt(v, d) {
    return typeof v === "number" && Number.isFinite(v) ? v.toFixed(d == null ? 2 : d) : "-";
  }

  function drawHGrid(ctx, colors, left, right, top, bottom, minV, maxV, steps, suffix) {
    ctx.save();
    ctx.strokeStyle = colors.grid;
    ctx.fillStyle = colors.axis;
    ctx.font = '11px ui-monospace, SFMono-Regular, Menlo, Consolas, monospace';
    ctx.textAlign = "right";
    ctx.textBaseline = "middle";
    const span = maxV - minV || 1;
    for (let i = 0; i <= steps; i++) {
      const ratio = i / steps;
      const y = top + (bottom - top) * ratio;
      const val = maxV - span * ratio;
      ctx.beginPath();
      ctx.moveTo(left, y);
      ctx.lineTo(right, y);
      ctx.stroke();
      ctx.fillText(fmt(val, 2) + (suffix || ""), left - 6, y);
    }
    ctx.restore();
  }

  function drawXLabels(ctx, colors, dates, startIdx, endIdx, left, plotW, yPos) {
    const count = endIdx - startIdx;
    if (count <= 0) return;
    const maxTicks = Math.max(2, Math.min(6, Math.floor(plotW / 92)));
    const ticks = Math.min(maxTicks, count);
    ctx.save();
    ctx.fillStyle = colors.axis;
    ctx.font = '11px ui-monospace, SFMono-Regular, Menlo, Consolas, monospace';
    ctx.textBaseline = "top";
    for (let t = 0; t < ticks; t++) {
      const ratio = ticks === 1 ? 0.5 : t / (ticks - 1);
      const idx = Math.min(endIdx - 1, startIdx + Math.round(ratio * (count - 1)));
      const x = left + ((idx - startIdx + 0.5) / count) * plotW;
      ctx.textAlign = t === 0 ? "left" : (t === ticks - 1 ? "right" : "center");
      ctx.fillText(dates[idx] || "", x, yPos);
    }
    ctx.restore();
  }

  function createKlineView(opts) {
    const canvas = opts.canvas;
    const bars = Array.isArray(opts.bars) ? opts.bars : [];
    const orders = Array.isArray(opts.orders) ? opts.orders : [];
    const readoutEl = opts.readoutEl || null;
    const onHover = typeof opts.onHover === "function" ? opts.onHover : null;

    const layers = Object.assign(
      { ma10: true, ma30: true, bb: true, sr: true, volume: true, fills: true, macd: true, rsi: true },
      opts.layers || {}
    );
    let heightMode = opts.heightMode || "standard"; // compact | standard | tall

    const fillsByDate = {};
    orders.forEach(function (o) {
      if (o.status !== "FILLED" || !o.fill_date) return;
      if (!fillsByDate[o.fill_date]) fillsByDate[o.fill_date] = [];
      fillsByDate[o.fill_date].push(o);
    });

    let startIdx = Math.max(0, bars.length - 90);
    let endIdx = bars.length;
    let hoverIdx = bars.length - 1;
    let dragging = false;
    let dragStartX = 0;
    let dragOrigStart = 0;
    let dragOrigEnd = 0;

    function clampView() {
      const minSpan = Math.min(12, bars.length);
      let span = endIdx - startIdx;
      if (span < minSpan) span = minSpan;
      if (span > bars.length) span = bars.length;
      if (startIdx < 0) startIdx = 0;
      if (startIdx + span > bars.length) startIdx = Math.max(0, bars.length - span);
      endIdx = startIdx + span;
    }

    function computeHeight() {
      const baseMain = heightMode === "tall" ? 390 : heightMode === "compact" ? 240 : 310;
      return baseMain + (layers.macd ? 105 : 0) + (layers.rsi ? 95 : 0) + 28;
    }

    function updateReadout(idx) {
      if (!bars.length) return;
      const b = bars[Math.max(0, Math.min(bars.length - 1, idx))];
      if (!b) return;
      if (readoutEl) {
        const hasPrev = typeof b.pct_vs_prev_close === "number" && Number.isFinite(b.pct_vs_prev_close);
        const hasOC = typeof b.open === "number" && Number.isFinite(b.open) && b.open !== 0 && typeof b.close === "number" && Number.isFinite(b.close);
        const chgPrev = hasPrev ? b.pct_vs_prev_close : null;
        const chgOC = typeof b.pct_vs_open === "number" && Number.isFinite(b.pct_vs_open)
          ? b.pct_vs_open
          : (hasOC ? ((b.close - b.open) / b.open) * 100 : null);
        const prevCls = chgPrev === null ? "fin-neutral" : (chgPrev >= 0 ? "fin-up" : "fin-down");
        const prevText = chgPrev === null ? "N/A" : ((chgPrev >= 0 ? "+" : "") + chgPrev.toFixed(2) + "%");
        const ocCls = chgOC === null ? "fin-neutral" : (chgOC >= 0 ? "fin-up" : "fin-down");
        const ocText = chgOC === null ? "N/A" : ((chgOC >= 0 ? "+" : "") + chgOC.toFixed(2) + "%");
        const volText = typeof b.volume === "number" && Number.isFinite(b.volume) ? b.volume.toLocaleString("en-US") : "N/A";
        const finTag = b.finality === "PROVISIONAL_INTRADAY" ? '<span class="status-pill status-warn">盘中临时快照</span>' : "";
        readoutEl.innerHTML =
          "<span><strong>" + b.date + "</strong> " + finTag + "</span>" +
          "<span>开 " + fmt(b.open) + "</span>" +
          "<span>高 " + fmt(b.high) + "</span>" +
          "<span>低 " + fmt(b.low) + "</span>" +
          "<span><strong>收 " + fmt(b.close) + "</strong></span>" +
          '<span class="' + prevCls + '">较前收 ' + prevText + "</span>" +
          '<span class="' + ocCls + '">收/开(C/O) ' + ocText + "</span>" +
          "<span>量 " + volText + "</span>" +
          (layers.ma10 && b.ma10 != null ? "<span>MA10 " + fmt(b.ma10) + "</span>" : "") +
          (layers.ma30 && b.ma30 != null ? "<span>MA30 " + fmt(b.ma30) + "</span>" : "") +
          (layers.rsi && b.rsi14 != null ? "<span>RSI14 " + fmt(b.rsi14) + "</span>" : "");
      }
      const fills=fillsByDate[b.date]||[];
      canvas.title=[b.date,"开 "+b.open+" 高 "+b.high+" 低 "+b.low+" 收 "+b.close,...fills.map(o=>o.side+" "+o.quantity+" @ "+o.fill_price)].join(" | ");
      if (onHover) onHover(b, fills);
    }

    function draw() {
      if (!canvas || !bars.length) return;
      clampView();
      const colors = readColors();
      const totalH = computeHeight();
      const setup = setupCanvas(canvas, totalH);
      const ctx = setup.ctx;
      const w = setup.w;
      const h = setup.h;

      ctx.fillStyle = colors.bg;
      ctx.fillRect(0, 0, w, h);

      const left = 64;
      const right = w - 16;
      const plotW = Math.max(120, right - left);
      const slice = bars.slice(startIdx, endIdx);
      const n = slice.length;
      if (!n) return;

      const mainTop = 14;
      const mainH = heightMode === "tall" ? 370 : heightMode === "compact" ? 220 : 290;
      const mainBottom = mainTop + mainH;

      let minP = Infinity;
      let maxP = -Infinity;
      let maxVol = 0;
      slice.forEach(function (b) {
        if (b.low < minP) minP = b.low;
        if (b.high > maxP) maxP = b.high;
        if (layers.bb && b.bb_lower != null && b.bb_lower < minP) minP = b.bb_lower;
        if (layers.bb && b.bb_upper != null && b.bb_upper > maxP) maxP = b.bb_upper;
        if (layers.sr && b.sr_low != null && b.sr_low < minP) minP = b.sr_low;
        if (layers.sr && b.sr_high != null && b.sr_high > maxP) maxP = b.sr_high;
        if (b.volume > maxVol) maxVol = b.volume;
      });
      const pad = (maxP - minP || 1) * 0.08;
      minP -= pad;
      maxP += pad;

      function xAt(i) {
        return left + ((i + 0.5) / n) * plotW;
      }
      function yPrice(v) {
        return mainTop + ((maxP - v) / (maxP - minP || 1)) * mainH;
      }

      drawHGrid(ctx, colors, left, right, mainTop, mainBottom, minP, maxP, 5, "");

      // Volume Histogram (bottom 18% of main panel)
      if (layers.volume && maxVol > 0) {
        const volH = mainH * 0.18;
        const barW = Math.max(1.5, (plotW / n) * 0.62);
        ctx.save();
        ctx.fillStyle = colors.volume;
        slice.forEach(function (b, i) {
          const vh = (b.volume / maxVol) * volH;
          ctx.fillRect(xAt(i) - barW / 2, mainBottom - vh, barW, vh);
        });
        ctx.restore();
      }

      // Bollinger Bands
      if (layers.bb) {
        ctx.save();
        ctx.strokeStyle = colors.bb;
        ctx.lineWidth = 1.1;
        ctx.globalAlpha = 0.72;
        ["bb_upper", "bb_lower"].forEach(function (key) {
          ctx.beginPath();
          let started = false;
          slice.forEach(function (b, i) {
            if (b[key] == null) return;
            const x = xAt(i), y = yPrice(b[key]);
            if (!started) { ctx.moveTo(x, y); started = true; } else ctx.lineTo(x, y);
          });
          ctx.stroke();
        });
        ctx.restore();
      }

      // Support / Resistance (20D rolling from backend)
      if (layers.sr) {
        ctx.save();
        ctx.setLineDash([4, 4]);
        ctx.lineWidth = 1.1;
        [
          ["sr_high", colors.srHigh],
          ["sr_low", colors.srLow],
        ].forEach(function (pair) {
          ctx.strokeStyle = pair[1];
          ctx.beginPath();
          let started = false;
          slice.forEach(function (b, i) {
            if (b[pair[0]] == null) return;
            const x = xAt(i), y = yPrice(b[pair[0]]);
            if (!started) { ctx.moveTo(x, y); started = true; } else ctx.lineTo(x, y);
          });
          ctx.stroke();
        });
        ctx.restore();
      }

      // Candlesticks
      const candleW = Math.max(2, Math.min(12, (plotW / n) * 0.66));
      slice.forEach(function (b, i) {
        const x = xAt(i);
        const up = b.close >= b.open;
        const col = up ? colors.up : colors.down;
        ctx.strokeStyle = col;
        ctx.fillStyle = col;
        ctx.lineWidth = 1.2;
        ctx.beginPath();
        ctx.moveTo(x, yPrice(b.high));
        ctx.lineTo(x, yPrice(b.low));
        ctx.stroke();
        const yO = yPrice(b.open);
        const yC = yPrice(b.close);
        const bodyY = Math.min(yO, yC);
        const bodyH = Math.max(1.5, Math.abs(yC - yO));
        ctx.fillRect(x - candleW / 2, bodyY, candleW, bodyH);
      });

      // Moving Averages
      function drawLine(key, color, width) {
        ctx.save();
        ctx.strokeStyle = color;
        ctx.lineWidth = width;
        ctx.beginPath();
        let started = false;
        slice.forEach(function (b, i) {
          if (b[key] == null) return;
          const x = xAt(i), y = yPrice(b[key]);
          if (!started) { ctx.moveTo(x, y); started = true; } else ctx.lineTo(x, y);
        });
        ctx.stroke();
        ctx.restore();
      }
      if (layers.ma10) drawLine("ma10", colors.ma10, 1.5);
      if (layers.ma30) drawLine("ma30", colors.ma30, 1.5);

      // Buy / Sell Fill Markers
      if (layers.fills) {
        slice.forEach(function (b, i) {
          const dayOrders = fillsByDate[b.date];
          if (!dayOrders) return;
          dayOrders.forEach(function (o, k) {
            const x = xAt(i);
            const isBuy = String(o.side).toUpperCase() === "BUY";
            const y = isBuy ? yPrice(b.low) + 12 + k * 10 : yPrice(b.high) - 12 - k * 10;
            ctx.save();
            ctx.fillStyle = isBuy ? colors.up : colors.down;
            ctx.beginPath();
            if (isBuy) {
              ctx.moveTo(x, y - 6);
              ctx.lineTo(x - 5, y + 4);
              ctx.lineTo(x + 5, y + 4);
            } else {
              ctx.moveTo(x, y + 6);
              ctx.lineTo(x - 5, y - 4);
              ctx.lineTo(x + 5, y - 4);
            }
            ctx.closePath();
            ctx.fill();
            ctx.restore();
          });
        });
      }

      let cursorY = mainBottom + 14;

      // MACD Sub-panel
      if (layers.macd) {
        const mTop = cursorY;
        const mH = 88;
        const mBot = mTop + mH;
        let maxAbs = 0.01;
        slice.forEach(function (b) {
          [b.macd, b.macd_signal, b.macd_hist].forEach(function (v) {
            if (v != null && Math.abs(v) > maxAbs) maxAbs = Math.abs(v);
          });
        });
        const yM = function (v) { return mTop + ((maxAbs - v) / (2 * maxAbs)) * mH; };
        drawHGrid(ctx, colors, left, right, mTop, mBot, -maxAbs, maxAbs, 2, "");
        ctx.fillStyle = colors.axis;
        ctx.font = '11px -apple-system, sans-serif';
        ctx.fillText("MACD (12,26,9)", left + 4, mTop + 10);
        const bw = Math.max(1.5, (plotW / n) * 0.55);
        slice.forEach(function (b, i) {
          if (b.macd_hist == null) return;
          const x = xAt(i), y0 = yM(0), yv = yM(b.macd_hist);
          ctx.fillStyle = b.macd_hist >= 0 ? colors.up : colors.down;
          ctx.globalAlpha = 0.5;
          ctx.fillRect(x - bw / 2, Math.min(y0, yv), bw, Math.max(1, Math.abs(yv - y0)));
          ctx.globalAlpha = 1;
        });
        [
          ["macd", colors.macd],
          ["macd_signal", colors.macdSig],
        ].forEach(function (pair) {
          ctx.strokeStyle = pair[1];
          ctx.lineWidth = 1.3;
          ctx.beginPath();
          let started = false;
          slice.forEach(function (b, i) {
            if (b[pair[0]] == null) return;
            const x = xAt(i), y = yM(b[pair[0]]);
            if (!started) { ctx.moveTo(x, y); started = true; } else ctx.lineTo(x, y);
          });
          ctx.stroke();
        });
        cursorY = mBot + 14;
      }

      // RSI(14) Sub-panel
      if (layers.rsi) {
        const rTop = cursorY;
        const rH = 78;
        const rBot = rTop + rH;
        const yR = function (v) { return rTop + ((100 - v) / 100) * rH; };
        drawHGrid(ctx, colors, left, right, rTop, rBot, 0, 100, 2, "");
        ctx.save();
        ctx.setLineDash([3, 3]);
        ctx.strokeStyle = colors.grid;
        [30, 70].forEach(function (lvl) {
          ctx.beginPath();
          ctx.moveTo(left, yR(lvl));
          ctx.lineTo(right, yR(lvl));
          ctx.stroke();
        });
        ctx.restore();
        ctx.fillStyle = colors.axis;
        ctx.font = '11px -apple-system, sans-serif';
        ctx.fillText("RSI (14)", left + 4, rTop + 10);
        ctx.strokeStyle = colors.rsi;
        ctx.lineWidth = 1.5;
        ctx.beginPath();
        let started = false;
        slice.forEach(function (b, i) {
          if (b.rsi14 == null) return;
          const x = xAt(i), y = yR(b.rsi14);
          if (!started) { ctx.moveTo(x, y); started = true; } else ctx.lineTo(x, y);
        });
        ctx.stroke();
        cursorY = rBot + 6;
      }

      drawXLabels(
        ctx,
        colors,
        bars.map(function (b) { return b.date; }),
        startIdx,
        endIdx,
        left,
        plotW,
        cursorY
      );

      // Crosshair
      if (hoverIdx >= startIdx && hoverIdx < endIdx) {
        const x = xAt(hoverIdx - startIdx);
        ctx.save();
        ctx.strokeStyle = colors.crosshair;
        ctx.setLineDash([3, 3]);
        ctx.lineWidth = 1;
        ctx.beginPath();
        ctx.moveTo(x, mainTop);
        ctx.lineTo(x, cursorY - 4);
        ctx.stroke();
        ctx.restore();
      }
      updateReadout(hoverIdx);
    }

    function idxFromX(clientX) {
      const rect = canvas.getBoundingClientRect();
      const left = 64;
      const plotW = Math.max(120, rect.width - left - 16);
      const ratio = Math.max(0, Math.min(0.9999, (clientX - rect.left - left) / plotW));
      return startIdx + Math.floor(ratio * (endIdx - startIdx));
    }

    function onMove(ev) {
      if (dragging) {
        const dx = ev.clientX - dragStartX;
        const span = dragOrigEnd - dragOrigStart;
        const shift = Math.round((-dx / Math.max(200, canvas.clientWidth - 80)) * span);
        startIdx = Math.max(0, Math.min(bars.length - span, dragOrigStart + shift));
        endIdx = startIdx + span;
        draw();
        return;
      }
      hoverIdx = idxFromX(ev.clientX);
      draw();
    }

    function onDown(ev) {
      dragging = true;
      dragStartX = ev.clientX;
      dragOrigStart = startIdx;
      dragOrigEnd = endIdx;
    }

    function onUp() {
      dragging = false;
    }

    function onWheel(ev) {
      ev.preventDefault();
      const factor = ev.deltaY > 0 ? 1.18 : 0.84;
      const center = idxFromX(ev.clientX);
      const curSpan = endIdx - startIdx;
      const newSpan = Math.max(12, Math.min(bars.length, Math.round(curSpan * factor)));
      const ratio = (center - startIdx) / (curSpan || 1);
      startIdx = Math.round(center - ratio * newSpan);
      endIdx = startIdx + newSpan;
      draw();
    }

    function onDblClick() {
      startIdx = 0;
      endIdx = bars.length;
      draw();
    }

    canvas.addEventListener("mousemove", onMove);
    canvas.addEventListener("mousedown", onDown);
    canvas.addEventListener("wheel", onWheel, { passive: false });
    canvas.addEventListener("dblclick", onDblClick);
    window.addEventListener("mouseup", onUp);
    window.addEventListener("aqts:appearance-changed", draw);

    let ro = null;
    if (typeof ResizeObserver !== "undefined") {
      ro = new ResizeObserver(draw);
      ro.observe(canvas.parentElement || canvas);
    }

    draw();

    return {
      setLayer: function (k, v) { layers[k] = Boolean(v); draw(); },
      setHeightMode: function (m) { heightMode = m; draw(); },
      zoomIn: function () {
        const span = Math.max(12, Math.round((endIdx - startIdx) * 0.75));
        startIdx = Math.max(0, endIdx - span);
        draw();
      },
      zoomOut: function () {
        const span = Math.min(bars.length, Math.round((endIdx - startIdx) * 1.35));
        startIdx = Math.max(0, endIdx - span);
        draw();
      },
      reset: onDblClick,
      destroy: function () {
        canvas.removeEventListener("mousemove", onMove);
        canvas.removeEventListener("mousedown", onDown);
        canvas.removeEventListener("wheel", onWheel);
        canvas.removeEventListener("dblclick", onDblClick);
        window.removeEventListener("mouseup", onUp);
        window.removeEventListener("aqts:appearance-changed", draw);
        if (ro) ro.disconnect();
      },
    };
  }

  function createEquityView(opts) {
    const canvas = opts.canvas;
    const dates = opts.dates || [];
    const seriesList = opts.series || [];
    const drawdownList = opts.drawdowns || [];
    const readoutEl = opts.readoutEl || null;
    const height = opts.height || (drawdownList.length ? 330 : 230);
    let hoverIdx = dates.length - 1;

    function draw() {
      if (!canvas || !dates.length || !seriesList.length) return;
      const colors = readColors();
      const setup = setupCanvas(canvas, height);
      const ctx = setup.ctx;
      const w = setup.w;
      const h = setup.h;

      ctx.fillStyle = colors.bg;
      ctx.fillRect(0, 0, w, h);

      const left = 72;
      const right = w - 16;
      const plotW = Math.max(120, right - left);
      const hasDd = drawdownList.length > 0;
      const top = 16;
      const navH = hasDd ? height - 135 : height - 42;
      const navBot = top + navH;

      let minV = Infinity;
      let maxV = -Infinity;
      seriesList.forEach(function (s) {
        (s.values || []).forEach(function (v) {
          if (typeof v === "number" && Number.isFinite(v)) {
            if (v < minV) minV = v;
            if (v > maxV) maxV = v;
          }
        });
      });
      if (!Number.isFinite(minV) || !Number.isFinite(maxV)) {
        minV = 0;
        maxV = 100;
      }
      const pad = (maxV - minV || 1) * 0.08;
      minV -= pad;
      maxV += pad;

      const xAt = function (i) {
        return left + (dates.length > 1 ? (i / (dates.length - 1)) * plotW : plotW / 2);
      };
      const yNav = function (v) {
        return top + ((maxV - v) / (maxV - minV || 1)) * navH;
      };

      drawHGrid(ctx, colors, left, right, top, navBot, minV, maxV, 4, "");

      seriesList.forEach(function (s) {
        ctx.save();
        ctx.strokeStyle = s.color || colors.accent;
        ctx.lineWidth = s.width || 2;
        if (s.dashed) ctx.setLineDash([5, 4]);
        ctx.beginPath();
        let started = false;
        (s.values || []).forEach(function (v, i) {
          if (typeof v !== "number" || !Number.isFinite(v)) {
            started = false;
            return;
          }
          const x = xAt(i), y = yNav(v);
          if (!started) { ctx.moveTo(x, y); started = true; } else ctx.lineTo(x, y);
        });
        ctx.stroke();
        ctx.restore();
      });

      let xLabelY = navBot + 8;

      if (hasDd) {
        const ddTop = navBot + 18;
        const ddH = 82;
        const ddBot = ddTop + ddH;
        let minDd = -1;
        drawdownList.forEach(function (d) {
          (d.values || []).forEach(function (v) {
            if (typeof v === "number" && Number.isFinite(v) && v < minDd) minDd = v;
          });
        });
        const yDd = function (v) {
          return ddTop + ((0 - v) / (0 - minDd || 1)) * ddH;
        };
        drawHGrid(ctx, colors, left, right, ddTop, ddBot, minDd, 0, 2, "%");
        drawdownList.forEach(function (d) {
          ctx.save();
          ctx.strokeStyle = d.color || colors.down;
          ctx.lineWidth = 1.6;
          ctx.beginPath();
          let started = false;
          (d.values || []).forEach(function (v, i) {
            if (typeof v !== "number" || !Number.isFinite(v)) {
              started = false;
              return;
            }
            const x = xAt(i), y = yDd(v);
            if (!started) { ctx.moveTo(x, y); started = true; } else ctx.lineTo(x, y);
          });
          ctx.stroke();
          ctx.restore();
        });
        xLabelY = ddBot + 8;
      }

      drawXLabels(ctx, colors, dates, 0, dates.length, left, plotW, xLabelY);

      if (hoverIdx >= 0 && hoverIdx < dates.length) {
        const x = xAt(hoverIdx);
        ctx.save();
        ctx.strokeStyle = colors.crosshair;
        ctx.setLineDash([3, 3]);
        ctx.beginPath();
        ctx.moveTo(x, top);
        ctx.lineTo(x, xLabelY - 4);
        ctx.stroke();
        ctx.restore();

        if (readoutEl) {
          const parts = ["<span><strong>" + dates[hoverIdx] + "</strong></span>"];
          seriesList.forEach(function (s) {
            const v = (s.values || [])[hoverIdx];
            const txt = typeof v === "number" && Number.isFinite(v) ? fmt(v, 2) : "N/A";
            parts.push('<span style="color:' + (s.color || colors.accent) + ';">' + s.label + ": " + txt + "</span>");
          });
          drawdownList.forEach(function (d) {
            const v = (d.values || [])[hoverIdx];
            const txt = typeof v === "number" && Number.isFinite(v) ? fmt(v, 2) + "%" : "N/A";
            parts.push("<span>" + d.label + ": " + txt + "</span>");
          });
          readoutEl.innerHTML = parts.join("");
        }
      }
    }

    function onMove(ev) {
      if (!dates.length) return;
      const rect = canvas.getBoundingClientRect();
      const left = 72;
      const plotW = Math.max(120, rect.width - left - 16);
      const ratio = Math.max(0, Math.min(1, (ev.clientX - rect.left - left) / plotW));
      hoverIdx = Math.round(ratio * Math.max(0, dates.length - 1));
      draw();
    }

    canvas.addEventListener("mousemove", onMove);
    window.addEventListener("aqts:appearance-changed", draw);

    let ro = null;
    if (typeof ResizeObserver !== "undefined") {
      ro = new ResizeObserver(draw);
      ro.observe(canvas.parentElement || canvas);
    }

    draw();

    return {
      destroy: function () {
        canvas.removeEventListener("mousemove", onMove);
        window.removeEventListener("aqts:appearance-changed", draw);
        if (ro) ro.disconnect();
      },
    };
  }

  return {
    createKlineView: createKlineView,
    createEquityView: createEquityView,
  };
})();
