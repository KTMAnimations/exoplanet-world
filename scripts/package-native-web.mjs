import { cpSync, existsSync, readFileSync, readdirSync, rmSync, statSync, writeFileSync } from "node:fs";
import { execFileSync } from "node:child_process";
import { createRequire } from "node:module";
import path from "node:path";

const sha = process.argv[2];
if (!/^[a-f0-9]{40}$/.test(sha ?? "")) throw new Error("Pass the tested commit SHA.");
const standalone = path.resolve(".next/standalone");
if (!existsSync(path.join(standalone, "server.js"))) throw new Error("Build the standalone frontend first.");
// Broad file traces can copy offline benchmark evidence into the frontend.
// These reports are not runtime inputs and remain available in the repository.
for (const name of ["docs/reports", "runtime", "output", ".local-build", ".browser-build", ".playwright-cli", ".playwright-mcp"]) {
  rmSync(path.join(standalone, name), { recursive: true, force: true });
}
// JavaScript source maps support development/debugging, not execution. Keep the
// executable modules and all public scientific assets, while omitting these
// redundant maps from the bounded production archive. Original sources remain
// in the committed repository. Do not traverse package-directory symlinks.
let mapCount = 0, mapBytes = 0;
function removeDebugMaps(directory) {
  if (!existsSync(directory)) return;
  for (const entry of readdirSync(directory, { withFileTypes: true })) {
    const file = path.join(directory, entry.name);
    if (entry.isDirectory()) removeDebugMaps(file);
    else if (entry.isFile() && entry.name.endsWith(".map")) {
      let map;
      try { map = JSON.parse(readFileSync(file, "utf8")); } catch { continue; }
      if (map.version !== 3 || !Array.isArray(map.sources) || typeof map.mappings !== "string") continue;
      mapBytes += statSync(file).size; mapCount++; rmSync(file);
    }
  }
}
for (const directory of ["node_modules", ".next/server"]) removeDebugMaps(path.join(standalone, directory));
console.error(`Omitted ${mapCount} JavaScript debug maps (${mapBytes.toLocaleString()} bytes) from the frontend package`);
// Next's trace includes Sharp's optional musl and WASM fallbacks even on our
// native glibc host. Keep the runtime matching the CI/production architecture;
// those unused alternatives otherwise exceed the reviewed release upload limit
// once the browser science libraries are included.
if (process.platform === "linux" && process.report.getReport().header.glibcVersionRuntime) {
  const directory = path.join(standalone, "node_modules", "@img");
  const keep = new Set([`sharp-linux-${process.arch}`, `sharp-libvips-linux-${process.arch}`]);
  if (existsSync(directory)) for (const name of readdirSync(directory)) {
    if (name.startsWith("sharp-") && !keep.has(name)) rmSync(path.join(directory, name), { recursive: true });
  }
}
// Exercise the packaged native dependency after pruning, using its own resolver.
const sharp = createRequire(path.join(standalone, "server.js"))("sharp");
await sharp({ create: { width: 1, height: 1, channels: 3, background: "#ffffff" } }).png().toBuffer();
cpSync("public", path.join(standalone, "public"), { recursive: true });
cpSync(".next/static", path.join(standalone, ".next/static"), { recursive: true });
writeFileSync(path.join(standalone, "release.json"), JSON.stringify({ sha, platform: process.platform, arch: process.arch }));
// Dereference Next's package links; the receiver deliberately rejects archive links.
execFileSync("tar", ["--hard-dereference", "-chzf", "native-web.tar.gz", "-C", standalone, "."]);
