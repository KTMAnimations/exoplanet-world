import { planetScale, significant, unitSymbol, type PlanetFacts } from "./planet-fact-text.ts";

/** IAU nominal radii over the astronomical unit, so every length in the orbit view is in au. */
export const AU_KM = 149_597_870.7;
export const AU_PER_SOLAR_RADIUS = 695_700 / AU_KM, AU_PER_JUPITER_RADIUS = 71_492 / AU_KM, AU_PER_EARTH_RADIUS = 6_378.1 / AU_KM;
export const MERCURY_ORBIT_AU = 0.387;
/** A disc narrower than this many pixels in radius gets a ring around its position. The disc itself is never enlarged. */
export const MARKER_BELOW_PX = 1.5;

const RADIANS = Math.PI / 180, TURN = 2 * Math.PI;

/**
 * One planet's orbit and its star, all lengths in au. `inclinationDeg` is absent when the
 * archive has none and the planet is not known to transit. `assumed` names the values the
 * archive lacks and the drawing fills in.
 */
export type OrbitSystem = {
  axisAu: number; eccentricity: number; periodDays: number; periastronDeg: number; inclinationDeg?: number;
  starRadiusAu: number; planetRadiusAu?: number; starTemperatureK?: number; planetTemperatureK?: number;
  assumed: { circular: boolean; edgeOn: boolean; periastron: boolean };
};

/**
 * What the orbit view draws for a planet, or null when the archive lacks the orbit's
 * size, the star's radius or the period, or when the values put the planet inside the star.
 * `transits` says the planet is known to cross its star, so a missing inclination is drawn edge-on.
 */
export function orbitSystem(facts: PlanetFacts | null | undefined, transits: boolean): OrbitSystem | null {
  if (!facts || facts.orbitAu === undefined || facts.starRadiusSun === undefined || facts.periodDays === undefined) return null;
  const radius = facts.radiusJupiter !== undefined ? facts.radiusJupiter * AU_PER_JUPITER_RADIUS
    : facts.radiusEarth !== undefined ? facts.radiusEarth * AU_PER_EARTH_RADIUS : undefined;
  const eccentricity = facts.eccentricity ?? 0, starRadiusAu = facts.starRadiusSun * AU_PER_SOLAR_RADIUS;
  if (![facts.orbitAu, starRadiusAu, facts.periodDays, eccentricity].every(Number.isFinite) || eccentricity < 0 || eccentricity >= 1) return null;
  if (facts.orbitAu * (1 - eccentricity) <= starRadiusAu + (radius ?? 0)) return null;
  const inclination = facts.inclinationDeg ?? (transits ? 90 : undefined);
  const system: OrbitSystem = {
    axisAu: facts.orbitAu, eccentricity, periodDays: facts.periodDays, periastronDeg: facts.periastronDeg ?? 90, starRadiusAu,
    assumed: { circular: facts.eccentricity === undefined, edgeOn: facts.inclinationDeg === undefined && transits, periastron: eccentricity > 0 && facts.periastronDeg === undefined },
  };
  if (inclination !== undefined) system.inclinationDeg = inclination;
  if (radius !== undefined) system.planetRadiusAu = radius;
  if (facts.starTemperatureK !== undefined) system.starTemperatureK = facts.starTemperatureK;
  if (facts.temperatureK !== undefined) system.planetTemperatureK = facts.temperatureK;
  return system;
}

/** Solves Kepler's equation E − e·sin E = M for the eccentric anomaly, in radians. The result stays on the same turn as M. */
export function eccentricAnomaly(mean: number, eccentricity: number): number {
  const wrapped = mean - TURN * Math.floor((mean + Math.PI) / TURN);
  // Newton's method from π converges for every eccentricity below 1; from M it is faster for rounder orbits.
  let E = eccentricity < .8 ? wrapped : wrapped < 0 ? -Math.PI : Math.PI;
  for (let step = 0; step < 60; step++) {
    const change = (E - eccentricity * Math.sin(E) - wrapped) / (1 - eccentricity * Math.cos(E));
    E -= change;
    if (Math.abs(change) < 1e-13) break;
  }
  return E + (mean - wrapped);
}

/** The angle from periastron as seen from the star, for an eccentric anomaly. */
export function trueAnomaly(E: number, eccentricity: number): number {
  return 2 * Math.atan2(Math.sqrt(1 + eccentricity) * Math.sin(E / 2), Math.sqrt(1 - eccentricity) * Math.cos(E / 2));
}

export type Vector = [number, number, number];

/** A point of the orbit for an eccentric anomaly. The orbit lies in the x–y plane with the star at the origin; the planet is nearest Earth where it crosses +y. */
function orbitPoint(system: OrbitSystem, E: number): Vector {
  const { axisAu: a, eccentricity: e } = system, w = system.periastronDeg * RADIANS;
  const x = a * (Math.cos(E) - e), y = a * Math.sqrt(1 - e * e) * Math.sin(E);
  return [x * Math.cos(w) - y * Math.sin(w), x * Math.sin(w) + y * Math.cos(w), 0];
}

/** The mean anomaly at mid-transit, where the true anomaly is 90° minus the argument of periastron. */
function transitMeanAnomaly(system: OrbitSystem) {
  const e = system.eccentricity, nu = Math.PI / 2 - system.periastronDeg * RADIANS;
  const E = 2 * Math.atan2(Math.sqrt(1 - e) * Math.sin(nu / 2), Math.sqrt(1 + e) * Math.cos(nu / 2));
  return E - e * Math.sin(E);
}

/** The eccentric anomaly `days` after mid-transit. The mean anomaly grows evenly with time, so the planet moves fastest at periastron. */
export function anomalyAt(system: OrbitSystem, days: number): number {
  return eccentricAnomaly(transitMeanAnomaly(system) + TURN * days / system.periodDays, system.eccentricity);
}

/** Where the planet is `days` after mid-transit, in au. */
export function planetPosition(system: OrbitSystem, days: number): Vector {
  return orbitPoint(system, anomalyAt(system, days));
}

/** Points along the whole orbit at even steps of eccentric anomaly, closed. */
export function orbitPath(system: OrbitSystem, steps = 512): Vector[] {
  return Array.from({ length: steps + 1 }, (_, index) => orbitPoint(system, TURN * index / steps));
}

/**
 * Orbit points for drawing while the planet sits at eccentric anomaly `E`: the even steps
 * of `orbitPath` plus closer steps beside the planet, so the line still passes through the
 * planet's disc at a zoom where an even step would cut the curve short by `pixels` or more.
 */
export function orbitPathNear(system: OrbitSystem, E: number, scale: number, steps = 512, pixels = .25): Vector[] {
  const even = TURN / steps, radius = Math.max(system.axisAu * scale, 1);
  // A chord of angle d strays from its arc by about r·d²/8.
  const fine = Math.min(even, Math.sqrt(8 * pixels / radius));
  const offsets: number[] = [];
  for (let at = fine, step = fine; at < Math.PI; step = Math.min(even, step * 1.6), at += step) offsets.push(at);
  const angles = [...offsets.map(offset => -offset).reverse(), 0, ...offsets];
  const points = angles.map(angle => orbitPoint(system, E + angle));
  points.push(orbitPoint(system, E + Math.PI));
  points.unshift(points[points.length - 1]);
  return points;
}

/** A circle of `radiusAu` around the star in the planet's orbital plane, closed. */
export function ringPath(radiusAu: number, steps = 256): Vector[] {
  return Array.from({ length: steps + 1 }, (_, index) => { const angle = TURN * index / steps; return [radiusAu * Math.cos(angle), radiusAu * Math.sin(angle), 0]; });
}

/** Where the viewer stands, in radians: `azimuth` around the orbit's axis and `elevation` above the orbital plane. */
export type Camera = { azimuth: number; elevation: number };
export type CameraBasis = { right: Vector; up: Vector; toward: Vector };

/** The screen's right and up directions and the direction toward the viewer. They are perpendicular unit vectors and right × up = toward. */
export function cameraBasis({ azimuth, elevation }: Camera): CameraBasis {
  const ca = Math.cos(azimuth), sa = Math.sin(azimuth), ce = Math.cos(elevation), se = Math.sin(elevation);
  return { right: [-ca, -sa, 0], up: [se * sa, -se * ca, ce], toward: [-sa * ce, ca * ce, se] };
}

/**
 * The camera on the line of sight from Earth for an inclination in degrees: 90° looks
 * along the orbital plane. From here the planet crosses the star left to right at the
 * height above centre that `transitPosition` in transit-geometry gives.
 */
export function earthCamera(inclinationDeg: number): Camera {
  return { azimuth: 0, elevation: (inclinationDeg - 90) * RADIANS };
}

const dot = (a: Vector, b: Vector) => a[0] * b[0] + a[1] * b[1] + a[2] * b[2];

/** A point in au seen by the camera, without perspective: `x` to the right, `y` up and `depth` toward the viewer, all in au. One au is the same length everywhere in the picture. */
export function viewPoint(point: Vector, basis: CameraBasis) {
  return { x: dot(point, basis.right), y: dot(point, basis.up), depth: dot(point, basis.toward) };
}

/** Canvas pixels for a viewed point at `scale` pixels per au, with the view's centre point at (`cx`, `cy`). Canvas y grows downward. */
export function screenPoint(viewed: { x: number; y: number }, centre: { x: number; y: number }, scale: number, cx: number, cy: number) {
  return { x: cx + (viewed.x - centre.x) * scale, y: cy - (viewed.y - centre.y) * scale };
}

/** How a body of `radiusAu` is drawn at `scale` pixels per au: always at its true radius, with a ring marker when that is too small to find. */
export function discRule(radiusAu: number, scale: number) {
  const radius = radiusAu * scale;
  return { radius, marker: radius < MARKER_BELOW_PX };
}

/** Pixels per au at which a circle of `extentAu` around the star fills `fill` of the smaller canvas side. */
export function fitScale(extentAu: number, width: number, height: number, fill = .86) {
  return Math.max(1, Math.min(width, height)) / 2 * fill / extentAu;
}

/** The farthest the planet gets from the star, in au. */
export const apoapsis = (system: OrbitSystem) => system.axisAu * (1 + system.eccentricity);

/** The planet's place on the sky from Earth `days` after mid-transit, in star radii, and whether it is on the near side of the star. */
export function skyPosition(system: OrbitSystem, days: number) {
  const viewed = viewPoint(planetPosition(system, days), cameraBasis(earthCamera(system.inclinationDeg ?? 90)));
  return { x: viewed.x / system.starRadiusAu, y: viewed.y / system.starRadiusAu, inFront: viewed.depth >= 0 };
}

/**
 * The transit as this geometry gives it: first and last contact in days from mid-transit,
 * its length in hours and the impact parameter in star radii. Null when the inclination
 * is unknown or the planet passes clear of the star.
 */
export function transitWindow(system: OrbitSystem): { ingressDays: number; egressDays: number; durationHours: number; impact: number } | null {
  if (system.inclinationDeg === undefined) return null;
  const limit = 1 + (system.planetRadiusAu ?? 0) / system.starRadiusAu;
  const separation = (days: number) => { const sky = skyPosition(system, days); return Math.hypot(sky.x, sky.y); };
  const impact = separation(0);
  if (impact >= limit) return null;
  const contact = (direction: 1 | -1) => {
    const step = system.periodDays / 5000;
    let inside = 0, outside = step;
    while (separation(direction * outside) < limit) { inside = outside; outside += step; if (outside > system.periodDays / 2) return null; }
    for (let index = 0; index < 40; index++) { const middle = (inside + outside) / 2; if (separation(direction * middle) < limit) inside = middle; else outside = middle; }
    return direction * (inside + outside) / 2;
  };
  const ingressDays = contact(-1), egressDays = contact(1);
  if (ingressDays === null || egressDays === null) return null;
  return { ingressDays, egressDays, durationHours: (egressDays - ingressDays) * 24, impact };
}

/** Playback speeds in hours of orbit per second of viewing. */
export const SPEED_STEPS = [1 / 60, 1 / 12, .25, .5, 1, 2, 3, 6, 12, 24, 48, 120, 240, 720, 2400, 8766, 43_830, 175_320, 876_600];

/** The fastest speed at which `hours` of orbit still takes at least `seconds` to watch, as an index into SPEED_STEPS. */
export function speedFor(hours: number, seconds: number): number {
  let index = 0;
  for (let next = 1; next < SPEED_STEPS.length; next++) if (hours / SPEED_STEPS[next] >= seconds) index = next;
  return index;
}

/** "1 second = 2 hours": a playback speed in plain words. */
export function speedLabel(hoursPerSecond: number): string {
  const [amount, unit] = hoursPerSecond < 1 ? [hoursPerSecond * 60, "minute"] : hoursPerSecond < 24 ? [hoursPerSecond, "hour"]
    : hoursPerSecond < 8766 ? [hoursPerSecond / 24, "day"] : [hoursPerSecond / 8766, "year"];
  const rounded = Math.round(amount * 10) / 10;
  return `1 second = ${rounded.toLocaleString("en-US")} ${unit}${rounded === 1 ? "" : "s"}`;
}

/** "View is 0.094 au wide": the width of the picture in au. */
export function viewWidthLabel(width: number, scale: number): string {
  return `View is ${significant(width / scale, 2)} au wide`;
}

/** The facts the orbit view draws, as label and value pairs for the text beside it. Missing values say what the drawing does instead. */
export function orbitRows(facts: PlanetFacts, system: OrbitSystem): [string, string][] {
  const degrees = (value: number) => `${significant(value)}°`;
  const rows: [string, string][] = [
    ["Orbit radius (semi-major axis)", `${significant(system.axisAu)} au`],
    ["Eccentricity", facts.eccentricity === undefined && facts.eccentricityBelow !== undefined ? `Below ${significant(facts.eccentricityBelow, 2)} (upper limit). Drawn as a circle.`
      : system.assumed.circular ? "Not in the archive. Drawn as a circle." : system.eccentricity === 0 ? "0 (circular)" : significant(system.eccentricity)],
    ["Period", `${significant(system.periodDays)} days`],
    ["Inclination", system.assumed.edgeOn ? "Not in the archive. Drawn edge-on (90°) because the planet transits."
      : system.inclinationDeg === undefined ? "Not in the archive. The view from Earth is not drawn." : degrees(system.inclinationDeg)],
  ];
  if (system.assumed.periastron) rows.push(["Direction of closest approach", "Not in the archive. The ellipse may point another way."]);
  rows.push(["Star radius", `${significant(facts.starRadiusSun!)} ${unitSymbol("R", "Sun")} (${significant(system.starRadiusAu)} au)`]);
  const radius = planetScale(facts.radiusEarth, facts.radiusJupiter, AU_PER_JUPITER_RADIUS / AU_PER_EARTH_RADIUS);
  rows.push(["Planet radius", radius && system.planetRadiusAu !== undefined ? `${significant(radius.value)} ${unitSymbol("R", radius.body)} (${significant(system.planetRadiusAu)} au)`
    : "Not in the archive. Only the planet's position is marked."]);
  return rows;
}
