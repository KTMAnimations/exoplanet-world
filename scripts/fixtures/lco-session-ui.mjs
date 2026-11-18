import { readFileSync } from "node:fs";
import vm from "node:vm";
import ts from "typescript";
import { lcoBandLabel, lcoSessions } from "../../src/lib/lco-sessions.ts";

// Render the disclosure inside the existing lightweight component harnesses.
const component = {};
export const archiveJsx = (type, props) => type === component.LcoSessionList ? type(props) : { type, props };
const source = readFileSync(new URL("../../src/components/lco-session-list.tsx", import.meta.url), "utf8");
vm.runInNewContext(ts.transpileModule(source, { compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX } }).outputText,
  { exports: component, require: () => ({ jsx: archiveJsx, jsxs: archiveJsx }) });
export const lcoSessionMocks = { "@/lib/lco-sessions": { lcoBandLabel, lcoSessions }, "./lco-session-list": component };
