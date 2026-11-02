// TransitLab-inspired educational geometry; independent of EXOTIC's fitted model.
export type LimbDarkening = { law: "claret"; coefficients: [number, number, number, number]; filter?: string | null };
export type TransitGeometry = { radiusRatio: number; scaledAxis: number; inclination: number; u1: number; u2: number; limbDarkening?: LimbDarkening | null };
export type TransitPoint = { phase: number; flux: number };
const clamp = (value: number) => Math.max(-1, Math.min(1, value));

export function limbIntensity(mu: number, model: Pick<TransitGeometry, "u1" | "u2" | "limbDarkening">) {
  return model.limbDarkening ? 1-model.limbDarkening.coefficients.reduce((sum, coefficient, index) => sum+coefficient*(1-mu**((index+1)/2)), 0)
    : 1-model.u1*(1-mu)-model.u2*(1-mu)**2;
}

export function savedTransitFlux(phase: number, curve: TransitPoint[]): number | null {
  if (curve.length < 2 || phase < curve[0].phase || phase > curve[curve.length-1].phase) return null;
  let left = 0, right = curve.length-1;
  while (right-left > 1) { const mid = (left+right) >>> 1; if (curve[mid].phase <= phase) left=mid; else right=mid; }
  const a = curve[left], b = curve[right];
  return a.flux+(b.flux-a.flux)*(phase-a.phase)/(b.phase-a.phase);
}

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

export function limbDarkenedFlux(z: number, k: number, u1: number, u2: number, limbDarkening?: LimbDarkening | null): number {
  if (!limbDarkening && u1 === 0 && u2 === 0) return uniformTransitFlux(z, k);
  if (z >= 1+k) return 1;
  // Midpoint annular integration for the geometry illustration. Saved EXOTIC
  // curves use the native model samples directly instead of this approximation.
  // Annuli span only the radii the planet covers, so they move with it; fixed
  // annuli made small planets' curves ripple. The unobscured total is exact.
  const total = limbDarkening ? 1-limbDarkening.coefficients.reduce((sum, coefficient, index) => sum+coefficient*(index+1)/(index+5), 0)
    : 1-u1/3-u2/6;
  const inner = Math.max(0, z-k), width = Math.min(1, z+k)-inner, steps = 256;
  let blocked = 0;
  for (let i=0; i<steps; i++) {
    const r = inner+width*(i+.5)/steps, mu = Math.sqrt(1-r*r);
    let fraction = 0;
    if (r+z <= k) fraction = 1;
    else if (z > 0 && Math.abs(r-z) < k) fraction = Math.acos(clamp((r*r+z*z-k*k)/(2*r*z)))/Math.PI;
    blocked += limbIntensity(mu, {u1, u2, limbDarkening})*2*r*fraction;
  }
  return 1-blocked*width/steps/total;
}

export function transitPosition(phase: number, model: TransitGeometry) {
  const angle = 2*Math.PI*phase;
  const x = model.scaledAxis*Math.sin(angle);
  const y = model.scaledAxis*Math.cos(angle)*Math.cos(model.inclination*Math.PI/180);
  const inFront = Math.cos(angle) >= 0;
  return { x, y, flux: inFront ? limbDarkenedFlux(Math.hypot(x,y), model.radiusRatio, model.u1, model.u2, model.limbDarkening) : 1 };
}

export function validTransitGeometry(model: TransitGeometry) {
  const validLimb = model.limbDarkening
    ? model.limbDarkening.coefficients.length === 4 && model.limbDarkening.coefficients.every(Number.isFinite)
      // Native reports round each of four coefficients to three decimals,
      // allowing up to .002 intensity error at the extreme limb.
      && Array.from({length:101}, (_, index) => limbIntensity(index/100, model)).every(value => value >= -.00200001 && value <= 1.00200001)
    : Number.isFinite(model.u1) && Number.isFinite(model.u2) && model.u1 >= 0 && model.u2 >= 0 && model.u1+model.u2 <= 1;
  return [model.radiusRatio, model.scaledAxis, model.inclination].every(Number.isFinite) && model.radiusRatio > 0 && model.radiusRatio <= .5
    && model.scaledAxis > 1+model.radiusRatio && model.scaledAxis <= 100
    && model.inclination >= 0 && model.inclination <= 90 && validLimb;
}
