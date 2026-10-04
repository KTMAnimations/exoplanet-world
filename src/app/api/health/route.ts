import { NextResponse } from "next/server";
import { query } from "@/lib/db";
import { workerHealth } from "@/lib/worker";

export const dynamic = "force-dynamic";

export async function GET() {
  const emailFrom = process.env.EXORELAY_EMAIL_FROM ?? "";
  const emailConfigured = Boolean(process.env.RESEND_API_KEY && emailFrom);
  const checks = {
    database: false,
    worker: false,
    email: emailConfigured,
    emailProduction: emailConfigured && !emailFrom.includes("@resend.dev"),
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
  const healthy = checks.database && checks.worker;
  return NextResponse.json(
    {
      service: "exorelay-web",
      status: healthy ? "ok" : "degraded",
      checks,
      time: new Date().toISOString(),
    },
    { status: healthy ? 200 : 503 },
  );
}
