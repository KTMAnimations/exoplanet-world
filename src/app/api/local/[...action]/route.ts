import { handleLocalRequest } from "@/lib/local-runner-server";
export const runtime = "nodejs";
export const dynamic = "force-dynamic";
export const maxDuration = 180;
type Context = { params: Promise<{ action: string[] }> };
async function handle(request: Request, context: Context) {
  return handleLocalRequest(request, (await context.params).action);
}
export const GET = handle;
export const POST = handle;
export const DELETE = handle;
