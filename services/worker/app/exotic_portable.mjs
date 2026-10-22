import { readFile, writeFile } from "node:fs/promises";
import { loadRuntime } from "./exotic_runtime.mjs";

try {
const [runtime, cache, input, output] = process.argv.slice(2);
const { python } = await loadRuntime(runtime, cache);
python.globals.set("_fit_request", await readFile(input, "utf8"));
const result = python.runPython(`
import sys
sys.path.insert(0, '/science')
from browser_support import initialize
initialize()
from app.exotic_portable import execute_request
execute_request(_fit_request)
`);
await writeFile(output, result);
} catch (error) {
  process.stderr.write(String(error.stack ?? error) + "\n");
  process.exitCode = 1;
}
