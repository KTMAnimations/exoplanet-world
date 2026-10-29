import { scienceRuntimeAsset } from "@/lib/science-runtime-asset";

export const runtime = "nodejs";
export async function GET(request: Request, context: { params: Promise<{ version: string; file: string }> }) {
  const { version, file } = await context.params;
  return scienceRuntimeAsset(request, version, file);
}
