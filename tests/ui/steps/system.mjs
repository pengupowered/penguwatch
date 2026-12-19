// System: sync health, latency and upstream calls of the app under test.
export const subject = "panel:system";
export const variants = ["demo"];

export const steps = [
  ["System shows its cards and the facts of this run", async ({ eq, goTab, noOldLabels, ok, page, text, waitSome }) => {
    await goTab("system");
    await waitSome("#system-container .panel-t", 5);
    eq("cards", (await page.$$eval("#system-container .panel-t", (e) => e.map((x) => x.textContent))).join(" | "),
      "Sync history | API latency by route | Upstream services | Event webhooks | Endpoints for your tools");
    const body = await text("#system-container");
    ok("sync is not connected in the demo", /SIMKL sync\s*Not connected/.test(body.replace(/\s+/g, " ")));
    ok("the version is shown", /Version\s*\d+\.\d+\.\d+/.test(body.replace(/\s+/g, " ")));
    ok("it warns that there is no access token (demo variant)", /No access token set/.test(body));
    ok("charts are drawn", (await page.$$eval("#system-container svg", (e) => e.length)) >= 1);
    await noOldLabels();
  }],

  // The answers the app under test gives have no refused reply and a long enough token, so the page is shown a /api/system
  // that has both (the same shape the server sends: tests/test_reply_limits.py pins the real answer).
  ["replies over the limit get a card, a short access token a warning; both are gone when there is nothing to say", async ({ eq, goTab, noOldLabels, ok, page, text, until, waitSome }) => {
    await goTab("system");
    await waitSome("#system-container .panel-t", 5);
    await page.evaluate(() => {
      window.__fetch0 = window.fetch;
      window.fetch = async (url, opts) => {
        const res = await window.__fetch0(url, opts);
        if (!String(url).startsWith("/api/system")) return res;
        const d = await res.json();
        const now = Date.now() / 1000;
        d.security = { ...d.security, auth_required: true, short_token: true };
        d.too_large = [
          { at: now - 90, service: "SIMKL", group: "episodes", what: "episode list of tv title 5767", limit_bytes: 67108864,
            setting: "simkl.max_episode_list_reply_mb", setting_label: "Largest episode list reply", title: "Saturday Night Live", show_id: 4 },
          { at: now - 600, service: "TVmaze", group: "other", what: "GET /shows/9", limit_bytes: 16777216,
            setting: null, setting_label: null, title: null, show_id: null },
          { at: now - 7200, service: "SIMKL", group: "library", what: "library list of anime, status completed", limit_bytes: 134217728,
            setting: "simkl.max_library_reply_mb", setting_label: "Largest library list reply", title: null, show_id: null },
        ];
        return new Response(JSON.stringify(d), { status: 200, headers: { "Content-Type": "application/json" } });
      };
    });
    try {
      await goTab("settings");
      await goTab("system");  // activating the tab loads it again
      await until(() => /Replies over the limit/.test(document.getElementById("system-container").textContent));
      const body = (await text("#system-container")).replace(/\s+/g, " ");
      ok("the access token warning", /The access token is short\. Use 20 or more random characters/.test(body));
      ok("a card row names the call, the title, the limit and the setting", /SIMKL: episode list of tv title 5767 Saturday Night Live 64\.0 MB Raise Largest episode list reply in Settings \u2192 Advanced \u2192 SIMKL/.test(body));
      ok("a library list is named by its status and limit", /SIMKL: library list of anime, status completed — 128\.0 MB Raise Largest library list reply in Settings \u2192 Advanced \u2192 SIMKL/.test(body));
      ok("a fixed limit says there is no setting", /No setting: a fixed limit/.test(body));
      const heads = await page.$$eval("#system-container .panel-t", (e) => e.map((x) => x.textContent));
      eq("the card sits after the upstream services", heads.join(" | "),
        "Sync history | API latency by route | Upstream services | Replies over the limit | Event webhooks | Endpoints for your tools");
      const rows = await page.$$eval("#system-container .sys-card", (cards) => {
        const card = cards.find((c) => /Replies over the limit/.test(c.querySelector(".panel-t").textContent));
        return [...card.querySelectorAll("tbody tr")].map((r) => r.children[1].textContent);
      });
      eq("newest first", rows.join(" | "), "SIMKL: episode list of tv title 5767 | TVmaze: GET /shows/9 | SIMKL: library list of anime, status completed");
      eq("no sideways scroll", await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth), true);
      await noOldLabels();
    } finally {
      await page.evaluate(() => { window.fetch = window.__fetch0; });
    }
    await goTab("settings");
    await goTab("system");
    await until(() => !/Replies over the limit/.test(document.getElementById("system-container").textContent));
    ok("without refused replies the card and the warning are gone", !/The access token is short/.test(await text("#system-container")));
  }],

  ["Memory tile: usage against the container's cap, a bar that is amber from 75 % and red from 90 %, 'no cap' without one, at 1440 and 390 px", async ({ eq, goTab, layoutSettled, ok, page, phone, sticksOut, until }) => {
    // the real answer first: what the server says is what the tile shows
    const real = await page.evaluate(async () => (await (await fetch("/api/system")).json()).memory);
    ok(`the API has memory (${JSON.stringify(real)})`, real && typeof real.used_bytes === "number" && ["cgroup", "process"].includes(real.source));
    // later answers carry the memory this step chooses (the page asks fetch, so one wrapper is enough)
    const install = () => page.evaluate(() => {   // again after a reload (the phone switch reloads the page)
      window.__mem = null;
      const fetch0 = window.fetch;
      window.fetch = async (...a) => {
        const res = await fetch0(...a);
        const url = String(a[0] && a[0].url ? a[0].url : a[0]);
        if (!window.__mem || !/\/api\/system(\?|$)/.test(url)) return res;
        const body = await res.json();
        body.memory = window.__mem;
        return new Response(JSON.stringify(body), { status: res.status, headers: { "Content-Type": "application/json" } });
      };
    });
    const tile = () => page.evaluate(() => {
      const t = [...document.querySelectorAll("#system-container .tile")].find((x) => x.querySelector(".lbl")?.textContent === "Memory");
      return { val: t.querySelector(".val").textContent.trim(), sub: t.querySelector(".sub").textContent.trim(), level: t.querySelector(".mem-note")?.dataset.level ?? null,
        width: t.querySelector(".bar-fill")?.style.width ?? null, cls: t.querySelector(".bar-fill")?.className ?? null };
    });
    const show = async (mem) => {
      await page.evaluate((m) => { window.__mem = m; }, mem);
      await goTab("history");
      await goTab("system");
      await until(() => document.querySelector("#system-container .tile"));
      await layoutSettled();
      return tile();
    };
    const GB = 1024 ** 3, MB = 1024 ** 2;
    const check = async (where) => {
      await install();
      const ok1 = await show({ used_bytes: 93 * MB, limit_bytes: 1.5 * GB, peak_bytes: 107 * MB, source: "cgroup" });
      eq(`${where}: value`, ok1.val, "93.0 MB of 1.5 GB");
      eq(`${where}: the words`, ok1.sub, "6% of the container's cap · peak 107.0 MB");
      eq(`${where}: calm below 75 %`, `${ok1.level}|${ok1.width}|${ok1.cls}`, "|6%|bar-fill ");
      const amber = await show({ used_bytes: 1.2 * GB, limit_bytes: 1.5 * GB, peak_bytes: 1.3 * GB, source: "cgroup" });
      eq(`${where}: amber from 75 %`, `${amber.level}|${amber.width}|${amber.sub}`, "warn|80%|80% of the container's cap · peak 1.3 GB · close to the cap");
      ok(`${where}: the bar's class is warn`, / warn$/.test(amber.cls));
      const red = await show({ used_bytes: 1.4 * GB, limit_bytes: 1.5 * GB, peak_bytes: 1.4 * GB, source: "cgroup" });
      eq(`${where}: red from 90 %`, `${red.level}|${red.width}|${red.sub}`, "crit|93%|93% of the container's cap · peak 1.4 GB · very close to the cap");
      ok(`${where}: the bar's class is crit`, / crit$/.test(red.cls));
      const edge = await show({ used_bytes: 0.75 * 1.5 * GB, limit_bytes: 1.5 * GB, peak_bytes: null, source: "cgroup" });
      eq(`${where}: exactly 75 % is amber`, edge.level, "warn");
      const none = await show({ used_bytes: 93 * MB, limit_bytes: null, peak_bytes: 107 * MB, source: "cgroup" });
      eq(`${where}: no cap says so, with today's value and no bar`, `${none.val}|${none.sub}|${none.width}`, "93.0 MB|no cap · peak 107.0 MB|null");
      const proc = await show({ used_bytes: 93 * MB, limit_bytes: null, peak_bytes: null, source: "process" });
      eq(`${where}: outside a container`, `${proc.val}|${proc.sub}`, "93.0 MB|no cap");
    };
    const fits = async (where) => eq(`${where}: sticks out`, (await sticksOut()).join(" | "), "");
    await goTab("system");
    await check("1440 px");
    await fits("1440 px");
    await phone(async () => { // the longest words, at the narrowest
      await install();
      ok("390 px: the words", /very close to the cap/.test((await show({ used_bytes: 1.4 * GB, limit_bytes: 1.5 * GB, peak_bytes: 1.4 * GB, source: "cgroup" })).sub));
      await fits("390 px");
    });
    await page.evaluate(() => { window.__mem = null; });
    await goTab("history");
    await goTab("system");
    const live = await tile();
    ok(`the real answer shows (${live.val}; ${live.sub})`, real.limit_bytes ? /^[\d.]+ \w+ of [\d.]+ \w+$/.test(live.val) : live.sub.startsWith("no cap"));
  }],
];
