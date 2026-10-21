export type QuickLook = {
  version: 1;
  source: "EXOTIC 4.3.1 selected least-squares fit";
  startBjd: number;
  points: [number, number, number][];
  model: [number, number][];
};

export function parseQuickLook(value: unknown): QuickLook | null {
  if (!value || typeof value !== "object") return null;
  const data = value as Partial<QuickLook>;
  if (data.version !== 1 || data.source !== "EXOTIC 4.3.1 selected least-squares fit"
      || !Number.isFinite(data.startBjd)) return null;
  const series = (items: unknown, columns: number, min: number, max: number) =>
    Array.isArray(items) && items.length >= min && items.length <= max
    && items.every((point, i) => Array.isArray(point) && point.length === columns
      && point.every(Number.isFinite) && (i === 0 || point[0] >= items[i - 1][0]));
  if (!series(data.points, 3, 3, 20000) || !series(data.model, 2, 2, 2000)) return null;
  const points = data.points!;
  if (points.at(-1)![0] <= points[0][0] || points.some(point => point[2] < 0)) return null;
  return data as QuickLook;
}

export function quickLookPlot(data: QuickLook) {
  const allFlux = [...data.points.map(p => p[1]), ...data.model.map(p => p[1])];
  const lo = Math.min(...allFlux), hi = Math.max(...allFlux);
  const pad = Math.max((hi - lo) * 0.12, 0.001);
  const xMin = data.points[0][0], xMax = data.points.at(-1)![0];
  const yMin = lo - pad, yMax = hi + pad;
  const x = (value: number) => 96 + (value - xMin) / (xMax - xMin) * 644;
  const y = (value: number) => 20 + (yMax - value) / (yMax - yMin) * 245;
  const coord = (value: number) => value.toFixed(2);
  return {
    points: data.points.map(p => `M${coord(x(p[0]) - 1.6)},${coord(y(p[1]))}a1.6,1.6 0 1,0 3.2,0a1.6,1.6 0 1,0 -3.2,0`).join(""),
    errors: data.points.map(p => `M${coord(x(p[0]))},${coord(y(Math.min(yMax, p[1] + p[2])))}V${coord(y(Math.max(yMin, p[1] - p[2])))}`).join(""),
    model: data.model.map((p, i) => `${i ? "L" : "M"}${coord(x(p[0]))},${coord(y(p[1]))}`).join(""),
    xTicks: Array.from({ length: 5 }, (_, i) => ({ position: 96 + i * 644 / 4, label: (xMin + (xMax - xMin) * i / 4).toFixed(1) })),
    yTicks: Array.from({ length: 5 }, (_, i) => ({ position: 265 - i * 245 / 4, label: (yMin + (yMax - yMin) * i / 4).toFixed(3) })),
  };
}
