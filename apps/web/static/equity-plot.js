window.AQTSGlassPlot = (function () {
  const plots = new Map();
  function mount(canvas, labels, height, series, paint) {
    plots.get(canvas)?.destroy();
    const hint = document.createElement("output");
    hint.className = "chart-hint";
    hint.hidden = true;
    canvas.after(hint);
    canvas.tabIndex = 0;
    canvas.setAttribute(
      "aria-description",
      "悬停或方向键查看数值，使用加减键缩放，Home 复位。",
    );
    let start = 0,
      len = labels.length,
      active = null;
    const resize = new ResizeObserver(() => draw());
    function draw() {
      if (!canvas.isConnected) {
        destroy();
        return;
      }
      const w = canvas.clientWidth,
        h = height,
        scale = devicePixelRatio || 1;
      if (!w) return;
      canvas.style.height = h + "px";
      canvas.width = Math.round(w * scale);
      canvas.height = Math.round(h * scale);
      const c = canvas.getContext("2d");
      c.scale(scale, scale);
      const hero = !!canvas.closest(".equity");
      const ink = hero
        ? "#e9e6ff"
        : getComputedStyle(canvas).getPropertyValue("--muted").trim();
      const grid = hero ? "rgba(245,241,255,.18)" : "rgba(121,134,168,.20)";
      c.font = "11px Inter, system-ui, sans-serif";
      c.lineJoin = "round";
      if (!len) {
        c.fillStyle = ink;
        c.fillText("暂无数据", w / 2 - 24, h / 2);
        return;
      }
      const end = Math.min(start + len, labels.length);
      const values = series
        .flatMap((s) => s.values.slice(start, end))
        .filter((v) => v != null && Number.isFinite(Number(v)))
        .map(Number);
      if (!values.length) {
        c.fillStyle = ink;
        c.fillText("暂无数据", w / 2 - 24, h / 2);
        return;
      }
      let low = Math.min(...values),
        high = Math.max(...values);
      if (low === high) {
        low -= 1;
        high += 1;
      }
      const left = 60,
        right = w - 20,
        top = 15,
        bottom = h - 25,
        step = (right - left) / len;
      const x = (i) =>
        series[0].bar
          ? left + (i - start + 0.5) * step
          : left + ((i - start) * (right - left)) / Math.max(1, len - 1);
      const y = (v) =>
        bottom - ((Number(v) - low) / (high - low)) * (bottom - top);
      for (let j = 0; j < 5; j++) {
        const v = low + ((high - low) * j) / 4,
          yy = y(v);
        c.beginPath();
        c.strokeStyle = grid;
        c.lineWidth = 1;
        c.moveTo(left, yy);
        c.lineTo(right, yy);
        c.stroke();
        c.fillStyle = ink;
        c.textAlign = "left";
        c.fillText(
          Math.abs(v) >= 10000 ? (v / 1000).toFixed(1) + "k" : v.toFixed(2),
          3,
          yy + 3,
        );
      }
      const ticks = Math.min(len, w > 520 ? 5 : 3);
      for (let j = 0; j < ticks; j++) {
        const i = start + Math.round((j * (len - 1)) / Math.max(1, ticks - 1));
        c.fillStyle = ink;
        c.textAlign = j === 0 ? "left" : j === ticks - 1 ? "right" : "center";
        c.fillText(String(labels[i]).slice(5) || labels[i], x(i), h - 5);
      }
      c.textAlign = "left";
      paint({ c, x, y, start, end, bottom, step, series });
      if (active !== null && active >= start && active < end) {
        const px = x(active);
        c.strokeStyle = hero ? "#fff" : "#7d85a4";
        c.setLineDash([3, 3]);
        c.beginPath();
        c.moveTo(px, top);
        c.lineTo(px, bottom);
        c.stroke();
        c.setLineDash([]);
        const description =
          series[0].description?.(active) ||
          series
            .filter((s) => s.values[active] != null)
            .map(
              (s, i) =>
                (s.label || "序列 " + (i + 1)) +
                " " +
                AQTSUI.num(s.values[active]),
            )
            .join(" · ");
        hint.textContent = canvas.title = labels[active] + " | " + description;
        hint.hidden = false;
      } else {
        hint.hidden = true;
        canvas.title = "加减键缩放 · 方向键查看数值";
      }
    }
    function zoom(factor, pivot) {
      const next = Math.max(
        Math.min(labels.length, 3),
        Math.min(labels.length, Math.round(len * factor)),
      );
      const ratio = (pivot - start) / Math.max(len - 1, 1);
      start = Math.max(
        0,
        Math.min(labels.length - next, Math.round(pivot - ratio * (next - 1))),
      );
      len = next;
      draw();
    }
    canvas.onpointermove = (event) => {
      const t = (event.offsetX - 60) / Math.max(1, canvas.clientWidth - 80);
      active =
        start +
        Math.max(
          0,
          Math.min(
            len - 1,
            series[0].bar ? Math.floor(t * len) : Math.round(t * (len - 1)),
          ),
        );
      draw();
    };
    canvas.onpointerleave = canvas.onblur = () => {
      active = null;
      draw();
    };
    canvas.onkeydown = (event) => {
      if (
        !["Home", "+", "=", "-", "ArrowLeft", "ArrowRight"].includes(event.key)
      )
        return;
      event.preventDefault();
      if (event.key === "Home") {
        start = 0;
        len = labels.length;
        active = null;
      } else if (["+", "=", "-"].includes(event.key)) {
        zoom(
          event.key === "-" ? 1.5 : 0.65,
          active ?? start + Math.floor(len / 2),
        );
        return;
      } else
        active = Math.min(
          start + len - 1,
          Math.max(
            start,
            (active ?? start) + (event.key === "ArrowRight" ? 1 : -1),
          ),
        );
      draw();
    };
    canvas.onwheel = (event) => {
      if (event.ctrlKey || event.metaKey) {
        event.preventDefault();
        zoom(
          event.deltaY > 0 ? 1.5 : 0.65,
          active ?? start + Math.floor(len / 2),
        );
      }
    };
    function destroy() {
      resize.disconnect();
      hint.remove();
      plots.delete(canvas);
    }
    plots.set(canvas, { draw, destroy });
    resize.observe(canvas);
    draw();
  }
  function line(c, x, y, values, start, end, color, width, dash, fill, bottom) {
    c.beginPath();
    let first = -1,
      last = -1,
      pen = false;
    for (let i = start; i < end; i++) {
      if (values[i] == null) {
        pen = false;
        continue;
      }
      if (first < 0) first = i;
      last = i;
      if (pen) c.lineTo(x(i), y(values[i]));
      else c.moveTo(x(i), y(values[i]));
      pen = true;
    }
    c.strokeStyle = color;
    c.lineWidth = width || 2;
    c.setLineDash(dash ? [5, 5] : []);
    c.stroke();
    c.setLineDash([]);
    if (fill && first >= 0) {
      c.lineTo(x(last), bottom);
      c.lineTo(x(first), bottom);
      c.closePath();
      const g = c.createLinearGradient(0, 0, 0, bottom);
      g.addColorStop(0, "rgba(215,212,255,.38)");
      g.addColorStop(1, "rgba(215,212,255,0)");
      c.fillStyle = g;
      c.fill();
    }
  }
  function drawLineSeries(canvas, labels, series, height = 240) {
    mount(canvas, labels, height, series, ({ c, x, y, start, end, bottom }) =>
      series.forEach((s) =>
        line(
          c,
          x,
          y,
          s.values,
          start,
          end,
          s.color,
          s.width,
          s.dash,
          s.fill,
          bottom,
        ),
      ),
    );
  }
  new MutationObserver(() => {
    for (const [canvas, plot] of plots) if (!canvas.isConnected) plot.destroy();
  }).observe(document.body, { childList: true, subtree: true });
  window.addEventListener("aqts:appearance-changed", () =>
    plots.forEach((p) => p.draw()),
  );
  return {
    drawLineSeries,

    redraw: () => plots.forEach((p) => p.draw()),
  };
})();
