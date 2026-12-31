import assert from "node:assert/strict";
import test from "node:test";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import * as client from "../../lib/roman-client.ts";
import { component } from "./render-test.mjs";

const watch = {
  status_only: true, state: "waiting", revision: 0, counts: { exposures: 0, searched: 0 },
  total_results: 0, next_check: "2026-12-31T19:46:00Z",
};
const run = {
  id: "run", name: "F146 survey", mode: "archive", data_kind: "science", state: "complete",
  updated_at: "2026-12-31T19:45:00Z", counts: { searched: 100, signals: 7, reviewed: 2 },
};

function render({ runs = [], image = watch, path = [], mode = "", owner = "observer" } = {}) {
  const reads = new Map([["", { runs }], ["/watch?product=image&preview=1", image], ["/watch?product=catalog&preview=1", watch]]);
  const modules = {
    "@/lib/roman-client": client, "@/lib/api-response": {}, "@/lib/in-place-navigation": {},
    "@/components/transit-dashboard": { useDashboardAccount: () => ({ loading: false, owner }) },
    "next/navigation": { useRouter: () => ({}), useSearchParams: () => new URLSearchParams({ mode }) },
    "./result": {},
  };
  modules["./shared"] = {
    ...component("shared.tsx", modules), useRomanRead: path => ({ data: reads.get(path) }),
  };
  for (const name of ["access", "request", "runs", "release-watch"]) {
    modules["./" + name] = component(name + ".tsx", modules);
  }
  const { RomanWorkspace } = component("workspace.tsx", modules);
  return renderToStaticMarkup(createElement(RomanWorkspace, { path }));
}

test("Roman opens on the watch and links to outstanding reviews, negative results and test history", () => {
  const html = render({ runs: [
    run, { ...run, id: "quiet", counts: { searched: 10, signals: 0, reviewed: 0 } },
    { ...run, id: "demo", name: "Injected star", data_kind: "synthetic", mode: "demo" },
  ] });
  assert.ok(html.indexOf("Program 1420 watch") < html.indexOf("My searches"));
  assert.doesNotMatch(html, /Start search|Check availability/);
  assert.match(html, /href="\/roman\/run\?filter=unreviewed"/);
  assert.match(html, /aria-label="Review 5 unreviewed signals in F146 survey"/);
  assert.match(html, /href="\/roman\/quiet\?filter=all"/);
  assert.match(html, /<details><summary>Test tools.*Injected star.*<\/details>/);
  assert.match(html, /19:46:00 UTC/);
  assert.doesNotMatch(html, /file=zip|file=plot/);
});

test("the shared watch links to the signal revision without requiring personal history", () => {
  const html = render({ runs: [run], owner: null, image: {
    state: "waiting", revision: 4, counts: { exposures: 31, searched: 50 }, total_results: 3,
    results: [{ id: "a1", source_id: "WFI06-12", disposition: "rising", kind: "short_lens", snr: 18 }],
  } });
  assert.match(html, /Rising event/);
  assert.match(html, /product=image&amp;revision=4&amp;result=a1&amp;file=plot/);
  assert.match(html, /product=image&amp;revision=4&amp;result=a1&amp;file=zip/);
  assert.match(html, /Sign in to view your searches/);
  assert.doesNotMatch(html, /F146 survey/);
});

test("new searches start on program 1420 images and expose only the two observational inputs", () => {
  const html = render({ path: ["new"] });
  assert.equal(html.match(/type="radio"/g).length, 2);
  assert.match(html, /value="1420" selected=""/);
  assert.match(html, /value="image" selected=""/);
  assert.match(html, /1054 · Commissioning field 3/);
  assert.match(html, /Upload light curves/);
  assert.doesNotMatch(html, /Random seed|Run tests/);
  for (const mode of ["demo", "benchmark"]) {
    const tool = render({ path: ["new"], mode });
    assert.match(tool, /Random seed/);
    assert.doesNotMatch(tool, /WFI archive|Check availability/);
  }
});
