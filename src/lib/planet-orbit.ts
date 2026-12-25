import { planetScale, significant, unitSymbol, type PlanetFacts } from "./planet-fact-text.ts";

//iau radii over au for orbit lengths
export const AU_KM = 149_597_870.7;
export const AU_PER_SOLAR_RADIUS = 695_700 / AU_KM, AU_PER_JUPITER_RADIUS = 71_492 / AU_KM, AU_PER_EARTH_RADIUS = 6_378.1 / AU_KM;
export const MERCURY_ORBIT_AU = 0.387;
//small discs get a ring, not enlarged
export const MARKER_BELOW_PX = 1.5;

const RADIANS = Math.PI / 180, TURN = 2 * Math.PI;

//orbit and star, all lengths in au
export type OrbitSystem = {
  axisAu: number; eccentricity: number; periodDays: number; periastronDeg: number; inclinationDeg?: number;
  starRadiusAu: number; planetRadiusAu?: number; starTemperatureK?: number; planetTemperatureK?: number;
  assumed: { circular: boolean; edgeOn: boolean; periastron: boolean };
};

//orbit view draws, null if data missing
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

//solve kepler equation for eccentric anomaly
export function eccentricAnomaly(mean: number, eccentricity: number): number {
  const wrapped = mean - TURN * Math.floor((mean + Math.PI) / TURN);
  //newton from pi converges for any eccentricity
  let E = eccentricity < .8 ? wrapped : wrapped < 0 ? -Math.PI : Math.PI;
  for (let step = 0; step < 60; step++) {
    const change = (E - eccentricity * Math.sin(E) - wrapped) / (1 - eccentricity * Math.cos(E));
    E -= change;
    if (Math.abs(change) < 1e-13) break;
  }
  return E + (mean - wrapped);
}

//angle from periastron seen from star
export function trueAnomaly(E: number, eccentricity: number): number {
  return 2 * Math.atan2(Math.sqrt(1 + eccentricity) * Math.sin(E / 2), Math.sqrt(1 - eccentricity) * Math.cos(E / 2));
}

export type Vector = [number, number, number];

//orbit point, star at origin
function orbitPoint(system: OrbitSystem, E: number): Vector {
  const { axisAu: a, eccentricity: e } = system, w = system.periastronDeg * RADIANS;
  const x = a * (Math.cos(E) - e), y = a * Math.sqrt(1 - e * e) * Math.sin(E);
  return [x * Math.cos(w) - y * Math.sin(w), x * Math.sin(w) + y * Math.cos(w), 0];
}

//mean anomaly at mid transit
function transitMeanAnomaly(system: OrbitSystem) {
  const e = system.eccentricity, nu = Math.PI / 2 - system.periastronDeg * RADIANS;
  const E = 2 * Math.atan2(Math.sqrt(1 - e) * Math.sin(nu / 2), Math.sqrt(1 + e) * Math.cos(nu / 2));
  return E - e * Math.sin(E);
}

//eccentric anomaly days after mid transit
export function anomalyAt(system: OrbitSystem, days: number): number {
  return eccentricAnomaly(transitMeanAnomaly(system) + TURN * days / system.periodDays, system.eccentricity);
}

//planet position in au after mid transit
export function planetPosition(system: OrbitSystem, days: number): Vector {
  return orbitPoint(system, anomalyAt(system, days));
}

//closed orbit path at even steps
export function orbitPath(system: OrbitSystem, steps = 512): Vector[] {
  return Array.from({ length: steps + 1 }, (_, index) => orbitPoint(system, TURN * index / steps));
}

//finer steps near planet keep line smooth
export function orbitPathNear(system: OrbitSystem, E: number, scale: number, steps = 512, pixels = .25): Vector[] {
  const even = TURN / steps, radius = Math.max(system.axisAu * scale, 1);
  //chord strays from its arc
  const fine = Math.min(even, Math.sqrt(8 * pixels / radius));
  const offsets: number[] = [];
  for (let at = fine, step = fine; at < Math.PI; step = Math.min(even, step * 1.6), at += step) offsets.push(at);
  const angles = [...offsets.map(offset => -offset).reverse(), 0, ...offsets];
  const points = angles.map(angle => orbitPoint(system, E + angle));
  points.push(orbitPoint(system, E + Math.PI));
  points.unshift(points[points.length - 1]);
  return points;
}

//closed circle in orbital plane
export function ringPath(radiusAu: number, steps = 256): Vector[] {
  return Array.from({ length: steps + 1 }, (_, index) => { const angle = TURN * index / steps; return [radiusAu * Math.cos(angle), radiusAu * Math.sin(angle), 0]; });
}

//viewer azimuth and elevation in radians
export type Camera = { azimuth: number; elevation: number };
export type CameraBasis = { right: Vector; up: Vector; toward: Vector };

//screen right, up and toward viewer
export function cameraBasis({ azimuth, elevation }: Camera): CameraBasis {
  const ca = Math.cos(azimuth), sa = Math.sin(azimuth), ce = Math.cos(elevation), se = Math.sin(elevation);
  return { right: [-ca, -sa, 0], up: [se * sa, -se * ca, ce], toward: [-sa * ce, ca * ce, se] };
}

//camera on earth line of sight
export function earthCamera(inclinationDeg: number): Camera {
  return { azimuth: 0, elevation: (inclinationDeg - 90) * RADIANS };
}

const dot = (a: Vector, b: Vector) => a[0] * b[0] + a[1] * b[1] + a[2] * b[2];

//point seen by camera, no perspective
export function viewPoint(point: Vector, basis: CameraBasis) {
  return { x: dot(point, basis.right), y: dot(point, basis.up), depth: dot(point, basis.toward) };
}

//canvas pixels for a viewed point
export function screenPoint(viewed: { x: number; y: number }, centre: { x: number; y: number }, scale: number, cx: number, cy: number) {
  return { x: cx + (viewed.x - centre.x) * scale, y: cy - (viewed.y - centre.y) * scale };
}

//true radius disc, ring marker when tiny
export function discRule(radiusAu: number, scale: number) {
  const radius = radiusAu * scale;
  return { radius, marker: radius < MARKER_BELOW_PX };
}

//pixels per au to fit extent
export function fitScale(extentAu: number, width: number, height: number, fill = .86) {
  return Math.max(1, Math.min(width, height)) / 2 * fill / extentAu;
}

//farthest distance planet gets from star
export const apoapsis = (system: OrbitSystem) => system.axisAu * (1 + system.eccentricity);

//planet sky position and near side flag
export function skyPosition(system: OrbitSystem, days: number) {
  const viewed = viewPoint(planetPosition(system, days), cameraBasis(earthCamera(system.inclinationDeg ?? 90)));
  return { x: viewed.x / system.starRadiusAu, y: viewed.y / system.starRadiusAu, inFront: viewed.depth >= 0 };
}

//transit contacts, length and impact parameter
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

//playback speeds in hours per second
export const SPEED_STEPS = [1 / 60, 1 / 12, .25, .5, 1, 2, 3, 6, 12, 24, 48, 120, 240, 720, 2400, 8766, 43_830, 175_320, 876_600];

//fastest speed that stays watchable
export function speedFor(hours: number, seconds: number): number {
  let index = 0;
  for (let next = 1; next < SPEED_STEPS.length; next++) if (hours / SPEED_STEPS[next] >= seconds) index = next;
  return index;
}

//playback speed in plain words
export function speedLabel(hoursPerSecond: number): string {
  const [amount, unit] = hoursPerSecond < 1 ? [hoursPerSecond * 60, "minute"] : hoursPerSecond < 24 ? [hoursPerSecond, "hour"]
    : hoursPerSecond < 8766 ? [hoursPerSecond / 24, "day"] : [hoursPerSecond / 8766, "year"];
  const rounded = Math.round(amount * 10) / 10;
  return `1 second = ${rounded.toLocaleString("en-US")} ${unit}${rounded === 1 ? "" : "s"}`;
}

//width of picture in au
export function viewWidthLabel(width: number, scale: number): string {
  return `View is ${significant(width / scale, 2)} au wide`;
}

//orbit facts as label value pairs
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
