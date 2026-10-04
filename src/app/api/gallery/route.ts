import { NextResponse } from "next/server";
import { query } from "@/lib/db";
import type { PublicContribution } from "@/lib/gallery";
import type { AavsoSubmission, Artifact } from "@/lib/jobs";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

type GalleryRow = {
  id: string;
  target: string | null;
  telescope: string | null;
  observed_at: string | null;
  frame_count: number | null;
  artifacts: Artifact[] | null;
  submission: AavsoSubmission | null;
  observer_code: string | null;
};

function aavsoUrl(value: string | undefined) {
  if (!value) return null;
  try {
    const url = new URL(value);
    return url.protocol === "https:" && ["apps.aavso.org", "app.aavso.org"].includes(url.hostname)
      ? url.toString()
      : null;
  } catch {
    return null;
  }
}

function recordLabel(receiptUrl: string) {
  const match = new URL(receiptUrl).pathname.match(/\/(?:g|d)\/(\d+)\/?$/);
  return match ? `AAVSO RECORD ${match[1]}` : "AAVSO SUBMISSION";
}

function aavsoSearchUrl(observerCode: string, target: string, observedAt: string | null) {
  const params = new URLSearchParams({ search: "true", obscode: observerCode, exoplanet_name: target });
  const observed = observedAt?.slice(0, 10);
  if (observed && /^\d{4}-\d{2}-\d{2}$/.test(observed)) {
    params.set("start_date", observed);
    const end = new Date(`${observed}T00:00:00Z`);
    end.setUTCDate(end.getUTCDate() + 1);
    params.set("end_date", end.toISOString().slice(0, 10));
  }
  return `https://apps.aavso.org/exosite/?${params.toString()}`;
}

export async function GET() {
  try {
    const result = await query<GalleryRow>(
      `SELECT j.id, j.target, j.telescope, j.observed_at, j.frame_count,
              j.artifacts, j.submission, u.observer_code
         FROM jobs j
         JOIN users u ON u.id = j.user_id
        WHERE j.state = 'succeeded'
          AND j.submission->>'state' = 'submitted'
          AND u.observer_code IS NOT NULL
        ORDER BY j.updated_at DESC
        LIMIT 100`,
    );

    const contributions = result.rows.flatMap((row): PublicContribution[] => {
      const directUrl = aavsoUrl(row.submission?.receiptUrl);
      const hasPlot = (row.artifacts ?? []).some((artifact) =>
        artifact.kind === "plot" && /\.(?:png|jpe?g)$/i.test(artifact.name),
      );
      const observerCode = row.observer_code?.trim().toUpperCase();
      const target = row.target?.trim();
      if (!hasPlot || !observerCode || !target) return [];
      const receiptUrl = directUrl ?? aavsoSearchUrl(observerCode, target, row.observed_at);
      return [{
        id: row.id,
        target,
        telescope: row.telescope,
        observedAt: row.observed_at,
        frameCount: row.frame_count,
        observerCode,
        secondaryObserverCode: null,
        submittedAt: row.submission?.submittedAt ?? null,
        receiptUrl,
        sourceUrl: null,
        plotUrl: `/api/gallery/${encodeURIComponent(row.id)}/plot`,
        recordLabel: directUrl ? recordLabel(directUrl) : "AAVSO SUBMISSION",
        directRecord: Boolean(directUrl),
        source: "exoplanet-world",
      }];
    });

    return NextResponse.json(
      { contributions },
      { headers: { "Cache-Control": "public, max-age=30, stale-while-revalidate=300" } },
    );
  } catch {
    return NextResponse.json(
      { error: "Could not load the public archive." },
      { status: 500, headers: { "Cache-Control": "no-store" } },
    );
  }
}
