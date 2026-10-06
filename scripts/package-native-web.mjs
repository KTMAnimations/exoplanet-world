import { cpSync, existsSync, writeFileSync } from "node:fs";
import { execFileSync } from "node:child_process";
import path from "node:path";

const sha = process.argv[2];
if (!/^[a-f0-9]{40}$/.test(sha ?? "")) throw new Error("Pass the tested commit SHA.");
const standalone = path.resolve(".next/standalone");
if (!existsSync(path.join(standalone, "server.js"))) throw new Error("Build the standalone frontend first.");
cpSync("public", path.join(standalone, "public"), { recursive: true });
cpSync(".next/static", path.join(standalone, ".next/static"), { recursive: true });
writeFileSync(path.join(standalone, "release.json"), JSON.stringify({ sha, platform: process.platform, arch: process.arch }));
// Dereference Next's package links; the receiver deliberately rejects archive links.
execFileSync("tar", ["--hard-dereference", "-chzf", "native-web.tar.gz", "-C", standalone, "."]);
