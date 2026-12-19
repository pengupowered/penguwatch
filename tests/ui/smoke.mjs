// Browser smoke test of the dashboard: the runner. Usage: node smoke.mjs BASE_URL OUT_DIR VARIANT [SHARD]
// SHARD "i/n" (1 based) runs only the i-th of n slices of the step files, so the long `demo` variant can run as several
// apps and browsers side by side (test_ui_smoke.py); the slices are balanced by the seconds in SHARD_WEIGHT below.
// (PGBROWSER = dir with node_modules/puppeteer-core; variants: demo, looks, token, ..., see test_ui_smoke.py)
// Supported way to run it: scripts/test-ui.sh (locked-down container, see Dockerfile.ui); the image sets PGBROWSER,
// PUPPETEER_EXECUTABLE_PATH (Debian's chromium) and PENGUWATCH_BROWSER_ARGS. Alternative: an installed Chrome named by
// PUPPETEER_EXECUTABLE_PATH, with puppeteer-core installed from tests/ui/runner/package-lock.json into $PGBROWSER.
// It is launched with puppeteer's default arguments plus the space separated PENGUWATCH_BROWSER_ARGS (in the container:
// --no-sandbox).
//
// This file says what only PenguWatch knows; kit/runner.mjs finds the step files (steps/*.mjs, see docs/development.md), checks
// them and runs the steps of this variant. The steps drive the page the way a person does (tabs, buttons, dialogs).
import fs from "node:fs";
import path from "node:path";
import { run } from "./kit/runner.mjs";
import { createContext } from "./lib.mjs";

// Seconds each step file takes in the `demo` variant (measured; the run prints them as fileMs), only to balance the slices.
const SHARD_WEIGHT = { "core.mjs": 20.5, "watchlist.mjs": 14, "settings.mjs": 12, "system.mjs": 6, "upnext.mjs": 4, "history.mjs": 2.5, "add-title.mjs": 2.5,
  "services.mjs": 1.5, "discover.mjs": 1.5, "insights.mjs": 1, "optimizer.mjs": 1, "ratings.mjs": 1, "calendar.mjs": 1, "decide.mjs": 1, "details.mjs": 1 };
// PENGUWATCH_SMOKE_THROTTLE=<n>: Chromium runs n times slower (CDP CPU throttling), to reproduce what a loaded machine does.
const throttle = Number(process.env.PENGUWATCH_SMOKE_THROTTLE ?? 1);

await run({
  here: import.meta.dirname, createContext, defaultVariant: "demo", weights: () => SHARD_WEIGHT,
  dialogs: fs.readdirSync(path.join(import.meta.dirname, "../../src/penguwatch/web/static/dialogs")),
  // PENGUWATCH_BROWSER=firefox: one pass in Firefox (WebDriver BiDi), only these step files (docs/development.md). A step that
  // needs a Chromium-only API says so with the option `chromiumOnly: "<reason>"`; Firefox skips it and prints the reason.
  firefoxFiles: ["core.mjs"],
  // PENGUWATCH_SMOKE_ONLY=<text>: only the steps whose label ("<subject>: <name>") contains the text (to repeat one step).
  only: process.env.PENGUWATCH_SMOKE_ONLY,
  ready: async ({ firefox, page, pageReady, signInWithToken, variant }) => {
    if (variant === "token") await signInWithToken(); // the app has an access token: its sign-in page comes first
    await pageReady();
    if (throttle > 1 && !firefox) await (await page.createCDPSession()).send("Emulation.setCPUThrottlingRate", { rate: throttle });
  },
});
