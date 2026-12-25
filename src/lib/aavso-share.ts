import { query } from "@/lib/db";
import { aavsoRecordCount } from "@/lib/worker";

export type AavsoShare = { percent: number; ours: number; records: number; since: string };
let saved: { share: AavsoShare; at: number } | null = null;

//share of aavso records, cached five minutes
export async function aavsoShare(): Promise<AavsoShare | null> {
  if (saved && Date.now() - saved.at <= 5 * 60_000) return saved.share;
  try {
    const receipts = `SELECT (regexp_match(submission->>'receiptUrl', '/exosite/g/(\\d+)'))[1]::int AS id
      FROM jobs WHERE submission->>'state' = 'submitted'`;
    const newest = await query<{ id: number | null }>(`SELECT max(id) AS id FROM (${receipts}) receipts`);
    //newest record lets worker count up
    const count = await aavsoRecordCount(newest.rows[0]?.id ?? undefined);
    const result = await query<{ ours: string }>(
      `SELECT count(DISTINCT id) AS ours FROM (${receipts}) receipts WHERE id BETWEEN $1 AND $2 AND NOT (id = ANY($3::int[]))`,
      [count.first, count.through, count.excluded]);
    const ours = Number(result.rows[0]?.ours ?? 0);
    if (!ours || count.records < ours) throw new Error("No share to report.");
    saved = { share: { percent: Math.round(ours / count.records * 100), ours, records: count.records, since: "2026-10-09" }, at: Date.now() };
    return saved.share;
  } catch { return saved?.share ?? null; }
}
