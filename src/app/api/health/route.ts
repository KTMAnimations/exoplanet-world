import { NextResponse } from "next/server";
import { query } from "@/lib/db";
import { workerHealth } from "@/lib/worker";
import { submissionHealth } from "@/lib/submission";

export const dynamic = "force-dynamic";

export async function GET() {
  const checks = {
    database: false,
    worker: false,
    submission: false,
  };
  try {
    await query("SELECT 1");
    checks.database = true;
  } catch {
    checks.database = false;
  }
  try {
    checks.worker = await workerHealth();
  } catch {
    checks.worker = false;
  }
  try {
    checks.submission = await submissionHealth();
  } catch {
    checks.submission = false;
  }
  const healthy = checks.database && checks.worker && checks.submission;
  return NextResponse.json(
    {
      service: "exoplanet-world-web",
      status: healthy ? "ok" : "degraded",
      // The release serving this request. An open page compares it with its own to tell that it is older.
      build: process.env.EXOPLANET_WORLD_BUILD ?? null,
      checks,
      time: new Date().toISOString(),
    },
    { status: healthy ? 200 : 503 },
  );
}
