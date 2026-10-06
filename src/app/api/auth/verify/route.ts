import { NextResponse } from "next/server";

export async function POST() {
  return NextResponse.json({ error: "Sign in with your AAVSO account." }, { status: 410 });
}
