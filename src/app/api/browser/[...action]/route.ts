import { handleBrowserRequest } from "@/lib/local-runner-server";
export const dynamic = "force-dynamic";
export const runtime = "nodejs";
export async function POST(request: Request, context: { params: Promise<{ action: string[] }> }) {
  return handleBrowserRequest(request, (await context.params).action);
}
export const GET = POST;
export const DELETE = POST;
