export type AsteroidDecision = "keep" | "artifact" | "unsure" | "unreviewed";
export type AsteroidObservation = { id: string; exposure: string; ra: number; dec: number; mjd_utc: number; date_utc: string; exptime: number; catalog_id: string; expname: string };
export type AsteroidImages = {
  state: "not_loaded" | "queued" | "loading" | "ready" | "unavailable";
  message?: string;
  frames?: { index: number; marker: [number, number]; width: number; date_utc: string; scale_arcsec_pixel: number; sha256: string }[];
};
export type AsteroidTrack = {
  id: string; catalog_status: "catalog_match" | "unidentified" | "conflicting_labels"; catalog_id: string | null;
  rate_arcsec_hour: number; rms_arcsec: number; prediction_error_arcsec: number; span_minutes: number;
  observations: AsteroidObservation[]; images: AsteroidImages;
  review?: { decision: AsteroidDecision; updated_at: string };
};
export type AsteroidJob = {
  id: string; dataset: string; state: "queued" | "running" | "ready" | "failed" | "cancelled"; message: string; created_at: string;
  result?: { tracks: AsteroidTrack[]; detections: number; ambiguous_tracks: number; source: { sha256: string; retrieved_at: string }; scope: string } | null;
};
type Interval = { value: number; lower: number; upper: number; n: number } | null;
export type AsteroidBenchmark = {
  state?: "not_run"; version?: string; split?: string; created_at?: string; scope?: string;
  unique_eligible_catalog_identities?: number;
  precision_resolved?: Interval; precision_conservative?: Interval; recall?: Interval;
  totals?: { true_associations: number; false_associations: number; unresolved_associations: number; known_objects: number; recovered_objects: number; missed_objects: number };
  prediction_error_arcsec?: { median: number; p95: number; n: number } | null;
  fields?: { dataset: string; failure?: string | null }[]; control_false_tracks?: number; control_fields_completed?: number;
  targets_met_on_resolved_sample?: boolean;
};
export type AsteroidCatalog = { items: { id: string; date: string; exposures: number; tracklets: number; filter: string }[]; default: string; snapshot_date: string; benchmark: AsteroidBenchmark };

/** A plot of measurements is deliberately distinct from an astronomical image. */
export function asteroidPlot(observations: AsteroidObservation[]) {
  if (!observations.length) return [];
  const first = observations[0];
  const cos = Math.cos(first.dec * Math.PI / 180);
  const points = observations.map(o => ({ x: -(((o.ra - first.ra + 540) % 360) - 180) * cos * 3600, y: -(o.dec - first.dec) * 3600 }));
  const xs = points.map(p => p.x), ys = points.map(p => p.y);
  const span = Math.max(5, Math.max(...xs) - Math.min(...xs), Math.max(...ys) - Math.min(...ys));
  const cx = (Math.max(...xs) + Math.min(...xs)) / 2, cy = (Math.max(...ys) + Math.min(...ys)) / 2;
  return points.map(p => ({ x: 160 + (p.x - cx) / span * 220, y: 160 + (p.y - cy) / span * 220 }));
}
