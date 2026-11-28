// Browser smoke test of the dashboard: the runner. Usage: node smoke.mjs BASE_URL OUT_DIR VARIANT
// (PGBROWSER = dir with node_modules/puppeteer-core; variants: demo, token, see test_ui_smoke.py)
// Supported way to run it: scripts/test-ui.sh (locked-down container, see Dockerfile.ui); the image sets PGBROWSER,
// PUPPETEER_EXECUTABLE_PATH (Debian's chromium) and PENGUWATCH_BROWSER_ARGS. Alternative: an installed Chrome named by
// PUPPETEER_EXECUTABLE_PATH, with puppeteer-core installed from tests/ui/runner/package-lock.json into $PGBROWSER.
// It is launched with puppeteer's default arguments plus the space separated PENGUWATCH_BROWSER_ARGS (in the container:
// --no-sandbox).
//
// This file only launches the browser (lib.mjs), finds the step files (steps/*.mjs, see docs/development.md), checks them
// (guards.mjs) and runs the steps of this variant. The steps drive the page the way a person does (tabs, buttons,
// dialogs). The run fails on any failed step, page error, console error, CSP violation or failed same-origin request,
// and reports every failure, not only the first.
//
// Order: core.mjs first, then the panels in the order they have on the page, then the dialogs alphabetically. Before each
// file after the first the page is reset (desktop size, system theme, nothing stored, a fresh page load), so a step file
// only relies on what its own earlier steps did. A step that fails ends its file (the page state is unknown) but not
// the run; a step marked `fatal` ends the run.
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import { createContext } from "./lib.mjs";
import { checkSources, checkSubjects, libNames } from "./guards.mjs";

const [base, outDir, variant] = process.argv.slice(2);
// PENGUWATCH_BROWSER=firefox: one pass in Firefox (WebDriver BiDi), only these step files (docs/development.md). A step that
// needs a Chromium-only API says so with the option `chromiumOnly: "<reason>"`; Firefox skips it and prints the reason.
const firefox = process.env.PENGUWATCH_BROWSER === "firefox";
const FIREFOX_FILES = ["core.mjs"];
const here = path.dirname(fileURLToPath(import.meta.url));
const stepsDir = path.join(here, "steps");
const staticDir = path.resolve(here, "../../src/penguwatch/web/static");

// ---- find and check the step files before opening a browser ----
const names = fs.readdirSync(stepsDir).filter((f) => f.endsWith(".mjs")).sort();
const modules = [];
for (const file of names) modules.push({ file, ...(await import(pathToFileURL(path.join(stepsDir, file)).href)) });
const early = checkSources(names.map((file) => ({ file, source: fs.readFileSync(path.join(stepsDir, file), "utf8") })), libNames(fs.readFileSync(path.join(here, "lib.mjs"), "utf8")));
for (const m of modules) if (!Array.isArray(m.steps) || typeof m.subject !== "string") early.push(`${m.file}: must export subject and steps`);
const dialogIds = fs.readdirSync(path.join(staticDir, "dialogs"));

const ctx = await createContext({ base, outDir, variant });
const { page, stats, problems } = ctx;
const fail = async (message, extra = {}) => {
  console.log(JSON.stringify({ failed: message, passed: stats.steps, problems, ...extra }, null, 1));
  await ctx.browser.close();
  process.exit(1);
};

// panel ids come from the page itself (the panels the server discovered)
await page.goto(base + "/", { waitUntil: "load" });
if (variant === "token") await ctx.signInWithToken(); // the app has an access token: its sign-in page comes first
await ctx.pageReady();
const panelIds = await ctx.panelOrder();
early.push(...checkSubjects(modules.filter((m) => typeof m.subject === "string"), panelIds, dialogIds));
if (early.length) await fail("step files", { problems: early });

const rank = (m) => (m.subject === "core" ? 0 : m.subject.startsWith("panel:") ? 1 : 2);
const panelRank = (m) => (m.subject.startsWith("panel:") ? panelIds.indexOf(m.subject.slice(6)) : 0);
modules.sort((a, b) => rank(a) - rank(b) || panelRank(a) - panelRank(b) || a.file.localeCompare(b.file));

// ---- run ----
// PENGUWATCH_SMOKE_ONLY=<text>: run only the steps whose label ("<subject>: <name>") contains the text (to repeat one step; docs/development.md).
// PENGUWATCH_SMOKE_THROTTLE=<n>: Chromium runs n times slower (CDP CPU throttling), to reproduce what a loaded machine does.
const only = process.env.PENGUWATCH_SMOKE_ONLY ?? "";
const throttle = Number(process.env.PENGUWATCH_SMOKE_THROTTLE ?? 1);
if (throttle > 1 && !firefox) await (await page.createCDPSession()).send("Emulation.setCPUThrottlingRate", { rate: throttle });
const todoOf = (m) => m.steps.filter(([n, , o]) => (o?.variants ?? m.variants ?? ["demo"]).includes(variant) && !(firefox && o?.chromiumOnly) && `${m.subject}: ${n}`.includes(only));
const mine = modules.filter((m) => (!firefox || FIREFOX_FILES.includes(m.file)) && todoOf(m).length);
const skipped = firefox ? mine.flatMap((m) => m.steps.filter(([, , o]) => o?.chromiumOnly).map(([n, , o]) => `${m.subject}: ${n} (not in Firefox: ${o.chromiumOnly})`)) : [];
const fileMs = {};
let started = false;
run: for (const m of mine) {
  const todo = todoOf(m);
  const t0 = Date.now();
  if (started) await ctx.resetPage();
  started = true;
  let fatal = false;
  for (const [i, [name, fn, opts]] of todo.entries()) {
    const label = `${m.subject}: ${name}`;
    if (await ctx.step(label, fn)) continue;
    if (opts?.fatal) fatal = true;
    else skipped.push(...todo.slice(i + 1).map(([n]) => `${m.subject}: ${n}`));
    break; // the rest of this file starts from a page in an unknown state
  }
  fileMs[m.file] = Date.now() - t0;
  if (fatal) break run;
}

// ---- finish ----
await new Promise((r) => setTimeout(r, 1500)); // late errors (timers, requests still in flight)
const csp = await page.evaluate(() => window.__csp);
const scripts = await page.$$eval("script[src]", (s) => s.map((e) => `${e.type || "classic"} ${e.getAttribute("src")}`));
if (csp.length) problems.push(`CSP violations: ${csp.join("; ")}`);
if (ctx.dialogs.length) problems.push(`unexpected dialogs: ${ctx.dialogs.join("; ")}`);
const bad = stats.failed.length > 0 || problems.length > 0;
console.log(JSON.stringify({ steps: stats.steps.length, assertions: stats.assertions, failed: stats.failed, skipped, passed: stats.steps, scripts, fileMs, problems }, null, 1));
await ctx.browser.close();
process.exit(bad ? 1 : 0);
