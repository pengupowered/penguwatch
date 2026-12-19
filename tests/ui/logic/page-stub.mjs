// The least of a web page that the dashboard's modules touch while they are imported, so that plain Node can import them:
//   import { dashboard } from "./page-stub.mjs";   (first, before the module under test: await dashboard("js/util.js"))
// It is not a page: nothing is drawn, found or fetched. What needs one is a browser step (docs/development.md, "Which kind
// of UI test"). themePage() below adds the parts of <html> and <head> that the themes work on.
import fs from "node:fs";
import { registerHooks } from "node:module";
import { answered, element, forget, meta, setMedia, standIn } from "../kit/stand-in.mjs";

export { answered, meta, setMedia };
const STATIC = new URL("../../../src/penguwatch/web/static/", import.meta.url);
export const source = (path) => fs.readFileSync(new URL(path, STATIC), "utf8");
// A module of the dashboard, by its path under static/. `copy`: a fresh copy of it, with none of its state.
export const dashboard = (path, copy = "") => import(new URL(path, STATIC).href + (copy ? `?${copy}` : ""));

// The page imports a theme's effect by the URL the server gives it (/static/v/<version>/themes/...): the real file.
registerHooks({ resolve: (name, context, next) => next(/^\/static\/v\//.test(name) ? new URL(name.replace(/^\/static\/v\/[\w-]+\//, ""), STATIC).href : name, context) });

standIn({ url: "http://penguwatch-test/" });

// The page as the themes see it: <html> with what the server writes on it, the links in <head>, the effect's layer, and a
// clock that only the test moves (with node:test's mock timers on: pass(ms)). A stylesheet link "loads" when load() says so.
export function themePage({ looks, look = "default", effects = "on" }) {
  const page = { links: [], drawn: 0, slow: 0, late: 0 };
  forget(); // (the modules of an earlier page no longer hear anything)
  const root = element({ dataset: { looks: JSON.stringify(looks), lookDefault: look, look, effectsDefault: effects } });
  document.documentElement = root;
  const colour = { content: "" };
  const link = () => {
    const l = Object.assign(new EventTarget(), { dataset: {}, after: (next) => page.links.splice(page.links.indexOf(l) + 1, 0, next), remove: () => page.links.splice(page.links.indexOf(l), 1) });
    return l;
  };
  // a canvas whose every call does nothing; clearing it counts a drawing, and costs `slow` ms
  const brush = () => new Proxy({}, { get: (kept, name) => kept[name] ?? (name === "clearRect" ? () => { page.drawn++; page.late += page.slow; } : () => brush()), set: (kept, name, v) => { kept[name] = v; return true; } });
  const canvas = () => element({ getContext: brush, remove() { page.layer.children = page.layer.children.filter((c) => c !== this); } });
  page.layer = element({ children: [], clientWidth: 1200, clientHeight: 800, append(...c) { this.children.push(...c); }, appendChild(c) { this.children.push(c); return c; }, replaceChildren(...c) { this.children = c; } });
  document.createElement = (tag) => (tag === "link" ? link() : tag === "canvas" ? canvas() : element());
  document.head = element({ append: (l) => page.links.push(l) });
  document.getElementById = (id) => (id === "fx-layer" ? page.layer : null);
  document.querySelector = (s) => (s === 'meta[name="theme-color"]' ? colour : null);
  document.querySelectorAll = (s) => page.links.filter((l) => (s === "link[data-look-css]" ? "lookCss" in l.dataset : "lookSkin" in l.dataset));
  globalThis.getComputedStyle = () => ({ getPropertyValue: (name) => (name === "--bg" ? `bg of ${root.dataset.look}` : name.startsWith("--") && /curtain/.test(name) ? "40px" : "#102030") });
  performance.now = () => Date.now() + page.late;
  return Object.assign(page, {
    root, colour,
    load: () => page.links.forEach((l) => l.dispatchEvent(new Event("load"))),
    hide: (hidden) => { document.hidden = hidden; document.dispatchEvent(new Event("visibilitychange")); },
    shows: () => `${root.dataset.look}|${root.dataset.theme ?? ""}|${page.links.map((l) => l.href.split("/").slice(-2).join("/")).join()}`,
    effect: () => `${page.layer.dataset.fx ?? ""}|${page.layer.dataset.state ?? ""}`,
  });
}
