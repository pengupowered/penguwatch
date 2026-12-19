// Library (panel id "watchlist"): poster cards of the demo library with the household filter, chips and sort options.
export const subject = "panel:watchlist";
export const variants = ["demo"];

export const steps = [
  ["Library shows the demo titles as cards with a household chip each", async ({ eq, goTab, noOldLabels, ok, page, text, waitSome }) => {
    await goTab("library");
    await waitSome(".show-card", 5);
    const cards = await page.$$eval(".show-card", (els) => els.length);
    eq("the count line matches the cards", (await text("#library-count")).trim(), `${cards} titles`);
    eq("a household chip on every card", await page.$$eval('.show-card [data-field="household"]', (els) => els.length), cards);
    ok("a card has a title that opens the details", (await page.$$eval(".show-card .show-title[data-call=openShow]", (els) => els.length)) === cards);
    eq("the default filter is Watching", await page.$eval(".status-filters .filter-tab.active", (e) => e.dataset.status), "watching");
    await noOldLabels();
  }],

  ["the household filter has its options; the chip editor offers a toggle per person", async ({ eq, click, libraryIdle, page, until }) => {
    eq("household filter options", (await page.$$eval("#filter-household-select option", (o) => o.map((x) => x.textContent))).join(" | "), "Anyone | Me only | Partner only | Both want");
    await libraryIdle(); // no fetch left to redraw the cards under the editor
    await click('.show-card [data-field="household"]');
    await until(() => document.querySelector(".who-editor .who-toggle"));
    eq("chip editor toggles", (await page.$$eval(".who-editor .who-toggle", (o) => o.map((x) => x.textContent.trim()))).join(" | "), "Me | Partner");
    await page.keyboard.press("Escape"); // closes without saving
    await until(() => !document.querySelector(".who-editor"));
  }],

  ["the sort options include the custom rating sources; Title (A-Z) orders the cards", async ({ eq, ok, page, until }) => {
    const options = await page.$$eval("#sort-by-select option", (o) => o.map((x) => x.textContent));
    for (const want of ["Priority & Rating", "Title (A-Z)", "Next Air Date", "Recently Watched", "Your Rating", "Likely interest", "Highest Critics' circle", "Highest Weekend club"]) {
      ok(`sort option "${want}" (have: ${options.join(" | ")})`, options.includes(want));
    }
    await page.select("#sort-by-select", "title");
    // the title is the heading's own text (its icon and year are other nodes)
    const titles = () => page.$$eval(".show-card .show-title", (els) => els.map((e) => [...e.childNodes].filter((n) => n.nodeType === 3).map((n) => n.textContent).join("").trim()));
    await until(() => document.querySelector(".show-card .show-title")?.textContent.includes("Brass Meridian"));
    const got = await titles();
    eq("A-Z", got.join("|"), [...got].sort((a, b) => a.localeCompare(b)).join("|"));
  }],

  ["the status tabs and the search box narrow the cards", async ({ click, eq, libraryIdle, ok, page, until, waitSome }) => {
    const watching = await page.$$eval(".show-card", (els) => els.length);
    await click('.status-filters [data-status=""]');
    await waitSome(".show-card", watching + 1);
    const all = await page.$$eval(".show-card", (els) => els.length);
    ok(`All shows more than Watching (${all} > ${watching})`, all > watching);
    await page.type("#watchlist-search", "Harbor");
    await libraryIdle();
    await until(() => document.querySelectorAll(".show-card").length === 1);
    eq("the search finds the one title", await page.$eval(".show-card .show-title", (e) => e.textContent.includes("The Quiet Harbor")), true);
  }],
  ["the search box finds a title by its initials (tqh: The Quiet Harbor), whole initials only (tq finds nothing), at 1440 and 390 px", async ({ settled, click, eq, layoutSettled, libraryIdle, page, phone, setSearch, until }) => {
    const searchFor = async (text) => {
      await setSearch("");
      await click('.status-filters [data-status=""]');
      await until(() => document.querySelectorAll(".show-card").length > 1);
      await page.type("#watchlist-search", text);
      await libraryIdle();
    };
    const check = async (what) => {
      await searchFor("tqh");
      await until(() => document.querySelectorAll(".show-card").length === 1);
      eq(`${what}: tqh finds the title`, await page.$eval(".show-card .show-title", (e) => e.textContent.includes("The Quiet Harbor")), true);
      await searchFor("tq");
      await until(() => document.querySelectorAll(".show-card").length === 0);
      eq(`${what}: tq finds no card`, await page.$$eval(".show-card", (e) => e.length), 0);
    };
    await check("1440 px");
    await phone(async () => {
      await layoutSettled();
      await settled();
      await check("390 px");
    });
    await setSearch("");
    await until(() => document.querySelectorAll(".show-card").length > 1);
  }],
  ["Library cards: the service chip on the poster shows its whole name beside three rating badges, at 1440 and 1280 px (default and video-store)", async ({ settled, DESKTOP, click, eq, layoutSettled, ok, page, pageReady, pickLook, setSearch, until, waitSome }) => {
    // every title of the demo, not just one: no search, the All tab
    await setSearch("");
    await click('.status-filters [data-status=""]');
    await waitSome(".show-card", 5);
    const measure = () => page.$$eval(".show-card", (cards) => cards.map((c) => {
      const chip = c.querySelector(".poster-top-badges .service-tag");
      const box = chip.getBoundingClientRect(), row = chip.parentElement.getBoundingClientRect();
      // cut: text wider than the chip (the ellipsis), or the chip past the poster's edge
      return { name: chip.textContent.trim(), cut: chip.scrollWidth > chip.clientWidth || box.right > row.right + 0.5 || box.width < 1, badges: c.querySelectorAll(".on-image-ratings .rating").length };
    }));
    for (const look of ["", "video-store"]) {
      await pickLook(look);
      for (const width of [1440, 1280]) {
        await page.setViewport({ width, height: 1000 });
        await pageReady();
        await layoutSettled();
        await settled();
        const cards = await measure();
        const what = `${look || "default"} at ${width}`;
        ok(`${what}: some card has three rating badges (${Math.max(...cards.map((c) => c.badges))} at most, ${cards.length} cards)`, cards.some((c) => c.badges >= 3));
        eq(`${what}: service chips cut short`, cards.filter((c) => c.cut).map((c) => c.name).join(" | "), "");
      }
    }
    await pickLook("");
    await page.setViewport(DESKTOP);
    await pageReady();
    await click('.status-filters [data-status="watching"]');
    await until(() => document.querySelector('.status-filters .filter-tab.active')?.dataset.status === "watching");
  }],

  ["titles not out yet: a Not out yet badge (with the date when known), muted ratings, a MAL label where the IMDb column holds MAL, and the IMDb sort puts them after the released titles (1440 and 390 px)", async ({ settled, click, eq, layoutSettled, ok, page, phone, setSearch, until, waitSome }) => {
    const setUp = async () => { // every title, by IMDb (the phone emulation reloads the page: do it again there)
      await setSearch("");
      await click('.status-filters [data-status=""]');
      await waitSome(".show-card", 10);
      const sorted = page.waitForResponse((r) => r.url().includes("sort_by=imdb") && r.ok());
      await page.select("#sort-by-select", "imdb");
      await sorted;
      await settled(); // the cards are redrawn from the answer
      await until(() => document.querySelector(".show-card .badge.not-out"));
    };
    await setUp();
    const cards = () => page.$$eval(".show-card", (els) => els.map((c) => ({
      title: [...c.querySelector(".show-title").childNodes].filter((n) => n.nodeType === 3).map((n) => n.textContent).join("").trim(),
      notOut: c.querySelector(".badge.not-out")?.textContent.trim() || null,
      mutedRatings: c.querySelectorAll(".on-image-ratings .rating-unreleased").length,
      ratings: c.querySelectorAll(".on-image-ratings .rating").length,
      labels: [...c.querySelectorAll(".on-image-ratings .rating b")].map((b) => b.textContent.trim()),
    })));
    const check = async (what) => {
      const list = await cards();
      const flags = list.map((c) => c.notOut !== null);
      const first = flags.indexOf(true);
      ok(`${what}: the demo has titles that are not out (${flags.filter(Boolean).length})`, flags.filter(Boolean).length >= 2);
      ok(`${what}: after the first title that is not out no released title follows (${list.map((c) => `${c.title}${c.notOut ? "*" : ""}`).join(", ")})`, first > 0 && flags.slice(first).every(Boolean));
      const signal = list.find((c) => c.title === "Midnight Signal"), film = list.find((c) => c.title === "Hollow Pines: The Film");
      ok(`${what}: a dated title says when ("${signal?.notOut}")`, /^Out \d{1,2} [A-Z][a-z]{2} \d{4}$/.test(signal?.notOut || ""));
      eq(`${what}: an undated title says Not out yet`, film?.notOut, "Not out yet");
      eq(`${what}: ratings stay on a title not out, set apart`, [signal.ratings > 0, signal.mutedRatings === signal.ratings].join(), "true,true");
      const ramen = list.find((c) => c.title === "Starlit Ramen");
      ok(`${what}: an anime whose IMDb column holds MyAnimeList says MAL (${ramen?.labels})`, ramen.labels.includes("MAL") && !ramen.labels.includes("IMDb"));
      ok(`${what}: released titles have no muted rating`, list.filter((c) => !c.notOut).every((c) => c.mutedRatings === 0));
    };
    await check("1440 px");
    await phone(async () => {
      await setUp();
      await layoutSettled();
      await settled();
      await check("390 px");
    });
    await page.select("#sort-by-select", "priority");
    await click('.status-filters [data-status="watching"]');
    await until(() => document.querySelector('.status-filters .filter-tab.active')?.dataset.status === "watching");
  }],

  // `household` variant (test_ui_smoke.py): the demo library with three people (scripts/demo_library.py --people 3)
  ["Library: 'Hide not out yet' leaves out the titles not out, the chips say 'shown of total', an all-hidden list says so, the choice is remembered per browser, at 1440 and 390 px", async ({ click, eq, goTab, layoutSettled, ok, page, pageReady, phone, setSearch, sticksOut, until, waitSome }) => {
    const PLAN = '.status-filters .filter-tab[data-status="plantowatch"]';
    const titles = () => page.$$eval(".show-card .show-title", (els) => els.map((e) => [...e.childNodes].filter((n) => n.nodeType === 3).map((n) => n.textContent).join("").trim()));
    const chip = () => page.$eval(PLAN, (b) => (b.querySelector(".tab-n")?.textContent ?? "").trim());
    const settled = (n) => until((k) => document.querySelectorAll(".show-card").length === k && !document.querySelector(".shows-grid .loading"), n);
    // earlier steps leave a search typed: clear it
    await goTab("library");
    await setSearch("");
    const check = async (where) => {
      await goTab("library");
      await waitSome(".show-card", 1);
      // the switch is remembered by the browser (the 390 px pass starts with it on): start from off
      if (await page.$eval("#filter-hide-unreleased", (c) => c.checked)) await click("#filter-hide-unreleased");
      await click(PLAN);
      await until(() => [...document.querySelectorAll(".show-card .show-title")].some((e) => e.textContent.includes("Midnight Signal")));   // Plan to Watch has been fetched
      const all = await titles();
      ok(`${where}: Plan to Watch has the two titles not out (${all.length} titles)`, all.includes("Midnight Signal") && all.some((t) => t.startsWith("Hollow Pines: The Film")));
      eq(`${where}: no chip counts while nothing is hidden`, await page.$$eval(".tab-n", (e) => e.length), 0);
      await page.evaluate(() => document.getElementById("filter-hide-unreleased").click());
      await settled(all.length - 2);
      const shown = await titles();
      ok(`${where}: both titles not out are gone, the others stay`, !shown.includes("Midnight Signal") && !shown.some((t) => t.startsWith("Hollow Pines: The Film")) && shown.length === all.length - 2);
      eq(`${where}: the chip says shown of total`, await chip(), `${all.length - 2} of ${all.length}`);
      eq(`${where}: the count line`, (await page.$eval("#library-count", (e) => e.textContent)).trim(), `${all.length - 2} titles`);
      eq(`${where}: a status with nothing hidden has no count`, await page.$$eval('.filter-tab[data-status="completed"] .tab-n', (e) => e.length), 0);
      eq(`${where}: sticks out`, (await sticksOut()).join(" | "), "");
      // everything of a service is not out: the list says so
      const netflix = await page.$$eval("#filter-service-select option", (o) => (o.find((x) => /^Netflix/.test(x.textContent)) || {}).value || "");
      ok(`${where}: the demo has a Netflix service`, !!netflix);
      await page.select("#filter-service-select", netflix);
      await until(() => document.querySelector(".shows-grid .empty"));
      eq(`${where}: empty state`, (await page.$eval(".shows-grid .empty b", (e) => e.textContent)).trim(), "The only title here is not out yet");
      await page.select("#filter-service-select", "");
      await settled(all.length - 2);
    };
    await check("1440 px");
    // remembered: a reload keeps the switch on, and the chip still counts
    await page.reload();
    await pageReady();
    await goTab("library");
    await waitSome(".show-card", 1);
    ok("the switch is still on after a reload", await page.$eval("#filter-hide-unreleased", (c) => c.checked));
    await click(PLAN);
    await until((p) => document.querySelector(`${p} .tab-n`), PLAN);
    await phone(async () => { await layoutSettled(); await check("390 px"); });
    // back to the default for the steps that follow
    await goTab("library");
    await page.evaluate(() => document.getElementById("filter-hide-unreleased").click());
    await until(() => !document.querySelector(".tab-n"));
    await click('.status-filters .filter-tab[data-status="watching"]');
    await until(() => document.querySelector('.status-filters .filter-tab[data-status="watching"]').classList.contains("active"));
  }],

  ["three people: the Audience filter has each person and Shared; the cards name one person, two, or Everyone", async ({ click, eq, goTab, ok, page, until, waitSome }) => {
    await goTab("library");
    await click('.status-filters [data-status=""]');
    await waitSome(".show-card", 10);
    eq("household filter options", (await page.$$eval("#filter-household-select option", (o) => o.map((x) => x.textContent))).join(" | "), "Anyone | Me only | Partner only | Sam only | Shared");
    const chips = async () => page.$$eval(".show-card .who-chip", (els) => els.map((e) => e.textContent.trim()));
    const all = await chips();
    for (const form of ["Me", "Partner", "Sam", "Everyone", "Me, Sam", "Partner, Sam", "Me, Partner"]) ok(`a card reads "${form}"`, all.includes(form));
    await page.select("#filter-household-select", "person3");
    await until(() => [...document.querySelectorAll(".show-card .who-chip")].every((c) => c.textContent.trim() === "Sam") && document.querySelectorAll(".show-card").length > 0);
    eq("Sam only: every card is Sam's alone", [...new Set(await chips())].join(), "Sam");
    await page.select("#filter-household-select", "shared");
    await until(() => [...document.querySelectorAll(".show-card .who-chip")].every((c) => /, |Everyone/.test(c.textContent)));
    ok("Shared: every card names two people or Everyone", (await chips()).every((c) => c === "Everyone" || c.includes(", ")));
    await page.select("#filter-household-select", "");
    await waitSome(".show-card", all.length);
  }, { variants: ["household"] }],

  ["three people: a card's who editor has a toggle each, keeps one ticked, and saves the set when done", async ({ click, eq, ok, libraryIdle, page, until }) => {
    await page.type("#watchlist-search", "Signal Lost");
    await libraryIdle();
    await until(() => document.querySelectorAll(".show-card").length === 1);
    await click('.show-card [data-field="household"]');
    await until(() => document.querySelector(".who-editor .who-toggle"));
    eq("toggles, Me ticked", (await page.$$eval(".who-editor .who-toggle", (o) => o.map((x) => `${x.textContent.trim()}${x.querySelector("input").checked ? "*" : ""}`))).join(" | "), "Me* | Partner | Sam");
    await page.click(".who-editor .who-toggle:nth-child(1) input");
    ok("the last ticked person stays ticked", await page.$eval(".who-editor .who-toggle:nth-child(1) input", (i) => i.checked));
    await page.click(".who-editor .who-toggle:nth-child(3) input");
    await click(".who-editor .who-done");
    await until(() => document.querySelector(".show-card .who-chip")?.textContent.trim() === "Me, Sam");
    const saved = await page.evaluate(async () => (await (await fetch("/api/shows?search=Signal%20Lost")).json())[0].household);
    eq("saved as one change", saved.join(), "person1,person3");
    await click('.show-card [data-field="household"]');
    await until(() => document.querySelector(".who-editor .who-toggle"));
    await page.click(".who-editor .who-toggle:nth-child(3) input");
    await click(".who-editor .who-done");
    await until(() => document.querySelector(".show-card .who-chip")?.textContent.trim() === "Me");
  }, { variants: ["household"] }],

  // The search box applies 300 ms after the last keystroke; with text the list already reflects it does nothing, so an
  // open card editor is not thrown away by a redraw. (The wait is for something that must NOT happen: no event to wait on.)
  ["an unchanged search does not redraw the list: a card's open editor stays", async ({ click, goTab, ok, page, setSearch, sleep, until, waitSome }) => {
    await goTab("library");
    await setSearch("");
    await waitSome(".show-card", 1);
    await click('.show-card [data-field="status"]');
    await until(() => document.querySelector(".chip-editor"));
    const fetches = () => page.evaluate(() => performance.getEntriesByType("resource").filter((e) => e.name.includes("/api/shows?")).length);
    const before = await fetches();
    await page.$eval("#watchlist-search", (i) => i.dispatchEvent(new Event("input", { bubbles: true })));
    await sleep(500);
    ok("no list request after the unchanged search", (await fetches()) === before);
    ok("the editor is still open", await page.$eval(".chip-editor", (e) => e === document.activeElement));
    await page.$eval(".chip-editor", (e) => e.blur()); // it closes 200 ms after the blur
    await until(() => !document.querySelector(".chip-editor"));
  }],

  // Needs more than one page: 70 titles are added to the demo library (removed again at the end of the step)
  ["Library pages the list: 60 cards first, the next page as you scroll, counts from the server, and a change in the details removes the card and the list carries on in the same order", async ({ click, eq, goTab, libraryIdle, ok, page, setSearch, until, waitSome }) => {
    await page.evaluate(async () => {
      for (let i = 0; i < 70; i++) {
        const r = await fetch("/api/shows", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ title: `Paged ${String(i).padStart(2, "0")}`, status: "dropped", media_type: "show" }) });
        if (!r.ok) throw new Error(`add ${i}: ${r.status}`);
      }
    });
    await goTab("library");
    await setSearch("");
    await click('.status-filters [data-status="dropped"]');
    await until(() => document.querySelectorAll(".show-card").length === 60);
    const api = (q) => page.evaluate(async (q) => (await (await fetch(`/api/shows?${q}`)).json()).map((s) => s.id), q);
    const want = await api("view=card&status=dropped&sort_by=priority");
    const total = want.length;
    ok(`more than one page (${total})`, total > 60);
    eq("the count line is the whole list, not the first page", (await page.$eval("#library-count", (e) => e.textContent)).trim(), `${total} titles`);
    eq("the button counts what is left", (await page.$eval("#shows-sentinel button", (b) => b.textContent)).trim(), `Show more (${total - 60} left)`);
    const counts = await page.evaluate(async () => (await fetch("/api/shows/counts")).json());
    eq("the counts route agrees with the list", counts.dropped.total, total);
    const ids = () => page.$$eval(".show-card", (els) => els.map((e) => Number(e.dataset.showId)));
    const toEnd = async (n) => {
      await page.evaluate(() => window.scrollTo(0, document.documentElement.scrollHeight));
      await until((k) => document.querySelectorAll(".show-card").length >= k, n);
    };
    await toEnd(total);
    await until(() => !document.querySelector("#shows-sentinel"));
    eq("scrolling loaded every card, in the server's order", (await ids()).join(), want.join());
    // a change in the details dialog: the first card no longer matches (status), so it leaves; the rest keeps its order
    await page.evaluate(() => window.scrollTo(0, 0));
    await libraryIdle(); // nothing waiting to redraw the list (a re-draw would take the editor away)
    await click('.show-card [data-field="status"]');
    await until(() => document.querySelector(".chip-editor"));
    await page.select(".chip-editor", "completed");
    await until((k) => document.querySelectorAll(".show-card").length === k, total - 1);
    eq("the card left, the others stay in order", (await ids()).join(), want.slice(1).join());
    eq("the count line follows", (await page.$eval("#library-count", (e) => e.textContent)).trim(), `${total - 1} titles`);
    // back to a first page after a re-fetch, and the next page still starts where the first ended
    await click('.status-filters [data-status="completed"]');
    await click('.status-filters [data-status="dropped"]');
    await until(() => document.querySelectorAll(".show-card").length === 60);
    await toEnd(total - 1);
    eq("after a re-fetch the whole list is the same, with no card twice", (await ids()).join(), want.slice(1).join());
    // leave the demo library as it was for the steps of the other files
    await page.evaluate(async () => {
      const found = await (await fetch("/api/shows?search=Paged%20&view=card")).json();
      for (const s of found.filter((x) => x.title.startsWith("Paged "))) await fetch(`/api/shows/${s.id}?remove_from_library=false`, { method: "DELETE" });
    });
    await click('.status-filters [data-status="watching"]');
    await until(() => document.querySelector('.status-filters [data-status="watching"]').classList.contains("active"));
  }],
];
