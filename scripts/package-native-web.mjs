import { cpSync, existsSync, readdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { execFileSync } from "node:child_process";
import { createRequire } from "node:module";
import path from "node:path";

const sha = process.argv[2];
if (!/^[a-f0-9]{40}$/.test(sha ?? "")) throw new Error("Pass the tested commit SHA.");
const standalone = path.resolve(".next/standalone");
if (!existsSync(path.join(standalone, "server.js"))) throw new Error("Build the standalone frontend first.");
//drop offline reports from frontend traces
for (const name of ["docs/reports", "runtime", "output", ".local-build", ".browser-build", ".playwright-cli", ".playwright-mcp"]) {
  rmSync(path.join(standalone, name), { recursive: true, force: true });
}
//drop unused sharp fallbacks for upload limit
if (process.platform === "linux" && process.report.getReport().header.glibcVersionRuntime) {
  const directory = path.join(standalone, "node_modules", "@img");
  const keep = new Set([`sharp-linux-${process.arch}`, `sharp-libvips-linux-${process.arch}`]);
  if (existsSync(directory)) for (const name of readdirSync(directory)) {
    if (name.startsWith("sharp-") && !keep.has(name)) rmSync(path.join(directory, name), { recursive: true });
  }
}
//check sharp still loads after pruning
const sharp = createRequire(path.join(standalone, "server.js"))("sharp");
await sharp({ create: { width: 1, height: 1, channels: 3, background: "#ffffff" } }).png().toBuffer();
cpSync("public", path.join(standalone, "public"), { recursive: true });
cpSync(".next/static", path.join(standalone, ".next/static"), { recursive: true });
//socket activation keeps port open across restarts
const server = path.join(standalone, "server.js"), prelude = readFileSync(path.resolve("scripts/socket-prelude.cjs"), "utf8");
if (!readFileSync(server, "utf8").includes("LISTEN_FDS")) writeFileSync(server, prelude + readFileSync(server, "utf8"));
writeFileSync(path.join(standalone, "release.json"), JSON.stringify({ sha, platform: process.platform, arch: process.arch }));
//dereference links since receiver rejects them
execFileSync("tar", ["--hard-dereference", "-chzf", "native-web.tar.gz", "-C", standalone, "."]);
