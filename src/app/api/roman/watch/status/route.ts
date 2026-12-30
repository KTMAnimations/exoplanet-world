import { jsonBody } from "@/lib/request-body";
import { acceptReport } from "@/lib/roman-watch-report";

export const runtime = "nodejs";

// Server-to-server status only. A workspace grant cannot publish a report.
export async function POST(request: Request) {
  const signature = request.headers.get("X-Roman-Report") ?? "";
  if (!/^[0-9a-f]{64}$/.test(signature)) return new Response(null, { status: 403 });
  try {
    const report = await jsonBody(request, 4096);
    return new Response(null, { status: acceptReport(report, signature) ? 204 : 403 });
  } catch (error) {
    return new Response(null, { status: error instanceof Response ? error.status : 400 });
  }
}
