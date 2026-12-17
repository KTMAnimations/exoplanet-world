// Compact NASA PS snapshot for archive browsing, using the same row selection as EXOTIC.
import { writeFileSync, renameSync } from "node:fs";
import { exoticEphemeris, isTransitTimeSystem } from "../src/lib/transit-window.ts";

// EXOTIC's own query order: newest publication first.
const query = "select pl_name,hostname,default_flag,pl_pubdate,pl_refname,pl_orbper,pl_tranmid,pl_trandur,ttv_flag,pl_orbpererr1,pl_orbpererr2,pl_orbperlim,pl_tranmiderr1,pl_tranmiderr2,pl_tranmidlim,pl_tsystemref,pl_trandurerr1,pl_trandurerr2 from ps where tran_flag=1 order by pl_pubdate desc";
const url = new URL("https://exoplanetarchive.ipac.caltech.edu/TAP/sync");
url.search = new URLSearchParams({ query, format: "json" });
const response = await fetch(url, { signal: AbortSignal.timeout(120000) });
if (!response.ok) throw Error("NASA archive unavailable");
const groups = new Map();
for (const row of await response.json()) {
  if (!groups.has(row.pl_name)) groups.set(row.pl_name, []);
  groups.get(row.pl_name).push(row);
}
const planets = [];
for (const [name, rows] of groups) {
  const fit = exoticEphemeris(rows.map(row => ({ ...row, tran_flag: 1 })), name);
  const epoch = fit && rows.find(row => row.pl_tranmid === fit.tranmid);
  // The error published with the value EXOTIC reads, which can differ from the one EXOTIC pairs with it.
  const error = (field, value) => {
    const r = rows.find(row => row[field] === value);
    const a = r?.[field + "err1"], b = r?.[field + "err2"];
    return Number.isFinite(a) && Number.isFinite(b) && a && b ? Math.max(Math.abs(a), Math.abs(b)) : null;
  };
  planets.push([name, rows[0].hostname, fit?.period ?? null, fit?.tranmid ?? null, fit?.duration ?? null,
    fit ? error("pl_orbper", fit.period) : null, fit ? error("pl_tranmid", fit.tranmid) : null, rows.some(row => row.ttv_flag === 1),
    Boolean(epoch && isTransitTimeSystem(epoch.pl_tsystemref)), fit ? error("pl_trandur", fit.duration) : null,
    fit?.periodUncertainty ?? null, fit?.tranmidUncertainty ?? null,
    // Only where EXOTIC pairs a period and a time from different publications: the newest one giving both.
    fit?.published ? [fit.published.period, fit.published.tranmid, fit.published.periodError, fit.published.tranmidError,
      fit.published.reference, fit.periodReference ?? null, fit.tranmidReference ?? null] : null]);
}
if (planets.length < 4000) throw Error("Incomplete NASA archive response");
const dest = new URL("../src/data/archive-timing.json", import.meta.url);
const temp = new URL(dest.href + ".tmp");
writeFileSync(temp, JSON.stringify({ retrieved: new Date().toISOString().slice(0, 10), source: url.href, planets: planets.sort((a,b) => a[0].localeCompare(b[0])) }) + "\n");
renameSync(temp, dest);
