// js/util.js: the page's copies of server rules and the words it builds from a title's data.
import assert from "node:assert/strict";
import fs from "node:fs";
import { test } from "node:test";
import { dashboard, meta } from "./page-stub.mjs";

const table = JSON.parse(fs.readFileSync(new URL("../../data/aired_rule_cases.json", import.meta.url), "utf8"));
meta["penguwatch-timezone"] = "America/New_York";
const people = (...names) => JSON.stringify(names.map((name, i) => ({ id: `person${i + 1}`, name })));
let copy = 0;
const household = async (...names) => { meta["penguwatch-household"] = people(...names); return dashboard("js/util.js", `copy=${++copy}`); };

// tests/data/aired_rule_cases.json is run against the server's rule too (tests/test_aired_rule_cases.py; docs/ui.md,
// "Client copies of server rules")
test("hasAired agrees with the server's rule on the shared table of cases", async () => {
  const { hasAired, householdDay } = await household("Me", "Partner");
  const now = new Date(table.now);
  assert.equal(householdDay(now), table.today);
  assert.ok(table.cases.length > 5);
  for (const c of table.cases) assert.equal(hasAired(c.air_at, c.air_date, now), c.aired, c.name);
});

test("who wants a title: one name, Both or Everyone for all, the names, or the first and a count when they do not fit", async () => {
  const two = await household("Me", "Partner");
  assert.deepEqual([["person1"], ["person2"], ["person2", "person1"], []].map((ids) => two.householdText(ids)), ["Me", "Partner", "Both", "Me"]);
  assert.deepEqual([two.sharedLabel(), two.householdShared], ["Both want", true]);
  const three = await household("Me", "Partner", "Sam");
  assert.deepEqual([three.householdText(["person3", "person1"]), three.householdText(["person1", "person2", "person3"]), three.householdText(["gone", "person3"])], ["Me, Sam", "Everyone", "Sam"]);
  assert.equal(three.householdText(["person1", "person2"], 5), "Me +1");
  assert.equal(three.sharedLabel(), "Shared");
  const one = await household("Me");
  assert.equal(one.householdShared, false);
});

test("a person's name is shown as text, never as markup", async () => {
  const { whoToggles } = await household("<b>Me</b>", "Partner");
  const html = whoToggles(["person1"]);
  assert.ok(!html.includes("<b>Me") && html.includes("&lt;b&gt;Me"));
  assert.equal((html.match(/ checked/g) ?? []).length, 1);
});
