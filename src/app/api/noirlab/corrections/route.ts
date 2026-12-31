import { claimCorrections } from "@/lib/noirlab-delivery";
import { jsonBody } from "@/lib/request-body";
import { assertSameOrigin, requireUser } from "@/lib/session";

export async function POST(request: Request) {
  try {
    assertSameOrigin(request);
    const user = await requireUser();
    const body = await jsonBody(request, 512);
    if (body?.owner !== user.id || typeof body.revision !== "string" || typeof body.device !== "string")
      return new Response(null, { status: 400 });
    const claimed = await claimCorrections(user.id, body.revision, body.device, body.received === true);
    return Response.json({ claimed });
  } catch (error) {
    if (error instanceof Response) return error;
    return new Response(null, { status: 503 });
  }
}
