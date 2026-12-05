/* Local interface primitives shared by all research views. */
window.AQTSUI = (() => {
  const glyphs = {
    grid: "M3 3h7v7H3z M14 3h7v7h-7z M3 14h7v7H3z M14 14h7v7h-7z",
    market:
      "M5 3v4m0 9v5M3 7h4v9H3z M12 2v8m0 7v5m-2-12h4v7h-4z M19 4v2m0 8v6m-2-14h4v8h-4z",
    layers: "m3 8 9-5 9 5-9 5z M3 12l9 5 9-5M3 16l9 5 9-5",
    chart: "M3 3v18h18M6 15l4-5 4 3 6-8",
    pie: "M10 3a9 9 0 1 0 11 11H10z M14 2v8h8a9 9 0 0 0-8-8z",
    trade: "M3 7h16l-4-4 M21 17H5l4 4",
    shield: "m12 2 8 3v6c0 5-4 9-8 11-4-2-8-6-8-11V5z M8 12l3 3 5-6",
    data: "M3 6c0-4 18-4 18 0s-18 4-18 0z M3 6v12c0 4 18 4 18 0V6 M3 12c0 4 18 4 18 0",
    ai: "m12 3 2 6 6 3-6 2-2 7-2-7-7-2 7-3z M19 2v4m-2-2h4",
    clock: "M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0z M12 6v6l4 2",
    terminal: "M3 4h18v16H3z M6 9l3 3-3 3m5 0h5",
    panel: "M3 4h18v16H3z M9 4v16",
    search: "M16 10a6 6 0 1 1-12 0 6 6 0 0 1 12 0z M15 15l6 6",
    moon: "M20 15A9 9 0 0 1 9 3a9 9 0 1 0 11 12z",
    sun: "M16 12a4 4 0 1 1-8 0 4 4 0 0 1 8 0z M12 2v2m0 16v2M2 12h2m16 0h2M5 5l2 2m10 10 2 2M5 19l2-2M17 7l2-2",
    bell: "M5 17c2-3 1-4 2-9 1-6 9-6 10 0 1 5 0 6 2 9z M10 20q2 2 4 0",
    play: "m7 4 13 8-13 8z",
    arrow: "M4 12h15m-6-6 6 6-6 6",
    up: "M6 17 18 5M6 5h12v12",
    wallet: "M4 6V4l13-2v4M3 6h18v14H3z M16 11h5v4h-5z",
    trend: "m3 16 6-6 4 3 7-8m-5 0h5v5",
    draw: "m3 7 6 5 4-3 7 8m-5 0h5v-5",
    ratio: "M3 19h18 M5 15v-4m5 4V8m5 7V5m5 10V3",
    calendar: "M3 5h18v16H3z M7 2v6m10-6v6M3 10h18",
    menu: "M3 5h18M3 12h18M3 19h18",
    x: "M5 5l14 14M19 5 5 19",
    filter: "M3 5h18l-7 8v5l-4 2v-7z",
    sliders: "M3 6h7m5 0h6M3 17h11m5 0h2M10 3h5v6h-5z M14 14h5v6h-5z",
    book: "M3 4h7l2 2 2-2h7v15h-7l-2 2-2-2H3z M12 6v15",
    pulse: "M2 12h5l3-8 4 16 3-8h5",
    info: "M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0z M12 11v6m0-11v2",
  };
  const escape = (value) =>
    String(value ?? "").replace(
      /[&<>"']/g,
      (c) =>
        ({
          "&": "&amp;",
          "<": "&lt;",
          ">": "&gt;",
          '"': "&quot;",
          "'": "&#39;",
        })[c],
    );
  const icon = (name) =>
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.65" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="' +
    (glyphs[name] || glyphs.grid) +
    '"/></svg>';
  const num = (v, digits = 2) => {
    const parsed = window.AQTS?.parseFiniteNumber
      ? window.AQTS.parseFiniteNumber(v)
      : v === null ||
          v === undefined ||
          typeof v === "boolean" ||
          (typeof v === "string" && !v.trim()) ||
          !Number.isFinite(Number(v))
        ? null
        : Number(v);
    if (parsed === null) return "—";
    const safeNum = Object.is(parsed, -0) ? 0 : parsed;
    return safeNum.toLocaleString("zh-CN", {
      minimumFractionDigits: digits,
      maximumFractionDigits: digits,
    });
  };
  const origin = (tag) =>
    String(tag || "")
      .split("+")
      .map(
        (t) =>
          ({
            SYNTHETIC: "合成示例",
            HISTORICAL_SAMPLE: "历史样本",
            PUBLIC_DATA: "公开行情",
            LICENSED_DATA: "真实行情(长桥副本)",
            PARQUET_LAKE: "本地数据湖",
          })[t] ||
          t ||
          "来源未知",
      )
      .join(" / ");
  function metric(label, value, note, name, tone = "") {
    return `<article class="kpi-card"><div class="metric-head"><span>${escape(label)}</span><span class="metric-icon ${tone}">${icon(name)}</span></div><strong class="kpi-val">${escape(value)}</strong><small>${escape(note)}</small></article>`;
  }
  function bindTable(table) {
    if (
      table.dataset.noPaginate === "1" ||
      table.parentElement?.classList.contains("table-scroll") ||
      !table.tHead ||
      !table.tBodies[0]
    )
      return;
    const wrap = document.createElement("div");
    wrap.className = "table-scroll";
    table.before(wrap);
    wrap.append(table);
    const body = table.tBodies[0],
      rows = Array.from(body.rows),
      pageSize = 8;
    if (!rows.length) return;
    const controls = document.createElement("div");
    controls.className = "table-controls";
    controls.innerHTML =
      '<input aria-label="筛选表格" placeholder="筛选记录"><span></span><button aria-label="上一页">‹</button><button aria-label="下一页">›</button>';
    wrap.after(controls);
    const [input, count, prev, next] = controls.children;
    let page = 0,
      sort = -1,
      direction = 1;
    const headers = Array.from(table.tHead.rows[0].cells);
    function refresh() {
      const query = input.value.trim().toLowerCase();
      const matched = rows.filter((row) =>
        row.textContent.toLowerCase().includes(query),
      );
      if (sort >= 0)
        matched.sort((a, b) => {
          const av = a.cells[sort]?.textContent.trim() || "",
            bv = b.cells[sort]?.textContent.trim() || "";
          const n = (v) => Number(v.replace(/[%,$]/g, ""));
          return (
            direction *
            (av && bv && Number.isFinite(n(av)) && Number.isFinite(n(bv))
              ? n(av) - n(bv)
              : av.localeCompare(bv, "zh-CN", { numeric: true }))
          );
        });
      const max = Math.max(1, Math.ceil(matched.length / pageSize));
      page = Math.min(page, max - 1);
      body.replaceChildren(
        ...matched.slice(page * pageSize, (page + 1) * pageSize),
      );
      count.textContent = `${matched.length} 条 · ${page + 1}/${max}`;
      prev.disabled = page === 0;
      next.disabled = page + 1 >= max;
    }
    headers.forEach((h, i) => {
      const name = h.textContent;
      const btn = document.createElement("button");
      btn.type = "button";
      btn.textContent = name;
      btn.title = "按" + name + "排序";
      h.replaceChildren(btn);
      btn.onclick = () => {
        direction = sort === i ? -direction : 1;
        sort = i;
        page = 0;
        headers.forEach((x) => x.removeAttribute("aria-sort"));
        h.setAttribute("aria-sort", direction > 0 ? "ascending" : "descending");
        refresh();
      };
    });
    input.oninput = () => {
      page = 0;
      refresh();
    };
    prev.onclick = () => {
      page--;
      refresh();
    };
    next.onclick = () => {
      page++;
      refresh();
    };
    refresh();
  }
  return { icon, escape, num, origin, metric, bindTable };
})();
