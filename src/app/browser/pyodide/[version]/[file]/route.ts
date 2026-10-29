import { scienceRuntimeAsset } from "@/lib/science-runtime-asset";

export const runtime = "nodejs";
/** Existing downloaded helpers still request gzip files and verify the decoded bytes. */
export async function GET(request: Request, context: { params: Promise<{ version: string; file: string }> }) {
  const { version, file } = await context.params;
  if (!file.endsWith(".gz")) return new Response("Runtime asset not found", { status: 404 });
  return scienceRuntimeAsset(request, version, file.slice(0, -3), true);
}
