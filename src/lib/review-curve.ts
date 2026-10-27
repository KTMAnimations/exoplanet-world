/** Folded TESS light curves for Second look review, drawn from the worker's measurements. */
export type CurveBin = [hours: number, flux: number, error: number, count: number];
export type ReviewCurve = {
  state: "ready";
  ephemeris: { period_days: number; epoch_btjd: number; duration_hours: number; duration_assumed: boolean };
  sectors: { sector: number; pipeline: string; cadence_seconds: number | null }[];
  skipped: { sector: number; reason: string }[];
  measured: { depth_ppm: number | null; depth_error_ppm: number | null; snr: number | null; odd_even_sigma: number | null; secondary_sigma: number | null; transits: number; red_noise?: number };
  variables?: CurveVariables;
  binary_catalog?: BinaryCatalog | null;
  /** Each transit's own box depth, from the survey's vet_signal. */
  events?: { epoch: number; depth_ppm: number; error_ppm: number }[];
  transit: { points: [number, number][]; bins: CurveBin[] };
  odd: CurveBin[]; even: CurveBin[]; secondary: CurveBin[];
  timeline: { sector: number; points: [number, number][]; transits: number[] }[];
};
/** The star's entry in the TESS eclipsing-binary catalogs: context, since they also list some planets. */
export type BinaryCatalog = { catalog: string; period_days: number; period_ratio: number | null; url: string };
const ratioWords: Record<string, string> = { "1": "this period", "2": "twice this period", "0.5": "half this period", "3": "3× this period" };
/** "eclipsing binary at 1.5772 d, twice this period" */
export const binaryCatalogText = (binary: BinaryCatalog) =>
  `eclipsing binary at ${binary.period_days.toFixed(4)} d${binary.period_ratio != null ? `, ${ratioWords[String(binary.period_ratio)] ?? `${binary.period_ratio.toFixed(2)}× this period`}` : ""}`;
export type CatalogVariable = { catalog: string; name: string; type: string; period_days: number | null; separation_arcsec: number;
  period_ratio: number | null; binary: boolean; exoplanet: boolean; url: string };
/** Catalogued variable stars within 2.5′: VSX, ASAS-SN, ZTF and Gaia DR3 eclipsing binaries. */
export type CurveVariables = { status: "checked" | "partial" | "unavailable"; variables: CatalogVariable[] };
export type CurveState = ReviewCurve | { state: "building" | "queued" } | { state: "failed"; error: string; variables?: CurveVariables; binary_catalog?: BinaryCatalog | null };

const finite = (value: unknown): value is number => typeof value === "number" && Number.isFinite(value);
const rows = (value: unknown, columns: number, max: number) =>
  Array.isArray(value) && value.length <= max && value.every(row => Array.isArray(row) && row.length === columns && row.every(finite));

const variables = (value: unknown): value is CurveVariables => !!value && typeof value === "object" && Array.isArray((value as CurveVariables).variables)
  && (value as CurveVariables).variables.every(item => item && typeof item.name === "string" && finite(item.separation_arcsec));

/** Accept only a complete, finite curve; anything else is shown as unavailable. */
export function parseCurve(value: unknown): CurveState | null {
  if (!value || typeof value !== "object") return null;
  const data = value as Omit<Partial<ReviewCurve>, "state"> & { state?: string; error?: unknown };
  if (data.state === "building" || data.state === "queued") return { state: data.state };
  if (data.state === "failed") return { state: "failed", error: typeof data.error === "string" ? data.error : "The light curve could not be built.", ...(variables(data.variables) ? { variables: data.variables } : {}),
    ...(data.binary_catalog ? { binary_catalog: data.binary_catalog } : {}) };
  if (data.state !== "ready" || !data.ephemeris || !finite(data.ephemeris.period_days) || !finite(data.ephemeris.duration_hours)
      || !data.measured || !data.transit || !Array.isArray(data.sectors) || !Array.isArray(data.timeline) || !data.timeline.length
      || !rows(data.transit.points, 2, 20000) || !rows(data.transit.bins, 4, 1000) || !rows(data.odd, 4, 1000)
      || !rows(data.even, 4, 1000) || !rows(data.secondary, 4, 1000)
      || !data.timeline.every(part => finite(part?.sector) && rows(part.points, 2, 20000) && part.points.length > 0
        && Array.isArray(part.transits) && part.transits.every(finite))) return null;
  return data as ReviewCurve;
}

/** Round tick steps (1, 2, 5 × 10ⁿ) covering a range. */
export function ticks(min: number, max: number, count = 4) {
  if (!(max > min)) return [min];
  const raw = (max - min) / count, power = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 5, 10].map(factor => factor * power).find(candidate => candidate >= raw) ?? raw;
  const values = [];
  for (let value = Math.ceil(min / step) * step; value <= max + step * 1e-9; value += step) values.push(Math.abs(value) < step * 1e-9 ? 0 : value);
  return values;
}

/** Flux offsets in ppm below 1%, percent above; one unit per figure set. */
export function fluxUnit(span: number) {
  return span < .02 ? { label: "ppm", scale: 1e6, digits: 0 } : { label: "%", scale: 100, digits: span < .2 ? 1 : 0 };
}

/** One shared flux range so transit, odd/even and phase-0.5 depths compare directly. */
export function foldRange(curve: { transit: { bins: CurveBin[] } }): [number, number] {
  const fluxes = curve.transit.bins.map(bin => bin[1]);
  const errors = curve.transit.bins.map(bin => bin[2]).sort((a, b) => a - b);
  const noise = errors.length ? errors[Math.floor(errors.length / 2)] : 1e-4;
  const depth = Math.max(fluxes.length ? 1 - Math.min(...fluxes) : 0, 6 * noise, 50e-6);
  return [1 - depth * 1.5, 1 + depth * .6];
}

export type Frame = { width: number; height: number; left: number; right: number; top: number; bottom: number };
const coord = (value: number) => value.toFixed(1);
export const dots = (points: [number, number][], size: number) => points.map(([x, y]) => `M${coord(x - size / 2)},${coord(y - size / 2)}h${size}v${size}h-${size}z`).join("");

export function foldPlot(series: { bins: CurveBin[]; points?: [number, number][] }[], halfHours: number, range: [number, number], frame: Frame) {
  const [low, high] = range, unit = fluxUnit(high - low);
  const x = (hours: number) => frame.left + (hours + halfHours) / (2 * halfHours) * (frame.width - frame.left - frame.right);
  const y = (flux: number) => frame.top + (high - flux) / (high - low) * (frame.height - frame.top - frame.bottom);
  const inside = (flux: number) => flux >= low && flux <= high;
  return {
    series: series.map(({ bins, points }) => ({
      points: points ? dots(points.filter(([, flux]) => inside(flux)).map(([hours, flux]) => [x(hours), y(flux)]), 1.6) : "",
      bins: dots(bins.filter(([, flux]) => inside(flux)).map(([hours, flux]) => [x(hours), y(flux)]), 4.2),
      errors: bins.filter(([, flux]) => inside(flux)).map(([hours, flux, error]) => `M${coord(x(hours))},${coord(y(Math.min(high, flux + error)))}V${coord(y(Math.max(low, flux - error)))}`).join(""),
    })),
    xTicks: ticks(-halfHours, halfHours, 4).map(value => ({ position: x(value), label: `${Number(value.toFixed(1))}` })),
    yTicks: ticks((low - 1) * unit.scale, (high - 1) * unit.scale, 4).map(value => ({ position: y(1 + value / unit.scale), label: value === 0 ? "0" : value.toLocaleString("en-US", { maximumFractionDigits: unit.digits }) })),
    unit: unit.label, x,
  };
}

/** Sectors side by side at equal width; years between sectors are not drawn to scale. */
export type TimelineCurve = Pick<ReviewCurve, "timeline"> & { measured: { depth_ppm: number | null } };

export function timelinePlot(curve: TimelineCurve, frame: Frame) {
  const parts = curve.timeline;
  const fluxes = parts.flatMap(part => part.points.map(point => point[1])).sort((a, b) => a - b);
  const quantile = (q: number) => fluxes[Math.min(fluxes.length - 1, Math.floor(q * fluxes.length))] ?? 1;
  const depth = Math.max(0, (curve.measured.depth_ppm ?? 0) / 1e6);
  const low = Math.min(quantile(.002), 1 - depth * 1.2), high = Math.max(quantile(.998), 1 + depth * .3);
  const pad = Math.max((high - low) * .08, 20e-6), range: [number, number] = [low - pad, high + pad];
  const gap = 8, width = (frame.width - frame.left - frame.right - gap * (parts.length - 1)) / parts.length;
  const y = (flux: number) => frame.top + (range[1] - flux) / (range[1] - range[0]) * (frame.height - frame.top - frame.bottom);
  const unit = fluxUnit(range[1] - range[0]);
  const segments = parts.map((part, index) => {
    const start = part.points[0][0], end = part.points[part.points.length - 1][0];
    const left = frame.left + index * (width + gap);
    const x = (time: number) => left + (end > start ? (time - start) / (end - start) : .5) * width;
    return {
      x: left, width, label: `S${part.sector}`,
      points: dots(part.points.filter(([, flux]) => flux >= range[0] && flux <= range[1]).map(([time, flux]) => [x(time), y(flux)]), 1.8),
      marks: part.transits.map(time => `M${coord(x(time))},${frame.height - frame.bottom + 3}v7`).join(""),
    };
  });
  return {
    segments,
    yTicks: ticks((range[0] - 1) * unit.scale, (range[1] - 1) * unit.scale, 3).map(value => ({ position: y(1 + value / unit.scale), label: value === 0 ? "0" : value.toLocaleString("en-US", { maximumFractionDigits: unit.digits }) })),
    unit: unit.label,
  };
}

/** A transit without its dip: consistent with none and well below the folded depth, with errors
 * scaled by the red-noise factor. The same test raises "No dip at N of M transits". */
export function missingDip(event: { depth_ppm: number; error_ppm: number }, foldPpm: number, beta: number) {
  return event.error_ppm > 0 && event.depth_ppm < event.error_ppm * beta && foldPpm - event.depth_ppm > 3 * event.error_ppm * beta;
}

/** Each transit's own depth, drawn as a flux drop with its error, against the folded depth.
 * Transits run left to right in time, evenly spaced, labelled by sector. */
export function eventsPlot(curve: Pick<ReviewCurve, "events" | "measured" | "timeline">, frame: Frame) {
  const events = [...(curve.events ?? [])].sort((a, b) => a.epoch - b.epoch);
  const beta = Math.max(1, curve.measured.red_noise ?? 1), fold = curve.measured.depth_ppm ?? 0;
  const drops = events.flatMap(event => [-event.depth_ppm - event.error_ppm * beta, -event.depth_ppm + event.error_ppm * beta]).concat([0, -fold]);
  const pad = Math.max((Math.max(...drops) - Math.min(...drops)) * .08, 20);
  const range: [number, number] = [Math.min(...drops) - pad, Math.max(...drops) + pad];
  const unit = fluxUnit((range[1] - range[0]) / 1e6);
  const step = (frame.width - frame.left - frame.right) / Math.max(events.length, 1);
  const x = (index: number) => frame.left + (index + .5) * step;
  const y = (ppm: number) => frame.top + (range[1] - ppm) / (range[1] - range[0]) * (frame.height - frame.top - frame.bottom);
  const sectorOf = (epoch: number) => curve.timeline.reduce((best, part) => {
    const gap = Math.max(part.points[0]?.[0] - epoch, epoch - part.points[part.points.length - 1]?.[0], 0);
    return gap < best.gap ? { sector: part.sector, gap } : best;
  }, { sector: 0, gap: Infinity }).sector;
  const sectors = events.map(event => sectorOf(event.epoch));
  const missing = events.map(event => missingDip(event, fold, beta));
  const square = (index: number, ppm: number) => dots([[x(index), y(ppm)]], 4);
  return {
    points: events.map((event, index) => missing[index] ? "" : square(index, -event.depth_ppm)).join(""),
    missingPoints: events.map((event, index) => missing[index] ? square(index, -event.depth_ppm) : "").join(""),
    errors: events.map((event, index) => `M${coord(x(index))},${coord(y(-event.depth_ppm + event.error_ppm * beta))}V${coord(y(-event.depth_ppm - event.error_ppm * beta))}`).join(""),
    fold: y(-fold), zero: y(0), missing: missing.filter(Boolean).length,
    xLabels: sectors.flatMap((sector, index) => sector && sector !== sectors[index - 1] ? [{ position: x(index), label: `S${sector}` }] : []),
    yTicks: ticks(range[0] / 1e6 * unit.scale, range[1] / 1e6 * unit.scale, 3).map(value => ({ position: y(value / unit.scale * 1e6), label: value === 0 ? "0" : value.toLocaleString("en-US", { maximumFractionDigits: unit.digits }) })),
    unit: unit.label,
  };
}

/** "45, 46, 72–74": consecutive sectors collapse into ranges. */
export function sectorList(sectors: number[]) {
  const sorted = [...new Set(sectors)].sort((a, b) => a - b), parts: string[] = [];
  for (let i = 0; i < sorted.length; i++) {
    let j = i;
    while (j + 1 < sorted.length && sorted[j + 1] === sorted[j] + 1) j++;
    parts.push(j > i + 1 ? `${sorted[i]}–${sorted[j]}` : j === i + 1 ? `${sorted[i]}, ${sorted[j]}` : `${sorted[i]}`);
    i = j;
  }
  return parts.join(", ");
}

export function sigma(value: number | null) {
  return value == null ? "—" : `${value < 10 ? value.toFixed(1) : Math.round(value)}σ`;
}
