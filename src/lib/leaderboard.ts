import { aavsoRecordId, planetKey, type PublicContribution } from "./gallery.ts";

export type Metric = "submissions" | "planets" | "frames";
export type Period = "all" | "week" | "month" | "year";
export type Standing = {
  observer: string;
  submissions: number;
  planets: number;
  frames: number | null;
  missingFrames: number;
};

type Contribution = Pick<PublicContribution, "receiptUrl" | "target" | "observerCode" | "submittedAt" | "frameCount">;
export type Leaderboard = {
  periods: Record<Period, Standing[]>;
  undated: number;
  asOf: string;
  partial?: boolean;
  stale?: boolean;
};

export function leaderboard(items: Contribution[], now: Date): Leaderboard {
  const year = now.getUTCFullYear(), month = now.getUTCMonth();
  const start = {
    week: Date.UTC(year, month, now.getUTCDate() - (now.getUTCDay() + 6) % 7),
    month: Date.UTC(year, month, 1),
    year: Date.UTC(year, 0, 1),
  };
  const seen = new Set<string>();
  const records = items.flatMap(item => {
    const id = aavsoRecordId(item.receiptUrl);
    const observer = item.observerCode.trim().toUpperCase();
    if (!id || !observer || seen.has(id)) return [];
    seen.add(id);
    return [{ observer, planet: planetKey(item.target), frames: item.frameCount, date: Date.parse(item.submittedAt ?? "") }];
  });
  const totals = (period: Period): Standing[] => {
    const rows = new Map<string, { planets: Set<string>; frames: number | null; submissions: number; missingFrames: number }>();
    for (const { observer, planet, frames, date } of records) {
      if (period !== "all" && !(date >= start[period] && date <= now.getTime())) continue;
      const row = rows.get(observer) ?? { planets: new Set<string>(), frames: null, submissions: 0, missingFrames: 0 };
      row.submissions++;
      if (planet) row.planets.add(planet);
      if (frames !== null && Number.isSafeInteger(frames) && frames > 0) row.frames = (row.frames ?? 0) + frames;
      else row.missingFrames++;
      rows.set(observer, row);
    }
    return Array.from(rows, ([observer, row]) => ({ ...row, observer, planets: row.planets.size }));
  };
  return {
    periods: { all: totals("all"), week: totals("week"), month: totals("month"), year: totals("year") },
    undated: records.filter(row => !Number.isFinite(row.date)).length,
    asOf: now.toISOString(),
  };
}

export function rankObservers(rows: Standing[], metric: Metric) {
  const sorted = [...rows].sort((a, b) => (b[metric] ?? -1) - (a[metric] ?? -1) || a.observer.localeCompare(b.observer));
  let rank = 0;
  return sorted.map((row, index) => {
    if (row[metric] !== sorted[index - 1]?.[metric]) rank = index + 1;
    return { ...row, rank: row[metric] === null ? null : rank };
  });
}
