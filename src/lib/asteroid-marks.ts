import type { AsteroidMark } from "./asteroids";

const utc = (value: string) => Date.parse(/[zZ]|[+-]\d\d:?\d\d$/.test(value) ? value : `${value}Z`);

// Where an object is on one frame: its measured or marked position when there is one,
// otherwise a position interpolated in time between the nearest marked frames.
// Nothing is extrapolated outside the marked span.
export function objectPosition(marks: AsteroidMark[], frames: { index: number; date_utc: string }[], index: number): { x: number; y: number } | null {
  const exact = marks.find(mark => mark.index === index);
  if (exact) return { x: exact.x, y: exact.y };
  const time = (frameIndex: number) => { const frame = frames.find(item => item.index === frameIndex); return frame ? utc(frame.date_utc) : NaN; };
  const now = time(index);
  if (!Number.isFinite(now)) return null;
  const timed = marks.map(mark => ({ ...mark, time: time(mark.index) })).filter(mark => Number.isFinite(mark.time)).sort((a, b) => a.time - b.time);
  const before = timed.findLast(mark => mark.time < now), after = timed.find(mark => mark.time > now);
  if (!before || !after) return null;
  const weight = (now - before.time) / (after.time - before.time);
  return { x: before.x + (after.x - before.x) * weight, y: before.y + (after.y - before.y) * weight };
}
