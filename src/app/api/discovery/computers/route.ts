import { discoveryComputers } from "@/lib/discovery-computers";
export const runtime = "nodejs";
export const dynamic = "force-dynamic";
export async function GET(request: Request) { return discoveryComputers(request); }
