import { createHash } from "node:crypto";
import { appendFile, mkdir, readdir, rm, stat } from "node:fs/promises";
import { join } from "node:path";
import { activityEvents, type ActivityEvent } from "./activity-events.ts";

export function activityDirectory() {
  const root = process.env.EXOPLANET_WORLD_DATA_ROOT ?? process.env.EXORELAY_DATA_ROOT;
  if (!root) throw new Error("Activity storage is not configured.");
  return join(/*keeps turbopack from tracing path*/ root, "site-activity");
}
export const dayKey = (date: number) => new Date(date).toISOString().slice(0, 10);
export const firstDay = (now: number, days: number) => dayKey(now - (days - 1) * 86400000);

export function parseActivity(body: unknown) {
  if (!body || typeof body !== "object" || Object.keys(body).length !== 2) return null;
  const { visitor, event } = body as Record<string, unknown>;
  if (typeof visitor !== "string" || !/^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/.test(visitor)
    || typeof event !== "string" || !activityEvents.includes(event as ActivityEvent)) return null;
  return { browser: createHash("sha256").update(visitor).digest("hex").slice(0, 32), event };
}

const counts = new Map<string, number>();
let minute = 0;
let total = 0;
export async function appendActivity(record: NonNullable<ReturnType<typeof parseActivity>>) {
  const now = Date.now();
  const window = Math.floor(now / 60000);
  if (window !== minute) { minute = window; total = 0; counts.clear(); }
  const count = counts.get(record.browser) ?? 0;
  if (++total > 3000 || count >= 90) return false;
  counts.set(record.browser, count + 1);
  const dir = activityDirectory();
  await mkdir(dir, { recursive: true, mode: 0o700 });
  const path = join(dir, dayKey(now) + ".jsonl");
  const size = await stat(path).catch(error => {
    if (error.code !== "ENOENT") throw error;
    return null;
  });
  if (size && size.size >= 8 * 1024 * 1024) return false;
  await appendFile(path, JSON.stringify({ at: now, browser: record.browser, event: record.event }) + "\n", { mode: 0o600 });
  return true;
}

export async function expireActivity() {
  const dir = activityDirectory();
  const cutoff = firstDay(Date.now(), 30);
  const files = await readdir(dir, { withFileTypes: true }).catch(error => {
    if (error.code === "ENOENT") return [];
    throw error;
  });
  for (const file of files) {
    if (file.isFile() && /^\d{4}-\d\d-\d\d\.jsonl$/.test(file.name) && file.name.slice(0, 10) < cutoff) {
      await rm(join(dir, file.name), { force: true });
    }
  }
}
