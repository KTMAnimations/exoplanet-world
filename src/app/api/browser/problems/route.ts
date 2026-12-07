import { NextResponse } from "next/server";
import { jsonBody } from "@/lib/request-body";
import { assertSameOrigin, requireUser } from "@/lib/session";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const LIMIT = 30, WINDOW_MS = 10 * 60 * 1000;
const recent = new Map<string, number[]>();

const text = (value: unknown, length: number) => typeof value === "string" ? value.slice(0, length) : undefined;
const flat = (value: unknown): Record<string, string | number | boolean | null> | undefined => {
  if (!value || typeof value !== "object" || Array.isArray(value)) return undefined;
  const entries = Object.entries(value).slice(0, 40).flatMap(([key, item]) =>
    typeof item === "number" && Number.isFinite(item) || typeof item === "boolean" || item === null ? [[key.slice(0, 40), item] as const]
      : typeof item === "string" ? [[key.slice(0, 40), item.slice(0, 300)] as const] : []);
  return Object.fromEntries(entries);
};

/** A problem a signed-in browser ran into, written to the service log so a failure seen only on one computer can be diagnosed. */
export async function POST(request: Request) {
  try {
    assertSameOrigin(request);
    const user = await requireUser();
    const now = Date.now();
    const times = (recent.get(user.id) ?? []).filter(time => now - time < WINDOW_MS);
    if (times.length >= LIMIT) return new NextResponse(null, { status: 204 });
    times.push(now); recent.set(user.id, times);
    if (recent.size > 5000) recent.clear();
    const body = await jsonBody(request) as Record<string, unknown>;
    const jobId = text(body.jobId, 36);
    console.log("client-problem " + JSON.stringify({
      at: new Date(now).toISOString(), user: user.id, kind: text(body.kind, 60), message: text(body.message, 300), detail: text(body.detail, 2000),
      job: jobId && UUID.test(jobId) ? jobId : undefined, log: text(body.log, 4000), page: text(body.page, 200), build: text(body.build, 80),
      agent: text(request.headers.get("user-agent"), 200), context: flat(body.context),
    }));
    return new NextResponse(null, { status: 204 });
  } catch (error) {
    if (error instanceof Response) return NextResponse.json({ error: await error.text() }, { status: error.status });
    return NextResponse.json({ error: "Could not record the problem." }, { status: 500 });
  }
}
