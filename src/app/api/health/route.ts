import { NextResponse } from "next/server";

export function GET() {
  return NextResponse.json({
    service: "transitbridge-web",
    status: "ok",
    time: new Date().toISOString(),
  });
}
