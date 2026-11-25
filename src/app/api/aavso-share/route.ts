import { NextResponse } from "next/server";
import { query } from "@/lib/db";
import { aavsoRecordCount } from "@/lib/worker";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

type Share = { percent: number; ours: number; records: number; since: string };
let saved: { share: Share; at: number } | null = null;

/** Exoplanet World's part of the records AAVSO has received since our first submission. */
export async function GET() {
  try {
    if (!saved || Date.now() - saved.at > 10 * 60_000) {
      const count = await aavsoRecordCount();
      const result = await query<{ ours: string }>(
        `SELECT count(DISTINCT id) AS ours FROM (
           SELECT (regexp_match(submission->>'receiptUrl', '/exosite/g/(\\d+)'))[1]::int AS id
           FROM jobs WHERE submission->>'state' = 'submitted'
         ) receipts WHERE id BETWEEN $1 AND $2 AND NOT (id = ANY($3::int[]))`,
        [count.first, count.through, count.excluded]);
      const ours = Number(result.rows[0]?.ours ?? 0);
      if (!ours || count.records < ours) throw new Error("No share to report.");
      saved = { share: { percent: Math.round(ours / count.records * 100), ours, records: count.records, since: "2026-10-09" }, at: Date.now() };
    }
    return NextResponse.json(saved.share, { headers: { "Cache-Control": "public, max-age=600" } });
  } catch {
    if (saved) return NextResponse.json(saved.share, { headers: { "Cache-Control": "no-store" } });
    return NextResponse.json({ error: "Share unavailable." }, { status: 503, headers: { "Cache-Control": "no-store" } });
  }
}
