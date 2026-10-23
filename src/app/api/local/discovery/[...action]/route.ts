import { localDiscovery } from "@/lib/discovery-computers";
export const runtime = "nodejs";
export const dynamic = "force-dynamic";
export const maxDuration = 180;
export async function POST(request: Request, context: { params: Promise<{ action: string[] }> }) {
  return localDiscovery(request, (await context.params).action);
}
