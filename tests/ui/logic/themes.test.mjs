// js/themes.js and theme.js: which theme a browser shows, what the menu says, and the effect engine's limits, on the server's
// real list of themes (PENGUWATCH_LOOKS, from tests/test_ui_logic.py) and with every real effect. How a theme looks is the
// `looks` run's job (steps/core.mjs).
import assert from "node:assert/strict";
import fs from "node:fs";
import { beforeEach, mock, test } from "node:test";
import vm from "node:vm";
import { answered, dashboard, setMedia, source, themePage } from "./page-stub.mjs";

const looks = JSON.parse(fs.readFileSync(process.env.PENGUWATCH_LOOKS, "utf8"));
const effects = looks.filter((l) => l.effect);
const REDUCED = "(prefers-reduced-motion: reduce)";
const DARK = "(prefers-color-scheme: dark)";
let copy = 0;

// moves the clock, a millisecond at a time, as the engine's timers and frames follow one another
const pass = (ms) => { for (let i = 0; i < ms; i++) mock.timers.tick(1); };

async function open(options = {}) {
  const page = themePage({ looks, ...options });
  const themes = await dashboard("js/themes.js", `copy=${++copy}`);
  themes.initThemes();
  page.load();
  await answered();
  return { page, themes, pick: async (id) => { themes.setLook(id); page.load(); await answered(); } };
}

beforeEach(() => {
  mock.timers.reset();
  mock.timers.enable({ apis: ["setTimeout", "Date"], now: 1_000_000 });
  localStorage.clear();
  document.hidden = false;
  setMedia(REDUCED, false);
  setMedia(DARK, false);
});

// ---------- theme.js: before the first paint ----------
function boot(stored = {}, { list = looks, look = "default" } = {}) {
  const kept = new Map(Object.entries(stored));
  const attributes = new Map(Object.entries(list ? { "data-looks": JSON.stringify(list), "data-look-default": look } : {}));
  const written = [];
  vm.runInNewContext(source("theme.js"), {
    localStorage: { getItem: (k) => kept.get(k) ?? null, setItem: (k, v) => kept.set(k, v), removeItem: (k) => kept.delete(k) },
    document: {
      documentElement: { getAttribute: (k) => attributes.get(k) ?? null, setAttribute: (k, v) => attributes.set(k, v), removeAttribute: (k) => attributes.delete(k) },
      createElement: () => ({ marks: [], setAttribute(k, v) { this.marks.push([k, v]); }, get outerHTML() { return [this.rel, this.href, ...this.marks.map((m) => m.join("="))].join(" "); } }),
      write: (html) => written.push(html),
    },
  });
  return { shows: `${attributes.get("data-look") ?? ""}|${attributes.get("data-theme") ?? ""}`, written, kept: Object.fromEntries(kept) };
}

test("a kept theme and mode are on the page before it is drawn, with that theme's stylesheets, for every theme", () => {
  assert.ok(looks.length >= 17 && effects.length === 5, `${looks.length} themes, ${effects.length} effects`);
  for (const look of looks) {
    for (const mode of ["dark", "light"]) {
      const got = boot({ "penguwatch.look": look.id, "penguwatch.mode": mode });
      assert.equal(got.shows, `${look.id}|${look.modes.includes(mode) ? mode : look.modes[0]}`);
      const want = [look.css && `stylesheet ${look.css} data-look-css=${look.id}`, look.skin && `stylesheet ${look.skin} data-look-skin=${look.id}`].filter(Boolean);
      assert.deepEqual(got.written, want, look.id);
    }
  }
});

test("with nothing kept: the server's theme and the system's mode; a kept theme wins, one that is gone does not", () => {
  assert.equal(boot({}, { look: "nord" }).shows, "nord|");
  assert.equal(boot({}, { look: "dracula" }).shows, "dracula|dark", "its one mode");
  assert.equal(boot({ "penguwatch.look": "default" }, { look: "nord" }).shows, "default|");
  assert.equal(boot({ "penguwatch.look": "long-gone" }, { look: "nord" }).shows, "nord|");
  assert.equal(boot({ "penguwatch.mode": "dark" }, { list: null }).shows, "|dark", "the sign-in page has no themes");
});

test("the key from before themes becomes the mode, once; the theme stays the server's", () => {
  for (const old of ["light", "dark"]) {
    const got = boot({ "penguwatch.theme": old }, { look: "nord" });
    assert.deepEqual([got.shows, got.kept], [`nord|${old}`, { "penguwatch.mode": old }]);
  }
  assert.deepEqual(boot({ "penguwatch.theme": "blue" }).kept, {}, "not a mode: dropped");
  const both = boot({ "penguwatch.theme": "light", "penguwatch.mode": "dark" });
  assert.deepEqual([both.shows, both.kept], ["default|dark", { "penguwatch.mode": "dark" }], "a newer pick wins");
});

test("only a stylesheet of ours, under /static/v/, is ever linked", () => {
  const bad = (css) => boot({ "penguwatch.look": "x" }, { list: [{ id: "x", name: "X", modes: ["dark"], css }] }).written;
  for (const css of ["https://example.test/static/v/1/themes/x/theme.css", "//example.test/x.css", "/static/v/1/themes/x/../../x.css", "/static/v/1/themes/x/x.js", 7]) assert.deepEqual(bad(css), [], String(css));
  assert.equal(bad("/static/v/1/themes/x/theme.css").length, 1);
});

// ---------- js/themes.js: a switch on the open page ----------
test("a pick shows once its stylesheets have loaded, unlinks the old ones and is kept; the last of two quick picks wins", async () => {
  const { page, themes, pick } = await open();
  let changes = 0;
  document.addEventListener("themechange", () => changes++);
  themes.setLook("cinema");
  await answered();
  assert.equal(page.root.dataset.look, "default", "not before its styles are there");
  page.load();
  await answered();
  assert.equal(page.shows(), `cinema|${looks.find((l) => l.id === "cinema").modes.length === 1 ? "dark" : ""}|cinema/theme.css,cinema/skin.css`);
  assert.equal(page.colour.content, "bg of cinema", "the browser's own bar follows");
  assert.equal(localStorage.getItem("penguwatch.look"), "cinema");
  assert.ok(changes >= 1);
  themes.setLook("nord");
  themes.setLook("gruvbox");
  page.load();
  await answered();
  assert.equal(page.shows().split("|")[0], "gruvbox");
  assert.equal(page.links.map((l) => l.dataset.lookCss ?? l.dataset.lookSkin).join(), "gruvbox");
  await pick("");
  assert.equal(page.shows(), "default||");
  assert.equal(localStorage.getItem("penguwatch.look"), null, "the server's default is no pick");
  await pick("long-gone");
  assert.equal(localStorage.getItem("penguwatch.look"), null);
});

test("light and dark: kept, the system's when nothing is picked, and a theme with one mode forces it without losing the pick", async () => {
  const { page, themes, pick } = await open();
  themes.setMode("light");
  assert.deepEqual([page.root.dataset.theme, themes.isDark()], ["light", false]);
  await pick("dracula");
  assert.deepEqual([page.root.dataset.theme, localStorage.getItem("penguwatch.mode")], ["dark", "light"]);
  await pick("");
  assert.equal(page.root.dataset.theme, "light");
  themes.setMode("");
  assert.deepEqual([page.root.dataset.theme, localStorage.getItem("penguwatch.mode"), themes.isDark()], [undefined, null, false]);
  setMedia(DARK, true);
  assert.equal(themes.isDark(), true);
});

// ---------- the menu ----------
const menuOf = (themes) => {
  const menu = { innerHTML: "" };
  themes.fillThemeMenu(menu);
  const items = [...menu.innerHTML.matchAll(/<button type="button" role="(\w+)" aria-checked="(\w+)" data-action="([\w-]+)" data-arg="([^"]*)"( disabled)?>(.*?)<\/button>/g)]
    .map(([, role, checked, action, arg, off, words]) => ({ role, checked: checked === "true", action, arg, off: Boolean(off), words: words.replace(/<[^>]+>/g, " ").replace(/\s+/g, " ").trim() }));
  return { items, checked: items.filter((i) => i.checked && i.action !== "toggle-effects").map((i) => `${i.action}:${i.arg}`).join(), why: [...menu.innerHTML.matchAll(/<p class="tm-why">(.*?)<\/p>/g)].map((m) => m[1]).join(" ") };
};

test("the menu checks the theme and mode in use, for every theme; a one-mode theme says so and locks the modes", async () => {
  const { themes, pick } = await open({ look: "nord" });
  assert.equal(menuOf(themes).checked, "pick-look:,pick-mode:");
  assert.match(menuOf(themes).items[0].words, /Use the default Nord$/);
  themes.setMode("dark");
  for (const look of looks) {
    await pick(look.id);
    const { items, checked, why } = menuOf(themes);
    assert.equal(checked, `pick-look:${look.id},pick-mode:${look.modes.length === 1 ? look.modes[0] : "dark"}`);
    assert.deepEqual(items.filter((i) => i.action === "pick-look").map((i) => i.arg).sort(), ["", ...looks.map((l) => l.id)].sort());
    assert.deepEqual(items.filter((i) => i.action === "pick-mode").map((i) => i.off), Array(3).fill(look.modes.length === 1));
    if (look.modes.length === 1) assert.ok(why.includes(`has a ${look.modes[0]} look only`), why);
    assert.equal(/has no animation/.test(why), !look.effect, look.id);
  }
});

// ---------- effects: the engine's limits, with every real effect ----------
for (const look of effects) {
  test(`${look.id}: its effect draws at most 12 frames a second, stops with the theme, and leaves nothing behind`, async () => {
    const { page, pick } = await open();
    pass(2000);
    assert.deepEqual([page.effect(), page.drawn], ["|", 0], "the standard theme has none");
    await pick(look.id);
    pass(100);
    assert.equal(page.effect(), `${look.id}|running`);
    const before = page.layer.fxFrames ?? 0;
    pass(5000);
    const frames = page.layer.fxFrames - before;
    const fps = Number(page.layer.dataset.fps);
    assert.ok(fps > 0 && fps <= 12 && frames <= fps * 5 + 1 && frames >= fps * 5 * 0.8, `${frames} frames in 5 s at ${fps} a second`);
    assert.ok(page.layer.children.length > 0, "something to see");
    await pick("nord");
    const at = page.layer.fxFrames;
    pass(3000);
    assert.deepEqual([page.effect(), page.layer.children.length, page.layer.fxFrames], ["|", 0, at]);
  });
}

test("an effect is paused while the tab is hidden and goes on when it shows", async () => {
  const { page, pick } = await open();
  await pick("cinema");
  pass(1000);
  page.hide(true);
  const at = page.layer.fxFrames;
  pass(5000);
  assert.deepEqual([page.effect(), page.layer.fxFrames], ["cinema|paused", at]);
  page.hide(false);
  pass(1500);
  assert.equal(page.effect(), "cinema|running");
  assert.ok(page.layer.fxFrames > at);
});

test("no effect starts while the system asks for reduced motion; it starts and stops as that changes, and the menu says why", async () => {
  setMedia(REDUCED, true);
  const { page, themes, pick } = await open();
  await pick("synthwave");
  pass(2000);
  assert.deepEqual([page.effect(), page.layer.fxFrames ?? 0, page.layer.children.length], ["|", 0, 0]);
  assert.match(page.shows(), /synthwave\/skin\.css/, "the skin still applies");
  assert.match(menuOf(themes).why, /asks for reduced motion/);
  setMedia(REDUCED, false);
  await answered();
  pass(1000);
  assert.equal(page.effect(), "synthwave|running");
  setMedia(REDUCED, true);
  await answered();
  const at = page.layer.fxFrames;
  pass(2000);
  assert.deepEqual([page.effect(), page.layer.fxFrames, page.layer.children.length], ["|", at, 0]);
});

test("an effect whose frames take too long is slowed down, then stopped until it is switched on again", async () => {
  const { page, themes, pick } = await open();
  await pick("amber-crt");
  pass(1000);
  const rate = Number(page.layer.dataset.fps);
  assert.ok(page.drawn > 0);
  page.slow = 3; // ms a frame: within the 4 ms budget
  pass(5000);
  assert.deepEqual([page.effect(), Number(page.layer.dataset.fps)], ["amber-crt|running", rate]);
  page.slow = 9;
  const rates = new Set();
  for (let s = 0; s < 60 && page.layer.dataset.state === "running"; s++) { pass(1000); if (page.layer.dataset.fps) rates.add(Number(page.layer.dataset.fps)); }
  assert.equal(page.effect(), "|over-budget");
  assert.ok([...rates].some((r) => r < rate), `slowed down first (${[...rates]})`);
  const at = page.layer.fxFrames;
  page.slow = 0;
  themes.setMode("dark");
  await answered();
  pass(3000);
  assert.deepEqual([page.layer.fxFrames, page.layer.children.length], [at, 0], "given up: a redraw does not start it again");
  themes.setEffects("on");
  await answered();
  pass(1000);
  assert.deepEqual([page.effect(), Number(page.layer.dataset.fps)], ["amber-crt|running", rate]);
});

test("the Animation switch: this browser's choice, kept, wins over the server's, and stops or starts the effect", async () => {
  const { page, themes, pick } = await open({ effects: "off" });
  await pick("video-store");
  const item = () => { const i = menuOf(themes).items.at(-1); return `${i.role}|${i.checked}|${i.action}|${i.arg}|${i.words}`; };
  assert.deepEqual([page.effect(), item(), localStorage.getItem("penguwatch.effects")], ["|", "menuitemcheckbox|false|toggle-effects|on|Animation: off", null]);
  themes.setEffects("on");
  await answered();
  assert.deepEqual([page.effect(), item(), localStorage.getItem("penguwatch.effects")], ["video-store|running", "menuitemcheckbox|true|toggle-effects|off|Animation: on", "on"]);
  themes.setEffects("off");
  await answered();
  assert.deepEqual([page.effect(), localStorage.getItem("penguwatch.effects"), page.layer.children.length], ["|", "off", 0]);
});

test("an effect that fails is stopped and said in the console; one from elsewhere is never loaded", async () => {
  const said = mock.method(console, "error", () => {});
  const { page, pick } = await open();
  await pick("cinema");
  pass(500);
  mock.method(page.layer, "replaceChildren");
  const canvas = page.layer.children[0];
  const broken = () => { throw new Error("no canvas"); };
  Object.defineProperty(page.layer, "clientWidth", { get: broken });
  pass(1000);
  assert.ok(canvas);
  assert.match(String(said.mock.calls[0]?.arguments[0]), /effect failed and was stopped: no canvas/);
  assert.equal(page.effect(), "|");
  // one that fails half way through its start leaves nothing of what it had put on the page
  localStorage.clear(); // (the kept pick would start it before the canvas below breaks)
  const half = await open();
  const make = document.createElement;
  let canvases = 0;
  document.createElement = (tag) => { const e = make(tag); if (tag === "canvas" && ++canvases === 2) e.getContext = broken; return e; };
  await half.pick("cinema");
  assert.deepEqual([canvases, half.page.effect(), half.page.layer.children.length], [2, "|", 0]);
  assert.match(String(said.mock.calls.at(-1).arguments[0]), /could not start: no canvas/);
  localStorage.clear();
  const before = said.mock.callCount();
  const foreign = [{ id: "default", name: "P", modes: ["dark", "light"] }, { id: "x", name: "X", modes: ["dark"], effect: "https://example.test/static/v/1/themes/x/effect.js" }];
  const other = await open({ looks: foreign });
  await other.pick("x");
  pass(500);
  assert.deepEqual([other.page.effect(), said.mock.callCount() - before], ["|", 0], "not even asked for");
  said.mock.restore();
});
