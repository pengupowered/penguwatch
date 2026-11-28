// Schedule tab: upcoming episodes calendar and iCal link.
import { api } from "../../js/api.js";
import { registerLoader } from "../../js/data.js";
import { onTabActivated } from "../../js/tabs.js";
import { PLACEHOLDER_POSTER, displayTitle, esc, fmtAirTime, householdDay, icon, showToast, subtitleHtml } from "../../js/util.js";

let opened = false; // the schedule is fetched when the tab is first opened, not with the page
let feedUrl = `${window.location.origin}/api/calendar.ics`;
let feedLoaded = null; // the calendar feed's address comes from /api/system, asked when the tab is first opened

function loadFeedAddress() {
  feedLoaded ||= (async () => {
    try {
      const path = (await api("/api/system")).calendar_feed;
      if (path) feedUrl = `${window.location.origin}${path}`;
    } catch { /* the default path */ }
    document.getElementById("ical-url").textContent = feedUrl;
  })();
  return feedLoaded;
}

async function fetchUpcomingCalendar() {
  opened = true;
  try {
    const [items] = await Promise.all([api("/api/calendar/upcoming?days_ahead=45"), loadFeedAddress()]);
    renderCalendar(items);
  } catch (err) {
    console.error("Error fetching calendar:", err);
  }
}

// --- Calendar ---

function setupCalendarExtras() {
  document.getElementById("ical-url").textContent = feedUrl;
  document.getElementById("btn-copy-ical").addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText(feedUrl);
      showToast("Calendar link copied");
    } catch {
      showToast(feedUrl);
    }
  });
}

function renderCalendar(items) {
  const container = document.getElementById("calendar-timeline");
  container.innerHTML = "";
  if (!items || items.length === 0) {
    container.innerHTML = `<div class="empty">${icon("calendar")}<span>No upcoming episodes in the next 45 days for your tracked shows.</span></div>`;
    return;
  }
  // days are the household's (the server's order: by day, then by time, entries without a time last)
  const today = new Date(householdDay() + "T00:00:00");
  items.forEach((item) => {
    const d = new Date(String(item.next_episode_air_date).slice(0, 10) + "T00:00:00");
    const diffDays = Math.round((d - today) / 86400000);
    const time = fmtAirTime(item.next_episode_air_at);
    let countdown;
    if (diffDays === 0) countdown = ["st-good", "play", "Today"];
    else if (diffDays === 1) countdown = ["st-busy", "clock", "Tomorrow"];
    else if (diffDays === -1) countdown = ["st-unknown", "check", "Yesterday"];
    else if (diffDays < -1) countdown = ["st-unknown", "check", "Just aired"];
    else countdown = ["", "calendar", `In ${diffDays} days`];
    const svc = item.service_name || item.network || "";
    const card = document.createElement("button");
    card.type = "button";
    card.className = "timeline-card clickable";
    card.dataset.call = "openShow";
    card.dataset.args = JSON.stringify([item.id]);
    card.innerHTML = `
      <span class="timeline-date-col">
        <span class="tl-month">${d.toLocaleString("default", { month: "short" })}</span>
        <span class="tl-day">${d.getDate()}</span>
      </span>
      <img class="poster timeline-thumb" src="${esc(item.poster || PLACEHOLDER_POSTER)}" alt="" loading="lazy" data-fallback="poster">
      <span class="timeline-info">
        <span class="tl-title">${esc(displayTitle(item))}</span>
        ${subtitleHtml(item, "span")}
        <span class="tl-ep-info">
          ${time ? `<span class="tl-time num">${esc(time)}</span>` : ""}
          <span class="num">S${item.next_episode_season || 1}E${item.next_episode_number || 1}: ${esc(item.next_episode_title || "New Episode")}</span>
          ${svc ? `<span class="service-tag ${item.is_service_active ? "svc-on" : ""}">${esc(svc)}</span>` : ""}
        </span>
      </span>
      <span class="tl-countdown badge quiet ${countdown[0]}">${icon(countdown[1])}${countdown[2]}</span>`;
    container.appendChild(card);
  });
}

onTabActivated("calendar-tab", () => fetchUpcomingCalendar());
// after a sync or a change the schedule is refreshed only if the tab has been opened before; nothing else needs it at load
registerLoader(() => (opened ? fetchUpcomingCalendar() : undefined));

export default { id: "calendar", mount: setupCalendarExtras };
