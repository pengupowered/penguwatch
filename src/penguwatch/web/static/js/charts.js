// The SVG column chart, bar list and data table of the History and Insights tabs. The SVG carries classes only; each tab's
// panel.css colours them from the tokens.
import { esc } from "./util.js";

export const fmt = (n) => (n >= 100 ? Math.round(n).toLocaleString() : (Math.round(n * 10) / 10).toString());

// The smallest "round" number (1, 2, 5 times a power of ten) that is at least `v`
function niceCeil(v) {
  if (v <= 0) return 1;
  const pow = 10 ** Math.floor(Math.log10(v));
  const f = v / pow;
  return (f <= 1 ? 1 : f <= 2 ? 2 : f <= 5 ? 5 : 10) * pow;
}

// How a page draws its charts. History is the default; Insights passes INSIGHTS_LOOK to keep its own proportions and
// class names (ch-* and hb-* where History has hc-* and hl-*). The tabs have their own stylesheets for these classes.
//   cls           the class names, written out so a skin's hooks can be found by searching for them: the chart's svg,
//                 grid, axis, bar and partial bar, the data table, and the bar list's box, row, name and value
//   height        the drawing's default height; pad: the margins around the plot; labelY: the axis labels' distance
//                 from the bottom; barRatio and barMin: a bar's width against its slot, and its least width; radius:
//                 the rounded data end; niceMax(max): the axis top; labelEvery(count): every nth label is drawn;
//                 markPartial: write data-partial on every bar (History's lighter first and last period); minHeight:
//                 a nonzero value is drawn at least 2px tall (Insights draws a smaller one at its true, thinner height)
export const HISTORY_LOOK = {
  cls: { svg: "hc-svg", grid: "hc-grid", axis: "hc-axis", bar: "hc-bar", partial: "hc-partial", table: "hc-table", list: "hl", row: "hl-row", name: "hl-name", val: "hl-val" },
  height: 170, pad: { l: 34, b: 24, t: 12, r: 6 }, labelY: 7, barRatio: 0.66, barMin: 2,
  radius: 3, niceMax: (max) => niceCeil(Math.max(0, max)), labelEvery: () => 1, markPartial: true, minHeight: true,
};
export const INSIGHTS_LOOK = {
  cls: { svg: "ch-svg", grid: "ch-grid", axis: "ch-axis", bar: "ch-bar", partial: "ch-partial", table: "ch-table", list: "hb", row: "hb-row", name: "hb-name", val: "hb-val" },
  height: 190, pad: { l: 36, b: 26, t: 14, r: 8 }, labelY: 8, barRatio: 0.62, barMin: 0,
  radius: 4, niceMax: (max) => Math.ceil(Math.max(1, max) / 10) * 10, labelEvery: (count) => (count <= 12 ? 1 : 2),
  markPartial: false, minHeight: false,
};

// items: anything; label(item) -> { short, long }; every `labelEvery`th item gets its short label (a number, or the
// look's rule); partial(item) draws the bar lighter (a period that is only partly inside the window). `W` is the
// drawing's width in CSS pixels. `look` is HISTORY_LOOK or INSIGHTS_LOOK (a page's own proportions and class names).
export function columnChart(items, { label, value, unit, height, W = 760, labelEvery, partial = () => false, look = HISTORY_LOOK }) {
  const { cls, pad } = look;
  height = height ?? look.height;
  const every = typeof labelEvery === "number" ? labelEvery : look.labelEvery(items.length);
  const niceMax = look.niceMax(Math.max(0, ...items.map(value)));
  const plotW = W - pad.l - pad.r, plotH = height - pad.b - pad.t;
  const slot = plotW / items.length, bw = Math.max(look.barMin, Math.min(34, slot * look.barRatio));
  const y = (v) => pad.t + plotH - (v / niceMax) * plotH;
  const grid = [0, 0.5, 1].map((f) => `<line x1="${pad.l}" x2="${W - pad.r}" y1="${y(niceMax * f)}" y2="${y(niceMax * f)}" class="${cls.grid}"/><text x="${pad.l - 6}" y="${y(niceMax * f) + 4}" class="${cls.axis}" text-anchor="end">${fmt(niceMax * f)}</text>`).join("");
  const bars = items.map((it, i) => {
    const v = value(it), x = pad.l + slot * i + (slot - bw) / 2, top = y(v);
    const h = Math.max(v > 0 ? 2 : 0, pad.t + plotH - top);
    const r = Math.min(look.radius, bw / 2, h);
    const end = look.minHeight ? pad.t + plotH - h : top; // where the data end is drawn
    // flat baseline end, rounded data end
    const path = `M${x},${pad.t + plotH} V${end + r} Q${x},${end} ${x + r},${end} H${x + bw - r} Q${x + bw},${end} ${x + bw},${end + r} V${pad.t + plotH} Z`;
    const lbl = label(it), isPartial = partial(it);
    return `<g><path d="${path}" class="${cls.bar}${isPartial ? ` ${cls.partial}` : ""}"${look.markPartial ? ` data-partial="${isPartial}"` : ""}><title>${esc(lbl.long)}: ${fmt(v)} ${unit}</title></path>
      ${i % every === 0 ? `<text x="${x + bw / 2}" y="${height - look.labelY}" class="${cls.axis}" text-anchor="middle">${esc(lbl.short)}</text>` : ""}</g>`;
  }).join("");
  return `<svg viewBox="0 0 ${W} ${height}" class="${cls.svg}" role="img" aria-label="${esc(unit)} per period">${grid}${bars}</svg>`;
}

// rows: [{ name, value, sub }]; the bar is the value against the largest
export function barList(rows, unit, look = HISTORY_LOOK) {
  const c = look.cls;
  const max = Math.max(0.1, ...rows.map((r) => r.value));
  return `<div class="${c.list}">${rows.map((r) => `
    <div class="${c.row}" title="${esc(r.name)}: ${fmt(r.value)} ${unit}">
      <div class="${c.name}">${esc(r.name)}${r.sub ? `<span class="hist-sub">${esc(r.sub)}</span>` : ""}</div>
      <div class="bar-track"><div class="bar-fill" data-w="${Math.max(2, (r.value / max) * 100)}"></div></div>
      <div class="${c.val}">${fmt(r.value)} ${unit}</div>
    </div>`).join("")}</div>`;
}

export const table = (head, rows, look = HISTORY_LOOK) =>
  `<details class="${look.cls.table}"><summary>Show as table</summary><div class="table-wrap"><table class="tbl"><thead><tr>${head.map((h, i) => `<th class="${i ? "num" : ""}">${esc(h)}</th>`).join("")}</tr></thead><tbody>${rows.map((r) => `<tr>${r.map((c, i) => `<td class="${i ? "num" : ""}">${esc(c)}</td>`).join("")}</tr>`).join("")}</tbody></table></div></details>`;
