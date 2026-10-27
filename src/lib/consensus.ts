import { binaryRatio } from "./discovery.ts";
import type { CatalogMatch } from "./investigations.ts";
import type { BinaryCatalog } from "./review-curve.ts";

/** What catalogs currently call a signal, in one line: the consensus before any review here.
 * kind is the worker's catalog class; uncategorized says where an unnamed signal came from. */
export function consensusLine(kind: string, { match, binary, uncategorized }: { match?: CatalogMatch | null; binary?: BinaryCatalog | null; uncategorized: string }) {
  const name = match?.name ? ` ${match.name}` : "";
  if (kind === "confirmed") return `Confirmed planet${name}`;
  if (kind === "rejected") return `False positive${name}, as reported`;
  if (kind === "binary") return binary ? `Eclipsing binary (${binary.catalog}: ${binaryPeriod(binary)})` : "Catalogued eclipsing binary";
  if (kind === "unresolved" && match) return match.source === "TOI" ? `TESS candidate${name}: not yet confirmed or ruled out`
    : match.source === "CTOI" ? `Community candidate${name}: not yet a TOI`
    : match.source === "TCE" ? `Uncategorized: ${uncategorized}, also found by the TESS pipeline as${name}` : `Published candidate${name}`;
  if (kind === "unresolved" && match === undefined) return "Known candidate";
  const third = binary && binary.period_ratio == null ? `; the star is a catalogued eclipsing binary at ${binary.period_days.toFixed(4)} d, so this could be a third body` : "";
  return `Uncategorized: ${uncategorized}${third}`;
}

const ratioWords: Record<string, string> = { "1": "this period", "2": "twice this period", "0.5": "half this period", "3": "3× this period" };
/** "1.5772 d, twice this period" */
export const binaryPeriod = (binary: Pick<BinaryCatalog, "period_days" | "period_ratio">) =>
  `${binary.period_days.toFixed(4)} d${binary.period_ratio != null ? `, ${ratioWords[String(binary.period_ratio)] ?? `${binary.period_ratio.toFixed(2)}× this period`}` : ""}`;

/** A binary-catalog entry against a signal's own period. */
export const withRatio = (binary: { catalog: string; period_days: number; url?: string } | null | undefined, period: number | null | undefined): BinaryCatalog | null =>
  binary ? { catalog: binary.catalog, period_days: binary.period_days, url: binary.url ?? "", period_ratio: period ? binaryRatio(binary.period_days, period) : null } : null;
