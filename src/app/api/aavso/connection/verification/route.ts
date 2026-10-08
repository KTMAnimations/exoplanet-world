import { verificationAction, verificationFrame } from "@/lib/aavso-verification";
export const runtime = "nodejs";
export const dynamic = "force-dynamic";
export async function GET() { return verificationFrame(false); }
export async function POST(request: Request) { return verificationAction(request, false); }
