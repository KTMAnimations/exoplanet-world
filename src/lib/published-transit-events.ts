import table from "@/data/published-transit-events.json";
import { observationWindows } from "./transit-window.ts";
import type { TransitEvent } from "./planet-recommendation";

/** Published individual events, not a linear extrapolation of a TTV orbit.
 * This adapter is system-independent; new sources extend the data table.
 * Only usable inside each planet's published interval. Never used for fits
 * or automatic exclusions, which retain their stricter independent checks.
 */
export function publishedTransitEvents(names: string[], times: string[]): TransitEvent[] {
  const windows = observationWindows(times);
  if (!windows.length) return [];
  const entries: Record<string, number[][]> = table.planets;
  return names.flatMap(name => {
    const events = entries[name];
    if (!events?.length || windows[0][0] < events[0][0] + table.offset
      || windows.at(-1)![1] > events.at(-1)![0] + table.offset) return [];
    return events.map(([midpoint, uncertainty]) => ({ name, midpoint: midpoint + table.offset, uncertainty, source: table.source }));
  });
}
