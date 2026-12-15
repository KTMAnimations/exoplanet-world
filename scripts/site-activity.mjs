import { execFileSync } from "node:child_process";
import { createRequire } from "node:module";
import { readFileSync, writeFileSync, renameSync } from "node:fs";
import { fileURLToPath } from "node:url";

const root = new URL("../", import.meta.url);
if (process.argv[2] === "--aggregate") {
  const { accountReport, browserReport, readEvents } = await import("./activity-summary.mjs");
  const { Client } = createRequire(new URL(".native/web/server.js", root))("pg");
  const db = new Client({ connectionString: process.env.DATABASE_URL, connectionTimeoutMillis: 8000, statement_timeout: 10000 });
  const now = Date.now();
  const { events, incomplete } = await readEvents(now);
  const report = { now, incomplete, first: events[0]?.at ?? null, ranges: {} };
  await db.connect();
  try {
    await db.query("BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY");
    for (const days of [1, 7, 30]) {
      report.ranges[days] = { ...await accountReport(db, now, days), ...browserReport(events, now, days) };
    }
    await db.query("COMMIT");
  } finally { await db.end(); }
  process.stdout.write(JSON.stringify(report));
} else {
  const { host, identity } = JSON.parse(readFileSync(new URL("runtime/native-release-operator.json", root), "utf8"));
  if (!/^[A-Za-z0-9_][A-Za-z0-9_.@:-]*$/.test(host)) throw new Error("Invalid operator host.");
  const data = JSON.parse(execFileSync("ssh", ["-i", identity, "-o", "IdentitiesOnly=yes", "-o", "BatchMode=yes",
    "-o", "StrictHostKeyChecking=yes", "-o", "ConnectTimeout=15", host,
    "sudo -n systemd-run --quiet --pipe --wait --collect --uid=exo-web --gid=exoplanet-world",
    "--working-directory=/opt/exoplanet-world-releases/current -p EnvironmentFile=/etc/exoplanet-world/web.env",
    "-p IPAddressDeny=any -p IPAddressAllow=localhost -p NoNewPrivileges=yes -p ProtectSystem=strict",
    "/usr/local/bin/node --disable-warning=MODULE_TYPELESS_PACKAGE_JSON scripts/site-activity.mjs --aggregate",
  ], { encoding: "utf8", timeout: 60000 }));
  const wordmark = readFileSync(new URL("public/brand/exoplanet-world.svg", root)).toString("base64");
  const template = readFileSync(new URL("scripts/activity-report.html", root), "utf8");
  const output = fileURLToPath(new URL("runtime/site-activity.html", root));
  const html = template.replace("__LOGO__", wordmark).replace("__DATA__", () => JSON.stringify(data).replaceAll("<", "\\u003c"));
  const tmp = output + "." + process.pid;
  writeFileSync(tmp, html, { flag: "wx", mode: 0o600 });
  renameSync(tmp, output);
  console.log(output);
  if (process.argv.includes("--open")) execFileSync("open", [output]);
}
