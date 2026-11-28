// Insights tab: monthly viewing, hours per service, top genres, weekday rhythm.
// One hue throughout (these are all magnitudes of the same thing: hours or episodes); every chart has a data table
// behind a <details> for screen readers and copy/paste. The SVG carries classes only: panel.css colours it from the
// tokens, so it follows the theme.
import { api } from "../../js/api.js";
import { onTabActivated } from "../../js/tabs.js";
import { esc, icon, setWidths } from "../../js/util.js";
import { INSIGHTS_LOOK, barList, columnChart as drawColumns, fmt, table as dataTable } from "../../js/charts.js";

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
const DAYS = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];

// The chart builders are shared (js/charts.js); Insights keeps its own proportions and class names (INSIGHTS_LOOK).
const columnChart = (items, opts) => drawColumns(items, { look: INSIGHTS_LOOK, ...opts });
const hbars = (rows, unit) => barList(rows, unit, INSIGHTS_LOOK);
const table = (head, rows) => dataTable(head, rows, INSIGHTS_LOOK);

const card = (title, sub, body, ic) => `
  <div class="panel">
    <div class="panel-h">${icon(ic)}<h2 class="panel-t">${esc(title)}</h2><span class="panel-m">${esc(sub)}</span></div>
    <div class="panel-b">${body}</div>
  </div>`;

function render(d) {
  const months = d.months;
  const last = months[months.length - 1] || { hours: 0, episodes: 0 };
  const prev = months[months.length - 2] || { hours: 0 };
  const perMonth = months.length ? d.total_hours / months.length : 0;
  const trend = prev.hours > 0 ? Math.round(((last.hours - prev.hours) / prev.hours) * 100) : null;
  const services = d.by_service.filter((s) => s.hours > 0).slice(0, 8).map((s) => ({ name: s.service, value: s.hours }));
  const genres = d.genres.slice(0, 8).map((g) => ({ name: g.genre, value: g.hours }));
  const dayMax = Math.max(...d.weekdays, 0);
  const busiest = dayMax ? DAYS[d.weekdays.indexOf(dayMax)] : "—";
  const tile = (v, l, s) => `<div class="panel tile"><div class="stat"><span class="lbl">${esc(l)}</span><span class="val">${v}</span>${s ? `<span class="sub">${s}</span>` : ""}</div></div>`;
  const trendText = trend == null ? "" : `${icon(trend >= 0 ? "arrow-up" : "arrow-down", "sm")} ${Math.abs(trend)}% ${trend >= 0 ? "more" : "less"} than the previous month`;

  const root = document.getElementById("insights-container");
  const W = root.clientWidth > 360 ? Math.round(root.clientWidth - 2 * 17) : 760; // the panel body's inner width
  root.innerHTML = `
    <div class="tiles">
      ${tile(fmt(d.total_hours) + "<small>h</small>", `Watched in ${months.length} months`, `${d.total_episodes.toLocaleString()} episodes and movies`)}
      ${tile(fmt(perMonth) + "<small>h</small>", "Per month on average", trendText)}
      ${tile(d.active_days_90d, "Days with viewing, last 90", `${Math.round((d.active_days_90d / 90) * 100)}% of days`)}
      ${tile(d.completion_rate == null ? "—" : Math.round(d.completion_rate * 100) + "%", "Finish rate", "completed vs dropped")}
      ${tile(busiest, "Busiest weekday", dayMax ? `${dayMax} episodes` : "")}
    </div>

    ${card("Hours watched per month", "episodes and movies, using each title's runtime",
      columnChart(months, { label: (m) => { const [y, mo] = m.month.split("-"); return { short: MONTHS[+mo - 1], long: `${MONTHS[+mo - 1]} ${y}` }; }, value: (m) => m.hours, unit: "h", W })
      + table(["Month", "Hours", "Episodes"], months.map((m) => [m.month, fmt(m.hours), m.episodes])), "chart")}

    <div class="ins-two">
      ${card("Hours by service", "where the viewing happened (current service assignment)",
        (services.length ? hbars(services, "h") : '<p class="muted">No viewing in this period.</p>')
        + table(["Service", "Hours", "Episodes"], d.by_service.map((s) => [s.service, fmt(s.hours), s.episodes])), "card")}
      ${card("Top genres", "hours; a show counts toward every genre it has",
        (genres.length ? hbars(genres, "h") : '<p class="muted">No genre data.</p>')
        + table(["Genre", "Hours"], d.genres.map((g) => [g.genre, fmt(g.hours)])), "sparkle")}
    </div>

    ${card("Weekday rhythm", "episodes watched per day of the week (UTC dates)",
      columnChart(DAYS.map((n, i) => ({ n, v: d.weekdays[i] })), { label: (x) => ({ short: x.n, long: x.n }), value: (x) => x.v, unit: "episodes", height: 150, W }), "calendar")}`;
  setWidths(root);
}

async function loadInsights() {
  const root = document.getElementById("insights-container");
  if (!root) return;
  const months = document.getElementById("insights-months").value || 12;
  try {
    render(await api(`/api/insights?months=${encodeURIComponent(months)}`));
  } catch (e) {
    root.innerHTML = `<div class="empty st st-crit">${icon("warn")}<span><b>Couldn't load insights</b>${esc(e.message)}</span></div>`;
  }
}

onTabActivated("insights-tab", loadInsights);

export default {
  id: "insights",
  mount() {
    document.getElementById("insights-months")?.addEventListener("change", loadInsights);
  },
};
