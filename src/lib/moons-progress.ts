/** Presentation only: percentages come from measured work, never elapsed time. */
export type MoonProgress = {
  message?: string; progress?: number | null;
  count?: { completed: number; total: number; unit: string } | null;
  evaluations?: number | null;
  download?: { received: number; total: number } | null;
  startedAt?: number | null; updatedAt?: number | null;
};

export function moonProgressPercent(value: MoonProgress): number | null {
  const count = value.download ? {completed:value.download.received,total:value.download.total} : value.count;
  if (count) return Number.isFinite(count.completed) && Number.isFinite(count.total)
    && count.total > 0 && count.completed >= 0 && count.completed <= count.total ? 100 * count.completed / count.total : null;
  return typeof value.progress === "number" && Number.isFinite(value.progress) && value.progress >= 0 && value.progress <= 100
    ? value.progress : null;
}

export function moonWorkText(value: MoonProgress): string {
  const count = value.download ? { completed: value.download.received, total: value.download.total, unit: "bytes" } : value.count;
  if (count) {
    const format = (n: number) => count.unit === "bytes" ? `${(n / 1024 ** 2).toFixed(1)} MiB` : n.toLocaleString();
    const total = count.total > 0 ? ` / ${format(count.total)}` : "";
    const measured = moonProgressPercent(value);
    const percent = count.total > 0 && measured !== null ? ` · ${Math.floor(measured)}%` : "";
    return `${format(count.completed)}${total}${count.unit === "bytes" ? "" : ` ${count.unit}`}${percent}`;
  }
  return value.evaluations != null ? `${value.evaluations.toLocaleString()} model evaluations` : "";
}

function duration(milliseconds: number): string {
  const seconds = Math.max(0, Math.floor(milliseconds / 1000));
  if (seconds < 60) return `${seconds}s`;
  if (seconds < 3600) return `${Math.floor(seconds / 60)}m ${seconds % 60}s`;
  return `${Math.floor(seconds / 3600)}h ${Math.floor(seconds / 60) % 60}m`;
}

export function moonTimingText(value: MoonProgress, now: number): string {
  if (value.startedAt == null || !now) return "";
  const quiet = value.updatedAt == null ? 0 : Math.max(0, now - value.updatedAt);
  return `${duration(now - value.startedAt)} elapsed${quiet >= 15000 ? ` · last update ${duration(quiet)} ago` : ""}`;
}

export function moonActivityText(value: MoonProgress, now: number): string {
  return [value.message, moonWorkText(value), moonTimingText(value, now)].filter(Boolean).join("\n");
}
