import "server-only";
import { createHmac, timingSafeEqual } from "node:crypto";
import type { RomanWatchStatus } from "@/lib/roman-types";

type Report = { sent: number; image: RomanWatchStatus; catalog: RomanWatchStatus };
// Both Next route bundles run in the same native web service. Never persist or
// display a previous process's report when the watch server stops checking in.
const cache = globalThis as typeof globalThis & { romanWatchReport?: Report };

export function reportSignature(body: string) {
  const key = process.env.EXOPLANET_WORLD_SESSION_SECRET;
  if (!key || key.length < 32) return null;
  return createHmac("sha256", key).update("roman-1420-status-v1\n").update(body).digest("hex");
}

function fresh(sent: number) {
  const age = Date.now() - sent;
  return Number.isSafeInteger(sent) && age >= -5000 && age < 75_000;
}

export function acceptReport(report: Report, signature: string) {
  if (!/^[0-9a-f]{64}$/.test(signature)) return false;
  const expected = reportSignature(JSON.stringify(report));
  if (!expected || !timingSafeEqual(Buffer.from(signature), Buffer.from(expected))) return false;
  if (!fresh(report.sent) || report.sent <= (cache.romanWatchReport?.sent ?? 0) ||
    report.image?.status_only !== true || report.catalog?.status_only !== true) return false;
  cache.romanWatchReport = report;
  return true;
}

export function currentReport() {
  const report = cache.romanWatchReport;
  return report && fresh(report.sent) ? report : null;
}
