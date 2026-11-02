import styles from "./discovery.module.css";

/** Names these pages cannot avoid, for readers who know light curves but not the catalogs. */
const TERMS = {
  TIC: "TESS Input Catalog: every star's number, as in TIC 63898957.",
  TOI: "TESS Object of Interest: a planet candidate the TESS team announced, as in TOI-261.01. Confirmed planets keep the name or get one like WASP-159 b.",
  CTOI: "Community TOI: a candidate submitted by someone outside the TESS team.",
  TCE: "Threshold Crossing Event: a signal the TESS pipeline found automatically. Most never become TOIs.",
  SPOC: "NASA's TESS pipeline (with QLP, the other one) that makes the light curves and searches them for transits.",
  Sector: "One 27-day stretch of TESS observing; S12 is sector 12.",
  "PDCSAP · SAP": "The same light curve with and without the pipeline's correction for spacecraft effects. A real dip shows in both.",
  BTJD: "Time in days; BTJD = BJD − 2,457,000. BJD is timed as seen from the Solar System's centre.",
  T: "Brightness in TESS's band (magnitude); smaller is brighter.",
  ppm: "Parts per million of the star's light; 10,000 ppm is 1%.",
  "SNR · MES · σ": "How far the signal stands above the noise; above about 7 is unlikely to be chance. MES is the pipeline's version.",
  β: "How much slow wiggles inflate the noise; SNR here is already divided by it.",
  "R⊕ · R☉": "Earth's and the Sun's radius.",
  "Odd · Even": "Alternate transits drawn separately. Unequal depths mean two stars eclipsing at twice the period.",
  "Phase 0.5": "Halfway between transits, where a binary's second eclipse would appear.",
  Centroid: "The centre of the light. If it moves during the dip, a nearby star is dimming.",
  Gaia: "ESA's star catalog (DR3), used to list nearby stars. RUWE above 1.4 hints the star is double.",
  "VSX · ASAS-SN · ZTF": "Surveys and catalogs of known variable stars; ZTF's images can show which nearby star dims.",
  SIMBAD: "A database of published information on each star.",
  "TESS EB catalog": "Villanova's catalog of eclipsing binaries TESS observed, with a newer one from full-frame images. It also lists some transiting planets, so a listing alone does not rule a planet out.",
  ExoFOP: "The TESS follow-up website: each star's TOIs, observations and notes.",
  ADS: "NASA's index of astronomy papers.",
  LCO: "Las Cumbres Observatory, a global telescope network whose archived images may already cover a transit.",
  Ephemeris: "A transit's period and reference time, which predict the next transits.",
  DECam: "The Dark Energy Camera on the 4-metre Blanco telescope in Chile. Its public images come from NOIRLab's archive.",
  SkyBoT: "A service that lists every catalogued asteroid predicted in a patch of sky at a given time, with how uncertain each position is.",
  MPC: "The Minor Planet Center, which collects asteroid measurements worldwide and assigns names. Nothing here is sent to it automatically.",
  "Known · Unidentified · Uncertain": "Known: one catalogued asteroid fits every exposure. Unidentified: nothing catalogued was nearby; still unconfirmed. Uncertain: a catalogued asteroid may fit but the checks cannot be sure.",
  "″ · ″/hour": "Arcseconds, a sky angle (the Moon is about 1,800″ across), and motion in arcseconds per hour.",
  "Fit residual": "How far the measured positions scatter from a straight, steady path; small means a clean track.",
} as const;

export type Term = keyof typeof TERMS;

export function Terms({ terms }: { terms: readonly Term[] }) {
  return <details className={styles.methods}><summary>Terms</summary>
    <dl className={styles.terms}>{terms.map(term => <div key={term}><dt>{term}</dt><dd>{TERMS[term]}</dd></div>)}</dl>
  </details>;
}
