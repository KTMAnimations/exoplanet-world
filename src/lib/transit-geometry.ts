// TransitLab-inspired educational geometry; independent of EXOTIC's fitted model.
export type TransitGeometry = { radiusRatio: number; scaledAxis: number; inclination: number; u1: number; u2: number };
const clamp = (value: number) => Math.max(-1, Math.min(1, value));

export function uniformTransitFlux(separation: number, radius: number): number {
  const z = Math.abs(separation), k = radius;
  if (k <= 0 || z >= 1+k) return 1;
  if (k >= 1 && z <= k-1) return 0;
  if (z <= 1-k) return 1-k*k;
  const intersection = k*k*Math.acos(clamp((k*k+z*z-1)/(2*k*z)))
    + Math.acos(clamp((1+z*z-k*k)/(2*z)))
    - .5*Math.sqrt(Math.max(0, (1+k-z)*(z+k-1)*(z+1-k)*(z+1+k)));
  return Math.max(0, Math.min(1, 1-intersection/Math.PI));
}

export function limbDarkenedFlux(z: number, k: number, u1: number, u2: number): number {
  if (u1 === 0 && u2 === 0) return uniformTransitFlux(z, k);
  if (z >= 1+k) return 1;
  let total = 0, blocked = 0;
  // Midpoint annular integration of a quadratic limb-darkening profile.
  // Educational approximation, not the nonlinear EXOTIC reduction model.
  for (let i=0; i<128; i++) {
    const r = (i+.5)/128, mu = Math.sqrt(1-r*r);
    const weight = (1-u1*(1-mu)-u2*(1-mu)**2)*r;
    let fraction = 0;
    if (r+z <= k) fraction = 1;
    else if (z > 0 && Math.abs(r-z) < k) fraction = Math.acos(clamp((r*r+z*z-k*k)/(2*r*z)))/Math.PI;
    total += weight; blocked += weight*fraction;
  }
  return 1-blocked/total;
}

export function transitPosition(phase: number, model: TransitGeometry) {
  const angle = 2*Math.PI*phase;
  const x = model.scaledAxis*Math.sin(angle);
  const y = model.scaledAxis*Math.cos(angle)*Math.cos(model.inclination*Math.PI/180);
  const inFront = Math.cos(angle) >= 0;
  return { x, y, flux: inFront ? limbDarkenedFlux(Math.hypot(x,y), model.radiusRatio, model.u1, model.u2) : 1 };
}

export function validTransitGeometry(model: TransitGeometry) {
  return Object.values(model).every(Number.isFinite) && model.radiusRatio > 0 && model.radiusRatio <= .5
    && model.scaledAxis > 1+model.radiusRatio && model.scaledAxis <= 100
    && model.inclination >= 0 && model.inclination <= 90 && model.u1 >= 0 && model.u2 >= 0 && model.u1+model.u2 <= 1;
}
