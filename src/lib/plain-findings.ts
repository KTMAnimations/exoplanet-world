/** Plain words for the worker's check findings. Reports and exports keep the original
 * wording; pages show these. Text without a match passes through unchanged. */

const plural = (count: string, word: string) => `${count} ${word}${count === "1" ? "" : "s"}`;

/** LEO-Vetter's light-curve test messages, as the worker lists them. */
const vetting: Record<string, string> = {
  "signal too weak": "the dip is too weak to trust",
  "not enough valid transits": "too few usable transits",
  "bad transit shape": "the dip does not have a transit's shape",
  "events not unique in phased light curve": "other dips in the folded light curve are as deep",
  "events not unique in local light curve": "similar dips sit next to each transit",
  "inconsistent transit depths": "the transits differ in depth",
  "dominated by single event": "one transit makes most of the signal",
  "bad transit model fit": "a transit model fits poorly",
  "sinusoidal variations": "the star brightens and dims smoothly at this period",
  "unphysical transit orbit": "the transit's length does not fit an orbit around this star",
  "asymmetric events": "the dips are lopsided",
  "inconsistent transit snrs": "the transits differ in strength",
  "too many transits near gaps": "too many transits sit next to data gaps",
  "odd-even transit differences": "alternate transits differ in depth, as a binary's do",
  "v-shaped events": "V-shaped dips, as a grazing binary makes",
  "radius too large": "too big for a planet",
  "significant secondary": "a second dip halfway between transits, as a binary makes",
  "off-target": "the dip comes from another star",
};

const timingReasons: Record<string, string> = {
  "too few transits to fit": "too few transits to measure them",
  "period ambiguous": "more than one period fits",
  "timing fit failed": "measuring them failed",
};

const sentence = (text: string) => text.charAt(0).toUpperCase() + text.slice(1);

const rules: [RegExp, string | ((...groups: string[]) => string)][] = [
  // Catalogs
  [/^Known candidate$/, "Known TESS candidate"],
  [/^Literature review and planet validation remain\.$/, "Passed every automatic check. Next: look for papers on this star, then confirm it is a planet."],
  // Which star dims
  [/^Centroid test passed$/, "The dip is centred on the target star"],
  [/^Signal may come from a nearby star\.$/, "The dip is off-centre: a nearby star may cause it."],
  [/^Image cutouts too large to check\.$/, "The TESS images are too large to check."],
  [/^Transit source could not be located\.$/, "Could not tell which star dims."],
  [/^No sector has a sufficiently measured transit for source localisation; more photometry is needed\.$/, "The dip is too weak in each sector to tell which star dims."],
  [/^Transit measurements are needed before checking the signal location\.$/, "Needs transit measurements first."],
  [/^Source checks unavailable\.$/, "Could not check which star dims."],
  [/^Skipped after a failed transit check\.$/, "Not checked: the dip failed a light-curve check."],
  [/^Stellar coordinates unavailable\.$/, "The star's position is unknown."],
  // Nearby stars
  [/^No nearby star bright enough\.$/, "No nearby star is bright enough to cause the dip."],
  [/Blend of (\d+) Gaia stars within 2″\./, n => `${n} stars within 2″ blend with the target.`],
  [/(\d+) possible sources?, all cleared\./, n => `${plural(n, "nearby star")} could cause the dip; all ruled out.`],
  [/(\d+) possible sources?, (\d+) cleared\./, (n, m) => `${plural(n, "nearby star")} could cause the dip; ${m} ruled out.`],
  [/(\d+) within 1 TESS pixel\./, n => `${n} within one TESS pixel (21″).`],
  [/Gaia list truncated\./, "More stars not listed."],
  [/RUWE (\d+(?:\.\d+)?)\./, ruwe => `The target may be a double star (Gaia RUWE ${ruwe}).`],
  [/Gaia DR3 \d+ \((\d+)″\) dims in transit \((ZTF|Rubin)\)\./, (separation, survey) => `A star ${separation}″ away dims at transit times in ${survey} images.`],
  [/^Depth or brightness unknown\.$/, "The dip depth or star brightness is unknown."],
  // Known variable stars
  [/^None at this period\.$/, "None nearby at this period."],
  [/^Known planet (.+) at 0″ \(\w+\)\./, name => `Known planet ${name}.`],
  [/^Known planet (.+) at (\d+)″ \(\w+\)\./, (name, separation) => `Known planet ${name}, ${separation}″ away.`],
  [/^\S+ (eclipsing binary|variable) (.+) at (\d+)″, (same|[\d/]+×) period\./, (kind, name, separation, ratio) =>
    `Known ${kind} ${name}${separation === "0" ? "" : `, ${separation}″ away,`} ${ratio === "same" ? "at this period" : `at ${ratio} this period`}.`],
  // Archived LCO images
  [/^(\d+) frames? in transit on (\d+) nights?(?:, (\d+) with baseline)?\./, (frames, nights, baseline) =>
    `${plural(frames, "image")} taken during transits on ${plural(nights, "night")}${baseline ? `, ${baseline} with time before and after` : ""}.`],
  [/^(\d+) nights? may overlap; timing too uncertain\./, nights => `${plural(nights, "night")} of images may cover a transit; predicted times too uncertain to tell.`],
  [/^None in transit \((\d+) cover the star\)\./, frames => `${plural(frames, "image")} of the star, none during a transit.`],
  [/^None cover the star\./, "No images of the star."],
  [/List truncated\./, "More not listed."],
  // Transit times
  [/^No usable timing errors; (.+)\.$/, reason => `No transit-time uncertainties published, and ${timingReasons[reason] ?? reason}.`],
  [/^SPOC publishes no usable timing uncertainties, and too few measured transits for a joint timing fit\.$/, "The TESS pipeline publishes no transit-time uncertainties, and there are too few transits to measure them."],
  [/^Timing off by up to ([\d.]+) h; depths may be too shallow\.$/, hours => `Transits fall up to ${hours} h from the predicted times, or are too shallow to time.`],
  [/^Timing fit favors a period alias \(([\d.]+) d\); selected event identity remains unresolved\.$/, period => `The transits fit a ${period} d period better; which period is right is unclear.`],
  [/^Timing matches the measured fit \(P = (.+) d\)\.$/, period => `Transits arrive on time (period ${period} d).`],
  [/^Timing precise enough\.$/, "Predicted transit times are precise enough."],
  [/^Timing uncertainties unavailable\.$/, "No transit-time uncertainties published."],
  [/^Timing too uncertain\.$/, "Predicted transit times are too uncertain."],
  [/^More observations needed$/, "More transits needed to refine the period"],
  [/^Period refined$/, "Period refined with more data"],
  [/^Period remains ambiguous$/, "More than one period fits"],
  [/^A bounded epoch\/period covariance is required\.$/, "Transit times cannot be predicted until the period's uncertainty is measured."],
  // Survey screening
  [/^Frozen covariance review score passed$/, "Passed the automated review"],
  [/^Frozen covariance review score did not pass$/, "Did not pass the automated review"],
  [/^Covariance score unavailable; original flux checks retained$/, "Review score unavailable; light-curve tests kept"],
  [/^Catalog period or harmonic match$/, "A catalogued signal has this period"],
  [/^Source verification needed$/, "Which star dims is unchecked"],
  [/^Flux checks incomplete$/, "Light-curve tests incomplete"],
  // Light-curve tests and other checks
  [/^Stellar properties missing$/, "The star's size and temperature are unknown"],
  [/^Binary evidence needs a separate companion assessment; single-star validation assumptions are unqualified\.$/, "Signs of a companion star, which these single-star checks do not cover."],
  [/^No timing uncertainty\.$/, "Needs transit-time uncertainties."],
  [/^Timing too uncertain for ZTF\.$/, "Predicted transit times too uncertain for ZTF."],
  [/^Outside ZTF sky\.$/, "ZTF does not cover this star."],
  [/^Requires a private investigation owned by the authorized Rubin account\.$/, "Only for the Rubin account's own investigations."],
];

/** One finding in plain words. */
export function plainFinding(text: string | null | undefined): string {
  if (!text) return "";
  let result = text;
  for (const [pattern, replacement] of rules) {
    result = result.replace(pattern, (_match, ...groups) => typeof replacement === "string" ? replacement : replacement(...groups.filter(group => typeof group === "string" || group === undefined)));
  }
  // Light-curve test messages, alone or joined by "; ".
  const parts = result.replace(/\.$/, "").split("; ");
  if (parts.every(part => vetting[part.toLowerCase()])) result = sentence(parts.map(part => vetting[part.toLowerCase()]).join("; ")) + (result.endsWith(".") ? "." : "");
  return result;
}
