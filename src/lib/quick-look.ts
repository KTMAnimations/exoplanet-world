const FIT = "EXOTIC 4.3.1 selected least-squares fit";
/** EXOTIC's aperture sums for the frames registered so far: no fit yet, and it grows. */
export const REGISTRATION = "EXOTIC 4.3.1 aperture sums during registration";

export type QuickLook = {
  version: 1;
  source: typeof FIT | typeof REGISTRATION;
  startBjd: number;
  points: [number, number, number][];
  model: [number, number][];
  frames?: number;
  total?: number;
};

export function parseQuickLook(value: unknown): QuickLook | null {
  if (!value || typeof value !== "object") return null;
  const data = value as Partial<QuickLook>;
  if (data.version !== 1 || (data.source !== FIT && data.source !== REGISTRATION)
      || !Number.isFinite(data.startBjd)) return null;
  const series = (items: unknown, columns: number, min: number, max: number) =>
    Array.isArray(items) && items.length >= min && items.length <= max
    && items.every((point, i) => Array.isArray(point) && point.length === columns
      && point.every(Number.isFinite) && (i === 0 || point[0] >= items[i - 1][0]));
  const registering = data.source === REGISTRATION;
  if (!series(data.points, 3, 3, 20000) || !series(data.model, 2, registering ? 0 : 2, registering ? 0 : 2000)) return null;
  if (registering && !(Number.isInteger(data.frames) && Number.isInteger(data.total) && data.frames! > 0 && data.total! >= data.frames!)) return null;
  const points = data.points!;
  if (points.at(-1)![0] <= points[0][0] || points.some(point => point[2] < 0)) return null;
  return data as QuickLook;
}

export function quickLookPlot(data: QuickLook) {
  const allFlux = [...data.points.map(p => p[1]), ...data.model.map(p => p[1])];
  let lo = Math.min(...allFlux), hi = Math.max(...allFlux);
  if (data.source === REGISTRATION && allFlux.length >= 20) {
    // A few wild frames must not flatten the rest: frame the central 96% and let outliers leave the plot.
    const sorted = [...allFlux].sort((a, b) => a - b);
    lo = sorted[Math.floor(sorted.length * .02)]; hi = sorted[Math.ceil(sorted.length * .98) - 1];
  }
  const live = data.source === REGISTRATION;
  const pad = Math.max((hi - lo) * 0.12, live ? Math.abs(hi) * 1e-4 : 0.001);
  const xMin = data.points[0][0], xMax = data.points.at(-1)![0];
  const yMin = lo - pad, yMax = hi + pad;
  const x = (value: number) => 96 + (value - xMin) / (xMax - xMin) * 644;
  const y = (value: number) => 20 + (yMax - value) / (yMax - yMin) * 245;
  const coord = (value: number) => value.toFixed(2);
  const radius = live ? 4 : 1.6, day = Math.floor(data.startBjd);
  // Enough digits to tell neighbouring ticks apart whatever the size of the raw ratio.
  const decimals = live ? Math.min(8, Math.max(3, Math.ceil(-Math.log10((yMax - yMin) / 4)) + 1)) : 3;
  return {
    points: data.points.map(p => `M${coord(x(p[0]) - radius)},${coord(y(p[1]))}a${radius},${radius} 0 1,0 ${2 * radius},0a${radius},${radius} 0 1,0 ${-2 * radius},0`).join(""),
    errors: data.points.map(p => `M${coord(x(p[0]))},${coord(y(Math.min(yMax, p[1] + p[2])))}V${coord(y(Math.max(yMin, p[1] - p[2])))}`).join(""),
    model: data.model.map((p, i) => `${i ? "L" : "M"}${coord(x(p[0]))},${coord(y(p[1]))}`).join(""),
    // While frames register the axes follow EXOTIC's real-time plot: Julian Date with the whole days set aside.
    xTicks: Array.from({ length: 5 }, (_, i) => ({ position: 96 + i * 644 / 4, label: live ? (data.startBjd - day + (xMin + (xMax - xMin) * i / 4) / 24).toFixed(3) : (xMin + (xMax - xMin) * i / 4).toFixed(1) })),
    yTicks: Array.from({ length: 5 }, (_, i) => ({ position: 265 - i * 245 / 4, label: (yMin + (yMax - yMin) * i / 4).toFixed(decimals) })),
    offset: live ? `+${day}` : null,
  };
}
