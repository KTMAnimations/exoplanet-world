import { discoveryComputers } from "@/lib/discovery-computers";
export const runtime = "nodejs";
export const dynamic = "force-dynamic";
export async function POST(request: Request, context: { params: Promise<{ id: string }> }) {
  return discoveryComputers(request, (await context.params).id);
}
