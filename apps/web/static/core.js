/* AQTS Core State, API Client, Error Translator, Formatters, Dialogs & Preferences */
window.AQTS = (function () {
  "use strict";

  const ROUTES = [
    { id: "dashboard", group: "核心工作区", icon: "dashboard", label: "概览" },
    { id: "ai_decisions", group: "核心工作区", icon: "ai_research", label: "AI 决策记录" },
    { id: "strategy_lab", group: "核心工作区", icon: "compare", label: "策略实验室" },
    { id: "settings", group: "核心工作区", icon: "settings", label: "设置" },
    { id: "logs", group: "核心工作区", icon: "scheduler", label: "日志" },
    { id: "market", group: "高级（折叠）", icon: "market", label: "行情与K线", advanced: true },
    { id: "backtest", group: "高级（折叠）", icon: "backtest", label: "单次历史回测", advanced: true },
    { id: "equity", group: "高级（折叠）", icon: "equity", label: "净值与回撤", advanced: true },
    { id: "trades", group: "高级（折叠）", icon: "trades", label: "逐笔交易复盘", advanced: true },
    { id: "data_lake", group: "高级（折叠）", icon: "data_lake", label: "本地数据中心", advanced: true },
  ];

  const state = {
    page: "dashboard",
    version: "",
    originTag: "SYNTHETIC",
    marketFilter: "ALL",
    startDate: "2025-12-04",
    endDate: "2026-12-04",
    watchlist: [],
    strategies: [],
    customStrategies: [],
    experiments: [],
    selectedSymbol: "SYN_AAPL.US",
    symbolWarning: "",
    lastBacktest: null,
    activeCleanups: [],
    theme: "light",
    colorScheme: "green-up",
    reduceTransparency: false,
  };

  function esc(val) {
    return String(val ?? "").replace(/[&<>"']/g, function (ch) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[ch];
    });
  }

  function registerCleanup(fn) {
    if (typeof fn === "function") state.activeCleanups.push(fn);
  }

  function runCleanups() {
    while (state.activeCleanups.length > 0) {
      const fn = state.activeCleanups.pop();
      try {
        fn();
      } catch (_e) {
        /* ignore cleanup errors */
      }
    }
  }

  function translateError(status, detail) {
    const raw = typeof detail === "string" ? detail : JSON.stringify(detail || "");
    const lower = raw.toLowerCase();
    if (status === 404 && (lower.includes("bar") || lower.includes("no data") || lower.includes("not found"))) {
      return "所选标的与日期区间没有可用行情数据，请检查日期范围或先在「金融数据中心」导入数据。";
    }
    if (lower.includes("unsupported corporate action")) {
      return "检测到尚未支持的复杂公司行为，系统按安全策略已阻断回测（fail-closed）。";
    }
    if (lower.includes("fractional shares")) {
      return "拆合股后产生碎股，系统按安全策略拒绝自动取整。";
    }
    if (lower.includes("invalid symbol")) {
      return "标的代码格式无效，请使用合法代码（如 SYN_AAPL.US 或 00700.HK）。";
    }
    if (lower.includes("kill switch") || lower.includes("frozen")) {
      return "模拟账户当前处于 KillSwitch 或冻结状态，请先完成人工核验后再解除。";
    }
    if (lower.includes("budget") || lower.includes("grid")) {
      return "参数网格组合数超出优化预算上限，请缩小参数范围或提高预算。";
    }
    if (status === 422) {
      return "输入参数格式有误，请核对日期（YYYY-MM-DD）、数值和 JSON 参数格式。" + (raw ? " (" + raw + ")" : "");
    }
    return raw || "请求失败 (HTTP " + status + ")";
  }

  function setTaskStatus(text, tone) {
    const el = document.getElementById("global-task-badge");
    if (!el) return;
    el.className = "status-pill status-" + (tone || "ok");
    el.innerHTML = '<span class="status-dot" aria-hidden="true"></span>' + esc(text);
  }

  async function api(url, opts) {
    const indicator = document.getElementById("api-state");
    let res;
    try {
      res = await fetch(url, opts);
    } catch (err) {
      if ((err && err.name === "AbortError") || (opts && opts.signal && opts.signal.aborted)) {
        throw err;
      }
      if (indicator) {
        indicator.textContent = "API 离线";
        indicator.className = "status-pill status-danger";
      }
      throw new Error("本地 API 未连接，请检查启动日志并重试。");
    }
    if (indicator) {
      indicator.textContent = res.status >= 500 ? "API 异常" : "API 在线";
      indicator.className = "status-pill " + (res.status >= 500 ? "status-danger" : "status-ok");
    }
    const text = await res.text();
    let data = {};
    try {
      data = text ? JSON.parse(text) : {};
    } catch (_e) {
      data = { raw: text };
    }
    if (!res.ok) {
      const msg = translateError(res.status, data.detail || data.raw || res.statusText);
      const err = new Error(msg);
      err.status = res.status;
      err.raw = data;
      throw err;
    }
    return data;
  }

  function parseFiniteNumber(val) {
    if (val === null || val === undefined || typeof val === "boolean") return null;
    if (typeof val === "number") return Number.isFinite(val) ? val : null;
    if (typeof val === "string") {
      const trimmed = val.trim();
      if (!trimmed) return null;
      const num = Number(trimmed);
      return Number.isFinite(num) ? num : null;
    }
    return null;
  }

  function inferCurrency(symbol, marketHint) {
    const s = String(symbol || "").toUpperCase();
    const m = String(marketHint || "").toUpperCase();
    if (m === "HK" || s.endsWith(".HK")) return "HKD";
    return "USD";
  }

  function formatMoney(val, currency) {
    const num = parseFiniteNumber(val);
    if (num === null) return "—";
    const safeNum = Object.is(num, -0) ? 0 : num;
    const prefix = currency === "HKD" ? "HK$" : "$";
    return prefix + safeNum.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  }

  function formatSignedPct(val) {
    const num = parseFiniteNumber(val);
    if (num === null) return { text: "—", cls: "fin-neutral" };
    if (num > 0) return { text: "▲ +" + num.toFixed(2) + "%", cls: "fin-up" };
    if (num < 0) return { text: "▼ " + num.toFixed(2) + "%", cls: "fin-down" };
    return { text: "0.00%", cls: "fin-neutral" };
  }

  function formatNum(val, digits) {
    const num = parseFiniteNumber(val);
    if (num === null) return "—";
    const safeNum = Object.is(num, -0) ? 0 : num;
    return safeNum.toFixed(digits == null ? 2 : digits);
  }

  function originPill(raw) {
    const tag = String(raw || "UNKNOWN").toUpperCase();
    let cls = "status-neutral";
    if (tag.includes("SYNTHETIC")) cls = "status-warn";
    else if (tag.includes("LICENSED") || tag.includes("PUBLIC")) cls = "status-ok";
    else if (tag.includes("HISTORICAL")) cls = "status-info";
    return '<span class="status-pill ' + cls + '">' + esc(tag) + "</span>";
  }

  function syntheticBanner(raw, context) {
    const tag = String(raw || "").toUpperCase();
    if (!tag.includes("SYNTHETIC")) return "";
    return (
      '<div class="disclosure-banner disclosure-warn" role="note">' +
      window.AQTSIcons.icon("alert", 18) +
      '<div><strong>SYNTHETIC 合成数据提示</strong>：当前' + esc(context || "视图") +
      "包含合成示例行情，仅用于离线研究与系统验证，不代表真实市场历史表现。</div></div>"
    );
  }

  function filteredWatchlist() {
    if (state.marketFilter === "ALL") return state.watchlist;
    return state.watchlist.filter(function (w) {
      return String(w.market || "").toUpperCase() === state.marketFilter;
    });
  }

  function symbolOptions(selected) {
    const list = filteredWatchlist();
    const src = list.length > 0 ? list : state.watchlist;
    return src
      .map(function (w) {
        const sel = w.symbol === selected ? " selected" : "";
        const srcTag = w.source === "LICENSED_DATA" ? "真实行情" : (w.source || "SYNTHETIC");
        const nm = w.name && w.name !== w.symbol ? " · " + w.name : "";
        return (
          '<option value="' + esc(w.symbol) + '"' + sel + ">" +
          esc(w.symbol) + esc(nm) + " (" + esc(w.market) + " · " + esc(srcTag) + ")</option>"
        );
      })
      .join("");
  }

  function toast(message, tone) {
    const stack = document.getElementById("toast-stack");
    if (!stack) return;
    const item = document.createElement("div");
    item.className = "glass-toast";
    const iconName = tone === "danger" ? "alert" : "check";
    const color = tone === "danger" ? "var(--status-danger)" : tone === "warn" ? "var(--status-warn)" : "var(--status-ok)";
    item.innerHTML = '<span style="color:' + color + ';display:inline-flex;">' + window.AQTSIcons.icon(iconName, 16) + "</span><span>" + esc(message) + "</span>";
    while (stack.children.length >= 2) { stack.firstElementChild.remove(); }
    stack.appendChild(item);
    setTimeout(function () {
      item.remove();
    }, 2400);
  }

  function confirmDialog(opts) {
    return new Promise(function (resolve) {
      const backdrop = document.getElementById("confirm-modal");
      const titleEl = document.getElementById("confirm-modal-title");
      const bodyEl = document.getElementById("confirm-modal-body");
      const cancelBtn = document.getElementById("confirm-modal-cancel");
      const okBtn = document.getElementById("confirm-modal-ok");
      if (!backdrop) {
        resolve(true);
        return;
      }
      const prevFocus = document.activeElement;
      titleEl.textContent = opts.title || "确认操作";
      bodyEl.innerHTML = opts.bodyHtml || esc(opts.message || "确认继续执行此操作吗？");
      okBtn.textContent = opts.confirmText || "确认执行";
      okBtn.className = "btn " + (opts.tone === "primary" ? "btn-primary" : "btn-danger");
      backdrop.hidden = false;
      okBtn.focus();

      function cleanup(val) {
        backdrop.hidden = true;
        cancelBtn.onclick = null;
        okBtn.onclick = null;
        backdrop.onclick = null;
        document.removeEventListener("keydown", onKey);
        if (prevFocus && typeof prevFocus.focus === "function") prevFocus.focus();
        resolve(val);
      }

      function onKey(ev) {
        if (ev.key === "Escape") cleanup(false);
      }

      cancelBtn.onclick = function () { cleanup(false); };
      okBtn.onclick = function () { cleanup(true); };
      backdrop.onclick = function (ev) {
        if (ev.target === backdrop) cleanup(false);
      };
      document.addEventListener("keydown", onKey);
    });
  }

  function applyTheme(theme) {
    state.theme = theme === "dark" ? "dark" : "light";
    document.documentElement.setAttribute("data-theme", state.theme);
    try { localStorage.setItem("aqts_theme", state.theme); } catch (_e) { /* ignore */ }
    const btn = document.getElementById("toggle-theme");
    if (btn) {
      btn.innerHTML = window.AQTSIcons.icon(state.theme === "dark" ? "sun" : "moon", 17);
      btn.title = state.theme === "dark" ? "切换至浅色外观" : "切换至深色外观";
    }
    window.dispatchEvent(new CustomEvent("aqts:appearance-changed"));
  }

  function applyColorScheme(scheme) {
    state.colorScheme = scheme === "red-up" ? "red-up" : "green-up";
    document.documentElement.setAttribute("data-color-scheme", state.colorScheme);
    try { localStorage.setItem("aqts_color_scheme", state.colorScheme); } catch (_e) { /* ignore */ }
    const btn = document.getElementById("btn-color-scheme");
    if (btn) btn.textContent = state.colorScheme === "red-up" ? "红涨绿跌" : "绿涨红跌";
    window.dispatchEvent(new CustomEvent("aqts:appearance-changed"));
  }

  function applyReduceTransparency(enabled) {
    state.reduceTransparency = Boolean(enabled);
    document.documentElement.setAttribute("data-reduce-transparency", state.reduceTransparency ? "true" : "false");
    try { localStorage.setItem("aqts_reduce_transparency", state.reduceTransparency ? "1" : "0"); } catch (_e) { /* ignore */ }
  }

  function initPreferences() {
    let savedTheme = null;
    let savedScheme = null;
    let savedRT = null;
    try {
      savedTheme = localStorage.getItem("aqts_theme");
      savedScheme = localStorage.getItem("aqts_color_scheme");
      savedRT = localStorage.getItem("aqts_reduce_transparency");
    } catch (_e) { /* ignore */ }
    if (!savedTheme && window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches) {
      savedTheme = "dark";
    }
    applyTheme(savedTheme || "light");
    applyColorScheme(savedScheme || "green-up");
    applyReduceTransparency(savedRT === "1");
  }

  async function refreshCustomStrategies() {
    try {
      const custom = await api("/api/custom-strategies");
      state.customStrategies = Array.isArray(custom) ? custom : [];
    } catch (_e) {
      state.customStrategies = [];
    }
    return state.customStrategies;
  }

  function canonicalizeSymbol(symbol) {
    const up = String(symbol || "").trim().toUpperCase();
    if (!up) return "";
    const hkMatch = /^0*(\d+)\.HK$/.exec(up);
    if (hkMatch) {
      return String(Number(hkMatch[1])) + ".HK";
    }
    return up;
  }

  function findWatchlistSymbol(symbol) {
    const canon = canonicalizeSymbol(symbol);
    if (!canon) return null;
    const hit = state.watchlist.find(function (item) {
      return canonicalizeSymbol(item.symbol) === canon;
    });
    return hit ? hit.symbol : null;
  }

  function selectSymbol(symbol) {
    const rawUp = String(symbol || "").trim().toUpperCase();
    if (!rawUp) return "";
    const matched = findWatchlistSymbol(rawUp);
    const sym = matched || canonicalizeSymbol(rawUp);
    state.selectedSymbol = sym;
    if (matched) {
      state.symbolWarning = "";
      try { localStorage.setItem("aqts_selected_symbol", sym); } catch (_e) { /* ignore */ }
    } else if (state.watchlist.length > 0) {
      state.symbolWarning = "标的 " + rawUp + " 不在当前数据湖自选清单中；请确认代码拼写（例如 700.HK 或 NVDA.US）。";
    }
    return sym;
  }

  function applySymbolFromQuery(rawSym) {
    if (!rawSym) return null;
    const canon = canonicalizeSymbol(rawSym);
    const matched = findWatchlistSymbol(canon);
    if (matched) {
      state.symbolWarning = "";
      selectSymbol(matched);
      return matched;
    }
    state.symbolWarning = "URL 请求的标的 " + String(rawSym).trim() + " 未在数据湖中找到，已保留当前有效标的 " + state.selectedSymbol + "。";
    return null;
  }

  async function bootstrap() {
    const [wl, strats, st, exps, custom] = await Promise.all([
      api("/api/watchlist"),
      api("/api/strategies"),
      api("/api/status"),
      api("/api/experiments"),
      api("/api/custom-strategies").catch(function () { return []; }),
    ]);
    state.watchlist = wl;
    state.strategies = strats;
    state.customStrategies = Array.isArray(custom) ? custom : [];
    state.experiments = exps;
    state.version = st.version || "3.2.0-v2";
    state.originTag = st.origin_tag || "SYNTHETIC";
    const realFirst = wl.find(function (x) { return x.source && x.source !== "SYNTHETIC"; });
    let savedSymbol = null;
    try { savedSymbol = localStorage.getItem("aqts_selected_symbol"); } catch (_e) { /* ignore */ }
    if (savedSymbol && wl.some(function (x) { return x.symbol === savedSymbol; })) {
      state.selectedSymbol = savedSymbol;
    } else if (realFirst && state.selectedSymbol === "SYN_AAPL.US") {
      state.selectedSymbol = realFirst.symbol;
    } else if (wl.length > 0 && !wl.some(function (x) { return x.symbol === state.selectedSymbol; })) {
      state.selectedSymbol = wl[0].symbol;
    }
    const verEl = document.getElementById("brand-version");
    if (verEl) verEl.textContent = "v" + state.version;
    document.title = "AQTS — Liquid Glass 量化研究终端 (v" + state.version + ")";
    const badge = document.getElementById("global-origin-badge");
    if (badge) {
      if (realFirst) {
        badge.textContent = "长桥真实数据已同步";
        badge.className = "status-pill status-ok";
      } else {
        badge.textContent = "离线行情";
      }
      badge.title = state.originTag;
    }
    return st;
  }

  function emptyState(title, desc, actionHtml) {
    return (
      '<div class="empty-state">' +
      '<p class="state-title">' + esc(title) + "</p>" +
      '<p class="state-desc">' + esc(desc) + "</p>" +
      (actionHtml ? '<div style="margin-top:8px;">' + actionHtml + "</div>" : "") +
      "</div>"
    );
  }

  function loadingState(title) {
    return (
      '<div class="loading-state">' +
      '<div class="progress-indeterminate" role="progressbar" aria-label="' + esc(title || "加载中") + '"></div>' +
      '<p class="state-title">' + esc(title || "正在计算并加载数据...") + "</p>" +
      "</div>"
    );
  }

  function errorState(err) {
    return (
      '<div class="error-state" role="alert">' +
      '<p class="state-title">加载失败</p>' +
      '<p class="state-desc">' + esc(err && err.message ? err.message : String(err)) + "</p>" +
      "</div>"
    );
  }

  function formatTimestamp(isoStr) {
    if (!isoStr) return "--";
    const dt = new Date(isoStr);
    if (Number.isNaN(dt.getTime())) return String(isoStr);
    return dt.toLocaleString("zh-CN", {
      hour12: false,
      month: "2-digit",
      day: "2-digit",
      hour: "2-digit",
      minute: "2-digit",
      second: "2-digit",
    });
  }

  function wsUrl(path) {
    const loc = typeof window !== "undefined" && window.location ? window.location : null;
    const proto = loc && loc.protocol === "https:" ? "wss:" : "ws:";
    const host = loc && loc.host ? loc.host : "127.0.0.1:8010";
    return proto + "//" + host + path;
  }

  function quoteStatusBadge(quote) {
    const q = quote || {};
    const badge = String(q.status_badge || "").toUpperCase();
    const ent = String(q.entitlement_status || "").toUpperCase();
    const sess = String(q.market_session_state || "").toUpperCase();
    const src = String(q.source || "").toUpperCase();
    const conn = String(q.connection_state || "").toUpperCase();

    if (badge === "OFFLINE_DISABLED" || src === "OFFLINE_DISABLED" || conn === "OFFLINE_DISABLED") {
      return '<span class="status-pill status-neutral" data-badge="OFFLINE_DISABLED"><span class="status-dot" aria-hidden="true"></span>离线模式</span>';
    }
    if (badge === "PERMISSION_INSUFFICIENT" || ent === "PERMISSION_INSUFFICIENT") {
      return '<span class="status-pill status-danger" data-badge="PERMISSION_INSUFFICIENT"><span class="status-dot" aria-hidden="true"></span>权限不足</span>';
    }
    if (badge === "MARKET_CLOSED" || sess === "CLOSED") {
      return '<span class="status-pill status-warn" data-badge="MARKET_CLOSED"><span class="status-dot" aria-hidden="true"></span>休市</span>';
    }
    if (badge === "STALE" || q.stale === true || ent === "DELAYED") {
      return '<span class="status-pill status-warn" data-badge="STALE"><span class="status-dot" aria-hidden="true"></span>延迟</span>';
    }
    if (badge === "PRE_POST" || sess === "PRE_POST") {
      return '<span class="status-pill status-info" data-badge="PRE_POST"><span class="status-dot" aria-hidden="true"></span>盘前/盘后</span>';
    }
    if (badge === "LIVE") {
      return '<span class="status-pill status-ok" data-badge="LIVE"><span class="status-dot" aria-hidden="true"></span>实时推送</span>';
    }
    return '<span class="status-pill status-danger" data-badge="UNAVAILABLE"><span class="status-dot" aria-hidden="true"></span>未连接</span>';
  }

  return {
    ROUTES: ROUTES,
    state: state,
    esc: esc,
    api: api,
    bootstrap: bootstrap,
    canonicalizeSymbol: canonicalizeSymbol,
    selectSymbol: selectSymbol,
    applySymbolFromQuery: applySymbolFromQuery,
    refreshCustomStrategies: refreshCustomStrategies,
    registerCleanup: registerCleanup,
    runCleanups: runCleanups,
    setTaskStatus: setTaskStatus,
    parseFiniteNumber: parseFiniteNumber,
    inferCurrency: inferCurrency,
    formatMoney: formatMoney,
    formatSignedPct: formatSignedPct,
    formatNum: formatNum,
    originPill: originPill,
    syntheticBanner: syntheticBanner,
    filteredWatchlist: filteredWatchlist,
    symbolOptions: symbolOptions,
    toast: toast,
    confirmDialog: confirmDialog,
    applyTheme: applyTheme,
    applyColorScheme: applyColorScheme,
    applyReduceTransparency: applyReduceTransparency,
    initPreferences: initPreferences,
    emptyState: emptyState,
    loadingState: loadingState,
    errorState: errorState,
    formatTimestamp: formatTimestamp,
    wsUrl: wsUrl,
    quoteStatusBadge: quoteStatusBadge,
  };
})();
