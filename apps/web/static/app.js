/* AQTS Application Bootstrap, Router, Sidebar, Toolbar, Command Palette & Shortcuts */
(function () {
  "use strict";

  const A = window.AQTS;
  const I = window.AQTSIcons;

  function parseHashState() {
    const rawFull = (window.location.hash || "").replace(/^#\/?/, "").trim();
    const qIdx = rawFull.indexOf("?");
    const pagePart = (qIdx >= 0 ? rawFull.slice(0, qIdx) : rawFull).trim();
    const queryPart = qIdx >= 0 ? rawFull.slice(qIdx + 1) : "";
    const found = A.ROUTES.find(function (r) { return r.id === pagePart; });
    let symbolParam = "";
    if (queryPart) {
      try {
        const sp = new URLSearchParams(queryPart);
        symbolParam = (sp.get("symbol") || "").trim();
      } catch (_e) { /* ignore */ }
    }
    return { page: found ? found.id : "dashboard", symbol: symbolParam };
  }

  function resolveRouteFromHash() {
    return parseHashState().page;
  }

  function closeDrawer() {
    const sb = document.getElementById("sidebar");
    const bd = document.getElementById("drawer-backdrop");
    const btn = document.getElementById("btn-open-drawer");
    if (sb) sb.classList.remove("open");
    if (bd) bd.hidden = true;
    if (btn) btn.setAttribute("aria-expanded", "false");
  }

  function openDrawer() {
    const sb = document.getElementById("sidebar");
    const bd = document.getElementById("drawer-backdrop");
    const btn = document.getElementById("btn-open-drawer");
    if (sb) sb.classList.add("open");
    if (bd) bd.hidden = false;
    if (btn) btn.setAttribute("aria-expanded", "true");
  }

  function renderNav() {
    const nav = document.getElementById("nav-container");
    if (!nav) return;
    const primaryRoutes = A.ROUTES.filter(function (r) { return !r.advanced; });
    const advancedRoutes = A.ROUTES.filter(function (r) { return !!r.advanced; });
    const advOpen = advancedRoutes.some(function (r) { return r.id === A.state.page; });

    function _btn(r) {
      const active = A.state.page === r.id;
      return (
        '<button type="button" class="nav-item' + (active ? " active" : "") + '" data-page="' + A.esc(r.id) + '"' +
        (active ? ' aria-current="page"' : "") + ' title="' + A.esc(r.label) + '">' +
          '<span class="nav-item-icon">' + I.icon(r.icon, 17) + "</span>" +
          '<span class="nav-item-label">' + A.esc(r.label) + "</span>" +
          (r.tag ? '<span class="nav-item-tag">' + A.esc(r.tag) + "</span>" : "") +
        "</button>"
      );
    }

    nav.innerHTML =
      '<div class="nav-group"><div class="nav-group-label">主导航</div>' +
      primaryRoutes.map(_btn).join("") +
      "</div>" +
      '<details class="nav-group" style="margin-top:8px;"' + (advOpen ? " open" : "") + '>' +
        '<summary class="nav-group-label" style="cursor:pointer;list-style:none;">▸ 高级工具</summary>' +
        advancedRoutes.map(_btn).join("") +
      "</details>";

    nav.querySelectorAll(".nav-item").forEach(function (el) {
      el.onclick = function () {
        navigate(el.dataset.page);
      };
    });
  }

  async function renderPage() {
    const el = document.getElementById("page-content");
    if (!el) return;
    A.runCleanups();
    const view=document.createElement("div");
    el.innerHTML = A.loadingState("正在加载视图...");
    try {
      const fn = window.AQTSPages && window.AQTSPages[A.state.page];
      if (typeof fn === "function") {
        el.replaceChildren(view);
        await fn(view);
      } else {
        el.innerHTML = A.emptyState("页面未找到", "请从左侧导航栏选择有效的功能模块。");
      }
    } catch (e) {
      if(view.isConnected) view.innerHTML=A.errorState(e);
    }
  }

  function navigate(pageId) {
    const found = A.ROUTES.find(function (r) { return r.id === pageId; });
    A.state.page = found ? found.id : "dashboard";
    const targetHash = A.state.page === "market" && A.state.selectedSymbol
      ? "#/market?symbol=" + encodeURIComponent(A.state.selectedSymbol)
      : "#/" + A.state.page;
    if (window.location.hash !== targetHash) {
      window.location.hash = targetHash;
    }
    closeDrawer();
    renderNav();
    renderPage();
  }

  window.AQTSNavigate = navigate;

  /* Command Palette (Cmd/Ctrl+K) */
  function openCmdPalette() {
    const modal = document.getElementById("cmd-modal");
    const inp = document.getElementById("cmd-input");
    if (!modal || !inp) return;
    modal.hidden = false;
    inp.value = "";
    renderCmdResults("");
    inp.focus();
  }

  function closeCmdPalette() {
    const modal = document.getElementById("cmd-modal");
    if (modal) modal.hidden = true;
  }

  function renderCmdResults(query) {
    const list = document.getElementById("cmd-list");
    if (!list) return;
    const q = String(query || "").trim().toLowerCase();
    const items = [];
    A.ROUTES.forEach(function (r) {
      if (!q || r.label.toLowerCase().includes(q) || r.id.includes(q) || r.group.includes(q)) {
        items.push({ type: "page", label: r.label, meta: r.group, id: r.id });
      }
    });
    A.state.watchlist.forEach(function (w) {
      if (!q || w.symbol.toLowerCase().includes(q)) {
        items.push({ type: "symbol", label: w.symbol, meta: w.market + " · 行情与K线", id: w.symbol });
      }
    });
    list.innerHTML = items.slice(0, 12).map(function (it) {
      return (
        '<button type="button" class="cmd-item" data-type="' + it.type + '" data-id="' + A.esc(it.id) + '">' +
        "<span>" + A.esc(it.label) + '</span><span class="muted">' + A.esc(it.meta) + "</span></button>"
      );
    }).join("") || '<p class="muted" style="padding:12px;">无匹配结果</p>';

    list.querySelectorAll(".cmd-item").forEach(function (b) {
      b.onclick = function () {
        closeCmdPalette();
        if (b.dataset.type === "symbol") {
          A.selectSymbol(b.dataset.id);
          navigate("market");
        } else {
          navigate(b.dataset.id);
        }
      };
    });
  }

  function initChromeIcons() {
    const setIcon = function (id, name, sz) {
      const el = document.getElementById(id);
      if (el) el.innerHTML = I.icon(name, sz || 17);
    };
    setIcon("btn-collapse-sidebar", "sidebar", 17);
    setIcon("btn-open-drawer", "menu", 18);
    setIcon("toolbar-search-icon", "search", 15);
    setIcon("btn-open-settings", "settings", 17);
    setIcon("cmd-modal-close", "close", 16);
  }

  function bindGlobalEvents() {
    document.getElementById("btn-collapse-sidebar").onclick = function () {
      document.getElementById("sidebar").classList.toggle("collapsed");
    };
    document.getElementById("btn-open-drawer").onclick = openDrawer;
    document.getElementById("drawer-backdrop").onclick = closeDrawer;

    document.getElementById("toggle-theme").onclick = function () {
      A.applyTheme(A.state.theme === "dark" ? "light" : "dark");
    };
    document.getElementById("btn-color-scheme").onclick = function () {
      A.applyColorScheme(A.state.colorScheme === "green-up" ? "red-up" : "green-up");
    };
    document.getElementById("btn-open-settings").onclick = function () {
      navigate("settings");
    };

    document.getElementById("global-market-filter").onchange = function (ev) {
      A.state.marketFilter = ev.target.value;
      renderPage();
    };
    document.getElementById("global-date-preset").onchange = function (ev) {
      const parts = String(ev.target.value || "").split(":");
      if (parts.length === 2) {
        A.state.startDate = parts[0];
        A.state.endDate = parts[1];
        renderPage();
      }
    };

    const searchInput = document.getElementById("global-symbol-search");
    searchInput.addEventListener("keydown", function (ev) {
      if (ev.key === "Enter" && searchInput.value.trim()) {
        A.selectSymbol(searchInput.value.trim().toUpperCase());
        navigate("market");
      }
    });

    const cmdInput = document.getElementById("cmd-input");
    cmdInput.oninput = function (ev) { renderCmdResults(ev.target.value); };
    document.getElementById("cmd-modal-close").onclick = closeCmdPalette;
    document.getElementById("cmd-modal").onclick = function (ev) {
      if (ev.target.id === "cmd-modal") closeCmdPalette();
    };

    document.addEventListener("keydown", function (ev) {
      if ((ev.metaKey || ev.ctrlKey) && ev.key.toLowerCase() === "k") {
        ev.preventDefault();
        openCmdPalette();
      } else if (ev.key === "Escape") {
        closeCmdPalette();
        closeDrawer();
      } else if (ev.key === "[" && !["INPUT", "TEXTAREA", "SELECT"].includes(document.activeElement.tagName)) {
        document.getElementById("sidebar").classList.toggle("collapsed");
      }
    });

    window.addEventListener("hashchange", function () {
      const parsed = parseHashState();
      const prevSym = A.state.selectedSymbol;
      if (parsed.symbol) {
        A.applySymbolFromQuery(parsed.symbol);
      }
      if (parsed.page !== A.state.page || (parsed.symbol && A.state.selectedSymbol !== prevSym)) {
        A.state.page = parsed.page;
        renderNav();
        renderPage();
      }
    });
  }

  const notice = document.getElementById("btn-events");
  notice.innerHTML=AQTSUI.icon("bell");
  notice.onclick=()=>navigate("logs");
  new MutationObserver(records=>{
    for(const record of records)for(const node of record.addedNodes){
      if(node.nodeType!==1)continue;
      if(node.matches("table"))AQTSUI.bindTable(node);
      else node.querySelectorAll("table").forEach(AQTSUI.bindTable);
    }
  }).observe(document.getElementById("page-content"),{childList:true,subtree:true});
  initChromeIcons();
  A.initPreferences();
  bindGlobalEvents();

  A.bootstrap()
    .then(function () {
      const parsed = parseHashState();
      A.state.page = parsed.page;
      if (parsed.symbol) {
        A.applySymbolFromQuery(parsed.symbol);
      }
      renderNav();
      return renderPage();
    })
    .catch(function (err) {
      const el = document.getElementById("page-content");
      if (el) el.innerHTML = A.errorState(err);
    });
})();
