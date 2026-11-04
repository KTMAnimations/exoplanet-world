import { build } from "esbuild";
import { cp, mkdir, readFile, rm, writeFile } from "node:fs/promises";
import { execFileSync } from "node:child_process";
import path from "node:path";

const root = process.cwd();
const staging = path.join(root, ".local-build", "exoplanet-world-local");
await rm(staging, { recursive: true, force: true });
await mkdir(path.join(staging, "local_runner", "static"), { recursive: true });
await build({
  entryPoints: ["services/local_runner/web.tsx"], bundle: true, minify: true,
  outfile: path.join(staging, "local_runner/static/workspace.js"), platform: "browser", target: ["es2022"],
  jsx: "automatic", alias: { "next/link": path.join(root, "services/local_runner/link-shim.tsx"),
    "next/image": path.join(root, "services/local_runner/image-shim.tsx") },
  define: { "process.env.NODE_ENV": '"production"' },
  legalComments: "eof",
});
await cp("services/worker/app", path.join(staging, "worker/app"), { recursive: true,
  filter: source => !source.includes("__pycache__") && !source.endsWith(".pyc") });
await cp("services/worker/requirements.txt", path.join(staging, "worker/requirements.txt"));
for (const name of ["__init__.py", "app.py", "cloud.py", "discovery.py", "discovery_resources.py", "moons.py", "moons_worker.py", "asteroids.py", "asteroids_worker.py", "finder_chart.py", "launch.py", "portable_runtime.py", "node-runtime.json"]) {
  await cp(`services/local_runner/${name}`, path.join(staging, "local_runner", name));
}
await cp("src/app/icon.svg", path.join(staging, "local_runner/static/icon.svg"));
await writeFile(path.join(staging, "local_runner/static/index.html"), `<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Local workspace | Exoplanet World</title><link rel="icon" href="/icon.svg"><link rel="stylesheet" href="/workspace.css"></head><body><div id="root"></div><script src="/workspace.js" defer></script></body></html>`);
const constraints = (await readFile("services/worker/requirements-production.txt", "utf8")).split("\n")
  .filter(line => line.includes("==") && !/^(SecretStorage|jeepney|uvloop)==/i.test(line)).join("\n");
await writeFile(path.join(staging, "constraints.txt"), `${constraints}\nhttpx==0.28.1\n`);
await writeFile(path.join(staging, "requirements.txt"), "-r worker/requirements.txt\nhttpx==0.28.1\n-c constraints.txt\n");
await writeFile(path.join(staging, "launch.py"), "from local_runner.launch import main\nif __name__ == '__main__':\n    main()\n");
await writeFile(path.join(staging, "run-local.command"), '#!/bin/sh\ncd "$(dirname "$0")" || exit 1\npython3.11 launch.py "$@"\n', { mode: 0o755 });
await writeFile(path.join(staging, "run-local.bat"), '@echo off\r\ncd /d "%~dp0"\r\npy -3.11 launch.py %*\r\npause\r\n');
await cp("docs/local-execution.md", path.join(staging, "README.md"));
await cp("LICENSE", path.join(staging, "LICENSE"));
await cp("THIRD_PARTY_NOTICES.md", path.join(staging, "THIRD_PARTY_NOTICES.md"));
await mkdir("public/downloads", { recursive: true });
execFileSync(process.env.PYTHON ?? "python3", ["scripts/package-local-runner.py", staging, "public/downloads/exoplanet-world-local.zip"], { stdio: "inherit" });
