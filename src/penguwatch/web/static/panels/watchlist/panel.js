// Library tab: filters, paged loading (the server sends PAGE_SIZE titles at a time, the next page as you scroll) and
// per-card patching.
import { api, showLoadError, showLoading } from "../../js/api.js";
import { on } from "../../js/bus.js";
import { registerLoader } from "../../js/data.js";
import { registerAction } from "../../js/dispatch.js";
import { catalogLabel } from "../../js/drivers.js";
import { state } from "../../js/state.js";
import { activateTab, onTabActivated } from "../../js/tabs.js";
import { esc, icon } from "../../js/util.js";
import { createCard, fillCard } from "./cards.js";
import { setupTidy } from "./tidy.js";

const TAB = "watchlist-tab";
const PAGE_SIZE = 60;
const MAX_REQUEST = 500; // the most titles one request asks for when the whole list showing is reloaded
let shown = [];          // the shows loaded so far (the first pages of the filtered list, in display order); each has a card
let total = 0;           // how many titles the server has for these filters (X-Total-Count)
let nextOffset = 0;      // where the next page starts on the server (loaded, less those removed since)
let loadingMore = false; // a next page is on its way
let observer = null;     // watches the "show more" sentinel at the end of the grid
let fetchSeq = 0;        // drops the answer of a fetch that a newer one has overtaken

// The Library's filters (the controls above the grid); the cards read state.shows
const filters = {
  status: "watching",
  activeOnly: false,
  household: "",
  readyToBinge: false,
  serviceId: "",
  mediaType: "",
  sortBy: "priority",
  minSource: "",      // a rating source id, with minValue: only titles rated at least that
  minValue: "",
  search: "",
  hideUnreleased: false,   // "Hide not out yet": the server leaves out titles that are not out (released=true); remembered per browser
};
const HIDE_KEY = "wt-hide-unreleased";
let counts = null;         // while hiding: {status: {total, hidden}} over the other filters, for the chips and the empty state

const gridEl = () => document.getElementById("shows-container");

// The filters every request shares (all but the status, the sort and "released"), as query parameters.
function filterParams() {
  const params = new URLSearchParams({ view: "card" });
  const f = filters;
  if (f.readyToBinge) params.append("ready_to_binge", "true");
  if (f.activeOnly) params.append("only_active_services", "true");
  // a person: the titles they want alone (shared ones are under "shared"), as "Me only" was before 0.17
  if (f.household === "shared") params.append("shared", "true");
  else if (f.household) { params.append("member", f.household); params.append("shared", "false"); }
  if (f.serviceId) params.append("service_id", f.serviceId);
  if (f.mediaType) params.append("media_type", f.mediaType);
  if (f.minSource && f.minValue !== "" && Number.isFinite(Number(f.minValue))) params.append("min_rating", `${f.minSource}:${f.minValue}`);
  if (f.search) params.append("search", f.search);
  return params;
}

// {status: {total, hidden}} over the filters but the status (the server counts; no list is sent)
async function statusCounts() {
  const params = filterParams();
  params.delete("view");
  params.delete("ready_to_binge");   // the chips count the titles the other filters leave, ready or not
  return api(`/api/shows/counts?${params.toString()}`);
}

// "46 of 64" on a status chip where something is hidden; none on the others, and none while nothing is hidden.
function showCounts() {
  document.querySelectorAll("#watchlist-tab .filter-tab").forEach((tab) => {
    tab.querySelector(".tab-n")?.remove();
    if (!counts) return;
    const status = tab.getAttribute("data-status");
    const all = Object.entries(counts).filter(([k]) => !status || k === status).map(([, v]) => v);
    const total = all.reduce((n, c) => n + c.total, 0);
    const hidden = all.reduce((n, c) => n + c.hidden, 0);
    if (!hidden) return;
    const n = document.createElement("span");
    n.className = "tab-n";
    n.textContent = `${total - hidden} of ${total}`;
    n.title = `${hidden} not out yet, hidden`;
    tab.appendChild(n);
  });
}

// The parameters of one page of the list: the filters, the status, the sort and "released"
function listParams() {
  const params = filterParams();
  if (filters.status) params.append("status", filters.status);
  if (filters.sortBy) params.append("sort_by", filters.sortBy);
  if (filters.hideUnreleased) params.append("released", "true");
  return params;
}

async function fetchPage(offset, limit) {
  const params = listParams();
  params.append("limit", String(limit));
  params.append("offset", String(offset));
  let count = null;
  const rows = await api(`/api/shows?${params.toString()}`, { onHeaders: (h) => { count = Number(h.get("x-total-count")); } });
  return { rows, count: Number.isFinite(count) ? count : offset + rows.length };
}

// `keep` loads as many cards as were showing (used after a change); otherwise the list restarts from the top.
async function fetchShows({ keep = false } = {}) {
  const seq = ++fetchSeq;
  loadingMore = false;
  showLoading(gridEl(), "Loading your library…");
  gridEl().setAttribute("aria-busy", "true");   // until the answer is drawn (a test waits on it)
  try {
    const want = keep ? Math.max(shown.length, PAGE_SIZE) : PAGE_SIZE;
    // while hiding, one more request over the same filters without the status: how many titles each status has and how
    // many of them are not out (the chips say "46 of 64")
    const pages = (async () => {
      let rows = [];
      let count = 0;
      do {
        const page = await fetchPage(rows.length, Math.min(want - rows.length, MAX_REQUEST));
        rows = rows.concat(page.rows);
        count = page.count;
        if (!page.rows.length) break;
      } while (rows.length < want && rows.length < count);
      return { rows, count };
    })();
    const [{ rows, count }, all] = await Promise.all([pages, filters.hideUnreleased ? statusCounts() : null]);
    if (seq !== fetchSeq) return;
    state.shows = shown = rows;
    total = count;
    nextOffset = rows.length;
    counts = all;
    showCounts();
    renderShows();
  } catch (err) {
    if (seq !== fetchSeq) return;
    console.error("Error fetching shows:", err);
    showLoadError(gridEl(), err);
  } finally {
    if (seq === fetchSeq) gridEl().removeAttribute("aria-busy");
  }
}

// The next page of the list, appended after the cards showing.
async function loadMore() {
  if (loadingMore || shown.length >= total) return;
  loadingMore = true;
  const seq = fetchSeq;
  try {
    const { rows, count } = await fetchPage(nextOffset, PAGE_SIZE);
    if (seq !== fetchSeq) return;
    const have = new Set(shown.map((s) => s.id));
    const fresh = rows.filter((s) => !have.has(s.id));
    nextOffset += rows.length;
    total = rows.length ? count : shown.length;   // the list ended earlier than the count said
    shown.push(...fresh);
    appendCards(fresh);
  } catch (err) {
    if (seq !== fetchSeq) return;
    console.error("Error fetching more shows:", err);
    renderSentinel();
  } finally {
    if (seq === fetchSeq) loadingMore = false;
  }
}

function setCount() {
  const el = document.getElementById("library-count");
  if (el) el.textContent = `${total} ${total === 1 ? "title" : "titles"}`;
}

// --- Library ---

function emptyStateHtml() {
  const q = filters.search.trim();
  const hidden = filters.hideUnreleased && counts ? Object.entries(counts).filter(([k]) => !filters.status || k === filters.status)
    .reduce((n, [, v]) => n + v.hidden, 0) : 0;
  if (hidden && !q) {
    return `<div class="empty">${icon("library")}<span><b>${hidden === 1 ? "The only title here is not out yet" : `All ${hidden} titles here are not out yet`}</b>Switch off "Hide not out yet" to see ${hidden === 1 ? "it" : "them"}.</span></div>`;
  }
  return q
    ? `<div class="empty">${icon("search")}<span><b>"${esc(q)}" isn't in your library${filters.status ? " with these filters" : ""}.</b>
          <button class="btn primary" data-call="openAddModal" data-args='${esc(JSON.stringify([q]))}'>${icon("search")}Search ${esc(catalogLabel())} for "${esc(q)}" and add it</button></span>
        </div>`
    : `<div class="empty">${icon("library")}<span><b>Nothing matches these filters</b>Try other filters, or use Add title to search ${esc(catalogLabel())}.</span></div>`;
}

function renderShows() {
  const container = gridEl();
  if (observer) observer.disconnect();
  container.replaceChildren();
  setCount();
  if (!shown.length) {
    container.innerHTML = emptyStateHtml();
    return;
  }
  appendCards(shown);
}

// Add cards for `rows` (already in `shown`) and put the "show more" sentinel after them.
function appendCards(rows) {
  const container = gridEl();
  container.querySelector("#shows-sentinel")?.remove();
  const frag = document.createDocumentFragment();
  for (const row of rows) frag.appendChild(createCard(row));
  container.appendChild(frag);
  renderSentinel();
}

// The "Show more (N left)" sentinel at the end of the grid while titles are left on the server; it loads the next page
// when it nears the screen.
function renderSentinel() {
  const container = gridEl();
  container.querySelector("#shows-sentinel")?.remove();
  if (observer) observer.disconnect();
  setCount();
  if (shown.length >= total) return;
  const sentinel = document.createElement("div");
  sentinel.id = "shows-sentinel";
  sentinel.className = "shows-sentinel";
  sentinel.innerHTML = `<button type="button" class="btn outline" data-action="show-more">Show more (${total - shown.length} left)</button>`;
  container.appendChild(sentinel);
  if (typeof IntersectionObserver === "undefined") return;   // the button is the fallback
  observer ||= new IntersectionObserver((entries) => {
    if (entries.some((e) => e.isIntersecting)) loadMore();
  }, { rootMargin: "800px 0px" });
  observer.observe(sentinel);
}

// Would the server still return this show for the active filters? (Search is not re-checked: no editable field changes it.)
function matchesFilters(show) {
  const f = filters;
  if (f.status && show.status !== f.status) return false;
  const who = show.household || [];
  if (f.household === "shared" && who.length < 2) return false;
  if (f.household && f.household !== "shared" && !(who.length === 1 && who[0] === f.household)) return false;
  if (f.mediaType && (show.media_type || "show") !== f.mediaType) return false;
  if (f.readyToBinge && !show.is_ready_to_binge) return false;
  if (f.hideUnreleased && !show.is_released) return false;
  if (f.serviceId && !f.activeOnly) {
    const none = f.serviceId === "unassigned" || f.serviceId === "none";
    if (none ? show.service_id : show.service_id !== f.serviceId) return false;
  }
  return true;
}

// Patch one card from the Show an endpoint returned; drop it if it no longer matches the filters.
function applyShowUpdate(updated) {
  const idx = shown.findIndex((s) => s.id === updated.id);
  if (idx === -1) return;
  const before = shown[idx];
  if (filters.activeOnly && before.service_id !== updated.service_id) {
    fetchShows({ keep: true });     // "on an active service" depends on bundles; let the server decide
    return;
  }
  if (!matchesFilters(updated)) return removeShow(updated.id);
  shown[idx] = updated;
  const card = gridEl().querySelector(`[data-show-id="${updated.id}"]`);
  if (card) fillCard(card, updated);
}

// Remove a show from the list and its card from the grid (deleted, or no longer matching the filters).
function removeShow(showId) {
  const idx = shown.findIndex((s) => s.id === showId);
  if (idx === -1) return;
  shown.splice(idx, 1);
  total = Math.max(0, total - 1);
  nextOffset = Math.max(0, nextOffset - 1);   // the server's list moved up by one too
  gridEl().querySelector(`[data-show-id="${showId}"]`)?.remove();
  setCount();
  if (!shown.length && total === 0) return renderShows();
  renderSentinel();   // refresh the "N left" count
  if (shown.length < PAGE_SIZE && shown.length < total) loadMore();   // keep a full page showing
}

// --- Library filters ---

function setStatusTab(status) {
  document.querySelectorAll("#watchlist-tab .filter-tab").forEach((t) => {
    const on = t.getAttribute("data-status") === status;
    t.classList.toggle("active", on);
    t.setAttribute("aria-pressed", String(on));
  });
  filters.status = status;
}

function setupFilterListeners() {
  document.querySelectorAll("#watchlist-tab .filter-tab").forEach((tab) => {
    tab.addEventListener("click", () => {
      setStatusTab(tab.getAttribute("data-status"));
      fetchShows();
    });
  });
  const bind = (id, prop, evt = "change", getter = (e) => e.target.value) => {
    const el = document.getElementById(id);
    if (el)
      el.addEventListener(evt, (e) => {
        filters[prop] = getter(e);
        fetchShows();
      });
  };
  bind("filter-active-services", "activeOnly", "change", (e) => e.target.checked);
  bind("filter-household-select", "household");
  bind("filter-ready-binge", "readyToBinge", "change", (e) => e.target.checked);
  const hide = document.getElementById("filter-hide-unreleased");
  try { filters.hideUnreleased = localStorage.getItem(HIDE_KEY) === "1"; } catch { /* private mode */ }
  if (hide) {
    hide.checked = filters.hideUnreleased;
    hide.addEventListener("change", () => {
      filters.hideUnreleased = hide.checked;
      try { localStorage.setItem(HIDE_KEY, hide.checked ? "1" : "0"); } catch { /* ignore */ }
      fetchShows();
    });
  }
  bind("filter-service-select", "serviceId");
  bind("filter-media-select", "mediaType");
  bind("sort-by-select", "sortBy");
  bind("filter-minrating-source", "minSource");
  bind("filter-minrating-value", "minValue", "change");
  document.getElementById("filter-minrating-source")?.addEventListener("change", (e) => {
    const value = document.getElementById("filter-minrating-value");
    value.disabled = !e.target.value;
    if (!e.target.value) { value.value = ""; filters.minValue = ""; }
  });

  // The search applies 300 ms after the last keystroke, and only when the text differs from what the list already
  // shows: a re-fetch would throw away a card editor the person has opened since. data-applied is the text the list
  // reflects (a test waits on it).
  let searchTimeout = null;
  const searchBox = document.getElementById("watchlist-search");
  searchBox.dataset.applied = filters.search;
  searchBox.addEventListener("input", (e) => {
    clearTimeout(searchTimeout);
    searchTimeout = setTimeout(() => {
      const value = e.target.value;
      searchBox.dataset.applied = value;
      if (value === filters.search) return;
      filters.search = value;
      fetchShows();
    }, 300);
  });
}

// The sort and "at least" pickers list the rating sources; refilled when the list changes. Option text is set as text.
function fillRatingControls(sources) {
  const option = (value, text) => {
    const o = document.createElement("option");
    o.value = value;
    o.textContent = text;
    return o;
  };
  const sort = document.getElementById("sort-by-select");
  if (sort) {
    sort.querySelector("optgroup[data-ratings]")?.remove();
    sort.querySelectorAll("option[data-builtin]").forEach((o) => o.remove());
    // the built-in sources (the drivers'), right after "Priority & Rating"
    sources.filter((s) => s.builtin).reverse().forEach((s) => {
      const o = option(s.id, `Highest ${s.label} Rating`);
      o.dataset.builtin = "1";
      sort.options[0].after(o);
    });
    const mine = sources.filter((s) => !s.builtin);
    if (mine.length) {
      const group = document.createElement("optgroup");
      group.label = "Your rating sources";
      group.dataset.ratings = "1";
      mine.forEach((s) => group.appendChild(option(`rating:${s.id}`, `Highest ${s.name}`)));
      sort.appendChild(group);
    }
    if (filters.sortBy.startsWith("rating:") && !sources.some((s) => `rating:${s.id}` === filters.sortBy)) {
      filters.sortBy = "priority";
      sort.value = "priority";
      fetchShows();
    } else sort.value = filters.sortBy;
  }
  const min = document.getElementById("filter-minrating-source");
  if (min) {
    min.replaceChildren(option("", "Any rating"), ...sources.map((s) => option(s.id, `${s.name} at least`)));
    if (filters.minSource && !sources.some((s) => s.id === filters.minSource)) {
      filters.minSource = "";
      filters.minValue = "";
      document.getElementById("filter-minrating-value").value = "";
      document.getElementById("filter-minrating-value").disabled = true;
      fetchShows();
    }
    min.value = filters.minSource;
  }
}

// Poster cards vs. a compact list. Remembered per browser; "#/library?view=compact" forces it.
function setupViewToggle() {
  const btn = document.getElementById("btn-view-toggle");
  const grid = gridEl();
  if (!btn || !grid) return;
  const apply = (compact) => {
    grid.classList.toggle("compact", compact);
    btn.setAttribute("aria-pressed", String(compact));
    btn.innerHTML = compact ? `${icon("heat")}<span>Cards</span>` : `${icon("list")}<span>Compact</span>`;
  };
  let compact = false;
  try { compact = localStorage.getItem("wt-view") === "compact"; } catch { /* private mode */ }
  const fromUrl = new URLSearchParams(location.hash.split("?")[1] || "").get("view");
  if (fromUrl) compact = fromUrl === "compact";
  apply(compact);
  btn.addEventListener("click", () => {
    compact = !compact;
    apply(compact);
    try { localStorage.setItem("wt-view", compact ? "compact" : "cards"); } catch { /* ignore */ }
  });
}

// The services filter lists every service; refilled whenever the list changes
function fillServiceFilter(services) {
  const select = document.getElementById("filter-service-select");
  if (!select) return;
  const currentVal = select.value;
  select.innerHTML = '<option value="">All Services / Networks</option><option value="unassigned">Unassigned / Other</option>';
  services.forEach((s) => {
    const opt = document.createElement("option");
    opt.value = s.id;
    opt.textContent = s.is_active ? `${s.name} (active)` : s.name;
    select.appendChild(opt);
  });
  select.value = currentVal;
}

// Another tab asks for one service's titles (the Optimizer's "View"): every other filter is reset.
function showServiceTitles(serviceId) {
  activateTab(TAB);
  const select = document.getElementById("filter-service-select");
  if (select) select.value = serviceId;
  filters.serviceId = serviceId;
  const reset = (id, prop, val) => {
    const el = document.getElementById(id);
    if (!el) return;
    if (el.type === "checkbox") el.checked = val;
    else el.value = val;
    filters[prop] = val;
  };
  reset("filter-active-services", "activeOnly", false);
  reset("filter-household-select", "household", "");
  reset("filter-ready-binge", "readyToBinge", false);
  reset("filter-media-select", "mediaType", "");
  reset("watchlist-search", "search", "");
  document.getElementById("watchlist-search").dataset.applied = "";
  reset("filter-minrating-source", "minSource", "");
  reset("filter-minrating-value", "minValue", "");
  document.getElementById("filter-minrating-value").disabled = true;
  setStatusTab("");
  fetchShows();
}

registerAction("show-more", () => loadMore());
onTabActivated(TAB, () => fetchShows());
registerLoader(fetchShows);
on("services-loaded", fillServiceFilter);
on("rating-sources-loaded", fillRatingControls);
on("show-updated", applyShowUpdate);
on("show-removed", removeShow);
on("subscriptions-changed", () => fetchShows());
on("titles-changed", () => (state.activeTab === TAB ? fetchShows({ keep: true }) : undefined));
on("show-service-titles", showServiceTitles);

export default {
  id: "watchlist",
  mount() {
    setupViewToggle();
    setupFilterListeners();
    setupTidy();
  },
};
