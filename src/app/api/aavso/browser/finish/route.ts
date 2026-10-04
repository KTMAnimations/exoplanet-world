import { NextResponse } from "next/server";
import { aavsoBrowserSession, browserRouteError } from "@/lib/aavso-browser";
import { query } from "@/lib/db";
import { assertSameOrigin, requireUser } from "@/lib/session";
import { connectedBrowserRequest } from "@/lib/submission";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";
export const maxDuration = 180;

type ConnectedProfile = { observerCode: string; observer: unknown; equipment: unknown; setup: { siteId: string; equipmentId: string; siteName: string; equipmentName: string } | null };

export async function POST(request: Request) {
  try {
    assertSameOrigin(request);
    const user = await requireUser();
    const session = await aavsoBrowserSession(user.id);
    if (!session) return NextResponse.json({ error: "Connect your AAVSO browser." }, { status: 428 });
    const body = await request.json() as { jobId?: unknown };
    const jobId = typeof body.jobId === "string" ? body.jobId : null;
    if (jobId) {
      const job = await query<{ id: string }>("SELECT id FROM jobs WHERE id = $1 AND user_id = $2 AND state IN ('ready','succeeded')", [jobId, user.id]);
      if (!job.rows[0]) return NextResponse.json({ error: "Upload and inspect your ZIP first." }, { status: 404 });
    }
    const response = await connectedBrowserRequest(`/${session}/finish`, {
      method: "POST",
      body: JSON.stringify({ owner_id: user.id, job_id: jobId }),
    }, 150_000);
    const profile = await response.json() as ConnectedProfile;
    if (!/^[A-Z0-9-]{2,16}$/.test(profile.observerCode)) throw new Error("Invalid observer code");
    const saved = { observer: profile.observer, equipment: profile.equipment, setup: profile.setup, verifiedAt: new Date().toISOString() };
    await query("UPDATE users SET observer_code = $2, aavso_profile = $3::jsonb, updated_at = now() WHERE id = $1", [user.id, profile.observerCode, JSON.stringify(saved)]);
    return NextResponse.json({ connected: true, observerCode: profile.observerCode, setup: profile.setup }, { headers: { "Cache-Control": "no-store" } });
  } catch (error) {
    return browserRouteError(error);
  }
}
