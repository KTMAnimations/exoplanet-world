import table from "@/data/published-transit-events.json";
import { observationWindows } from "./transit-window.ts";
import type { TransitEvent } from "./planet-recommendation";

//published events only within their interval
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
