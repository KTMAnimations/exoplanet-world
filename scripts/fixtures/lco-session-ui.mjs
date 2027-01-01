import { readFileSync } from "node:fs";
import vm from "node:vm";
import ts from "typescript";
import { lcoBandLabel, lcoSessions } from "../../src/lib/lco-sessions.ts";
import { autoOutcome } from "../../src/lib/auto-outcome.ts";

//expand shared stateless controls in harnesses
const components = new Set();
export const archiveJsx = (type, props) => components.has(type) ? type(props) : { type, props };
function renderModule(name) {
  const source = readFileSync(new URL(`../../src/components/${name}.tsx`, import.meta.url), "utf8");
  const exports = {};
  const jsx = { jsx: archiveJsx, jsxs: archiveJsx };
  vm.runInNewContext(ts.transpileModule(source, { compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX } }).outputText,
    { exports, require: id => id === "react/jsx-runtime" ? jsx : id === "@/lib/auto-outcome" ? { autoOutcome } : {} });
  return exports;
}
const sessions = renderModule("lco-session-list");
const frames = renderModule("archive-frame-filter");
const search = renderModule("archive-search-field");
const picks = renderModule("auto-picks");
for (const view of [sessions.LcoSessionList, frames.ArchiveFrameFilter, search.ArchiveSearchField, picks.AutoPickNote]) components.add(view);
export const lcoSessionMocks = {
  "@/lib/activity-client": { track: () => {} },
  "@/lib/lco-sessions": { lcoBandLabel, lcoSessions },
  "./lco-session-list": sessions, "./archive-frame-filter": frames, "./archive-search-field": search, "./auto-picks": picks,
};
