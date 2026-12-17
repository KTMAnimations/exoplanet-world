// Snapshot of planet hosts whose two stars eclipse each other, for ranking archive listings.
// NASA lists the transiting planets that orbit both stars; AAVSO's variable star index gives the eclipse period and time.
import { writeFileSync, renameSync } from "node:fs";
import { hostEclipsingBinary } from "../src/lib/eclipsing-binary.ts";

const url = new URL("https://exoplanetarchive.ipac.caltech.edu/TAP/sync");
url.search = new URLSearchParams({ query: "select pl_name,hostname from ps where cb_flag=1 and tran_flag=1 and default_flag=1", format: "json" });
const response = await fetch(url, { signal: AbortSignal.timeout(120000) });
if (!response.ok) throw Error("NASA archive unavailable");
const planets = new Map();
for (const row of await response.json()) planets.set(row.hostname, [...planets.get(row.hostname) ?? [], row.pl_name].sort());
const hosts = [];
for (const [host, names] of [...planets].sort((a, b) => a[0].localeCompare(b[0]))) {
  const found = await hostEclipsingBinary(names[0]);
  if (!found) throw Error(`No binary record for ${host}`);
  hosts.push([host, found.type, found.periodDays, found.epoch, found.periodError, found.url]);
  await new Promise(resolve => setTimeout(resolve, 500));
}
if (hosts.length < 10) throw Error("Incomplete NASA archive response");
const dest = new URL("../src/data/eclipsing-binary-hosts.json", import.meta.url);
const temp = new URL(dest.href + ".tmp");
writeFileSync(temp, JSON.stringify({ retrieved: new Date().toISOString().slice(0, 10), source: url.href, hosts }, null, 1) + "\n");
renameSync(temp, dest);
