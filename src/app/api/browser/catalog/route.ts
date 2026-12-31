import { NextResponse } from "next/server";
import { assertSameOrigin, requireUser } from "@/lib/session";
import { allowedBrowserCatalog, browserCatalogCacheControl, downloadPhoenixBatch, validBrowserCatalogQuery, validPhoenixBatch } from "@/lib/browser-catalog";
import { browserGaiaField } from "@/lib/browser-gaia";
export const dynamic = "force-dynamic";
export const runtime = "nodejs";
const limits = new Map<string, { at: number; count: number; active: number }>();

async function relay(request: Request) {
  let release: (() => void) | undefined;
  try {
    const user = await requireUser();
    if (request.method === "POST") assertSameOrigin(request);
    const params = new URL(request.url).searchParams;
    const url = allowedBrowserCatalog(params.get("url") ?? "", request.method);
    if (!url) return NextResponse.json({ error: "This catalogue or model address is not allowed." }, { status: 400 });
    const group = [url.href, ...params.getAll("phoenix")];
    if (group.length > 1 && (request.method !== "GET" || !validPhoenixBatch(group)
      || !group.every(address => allowedBrowserCatalog(address, "GET"))))
      return new Response("Invalid model request", { status: 400 });
    const now = Date.now();
    for (const [key, item] of limits) if (now - item.at > 60_000 && !item.active) limits.delete(key);
    const limit = limits.get(user.id) ?? { at: now, count: 0, active: 0 };
    //per minute count with concurrent download limit
    if (now - limit.at > 60_000) { limit.at = now; limit.count = 0; }
    if (limit.active + group.length > 12 || (limit.count += group.length) > 480 || limits.size > 10000) return NextResponse.json({ error: "Catalogue download limit reached. Try again shortly." }, { status: 429 });
    limit.active += group.length; limits.set(user.id, limit); release = () => { limit.active -= group.length; };
    const length = Number(request.headers.get("content-length") ?? 0);
    if (length > 16000) return new Response("Catalogue query is too large", { status: 413 });
    if (group.length > 1) {
      const signal = AbortSignal.timeout(60_000);
      const batch = await downloadPhoenixBatch(group, (address: string) =>
        fetch(address, { redirect: "error", cache: "no-store", signal }));
      return new Response(batch.data, { headers: { ...batch.headers, "Content-Type": "application/octet-stream",
        "Content-Disposition": 'attachment; filename="public-science-data"', "X-Content-Type-Options": "nosniff" } });
    }
    let body: string | undefined;
    if (request.method === "POST") {
      if (!request.headers.get("content-type")?.startsWith("application/x-www-form-urlencoded")) return new Response("Use a catalogue query form", { status: 415 });
      const chunks: Uint8Array[] = []; let bytes = 0;
      const reader = request.body?.getReader();
      if (!reader) return new Response("Catalogue query is missing", { status: 400 });
      while (true) {
        const chunk = await reader.read(); if (chunk.done) break;
        bytes += chunk.value.byteLength;
        if (bytes > 16000) { await reader.cancel(); return new Response("Catalogue query is too large", { status: 413 }); }
        chunks.push(chunk.value);
      }
      body = Buffer.concat(chunks).toString("utf8");
      if (!validBrowserCatalogQuery(body)) return new Response("Invalid public catalogue query", { status: 400 });
      const field = await browserGaiaField(url, body);
      if (params.get("warm") === "1") return new Response(null, {
        status: field ? 204 : 400, headers: { "Cache-Control": "private, no-store" },
      });
      if (field) return new Response(field, { headers: { "Content-Type": "application/octet-stream",
        "Content-Disposition": 'attachment; filename="public-science-data"', "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff" } });
      if (url.hostname === "irsa.ipac.caltech.edu") return new Response("Invalid Gaia field", { status: 400 });
    }
    const upstream = await fetch(url, { method: request.method, body, redirect: "error", signal: AbortSignal.timeout(60_000),
      headers: { Accept: "*/*", ...(body ? { "Content-Type": "application/x-www-form-urlencoded" } : {}) } });
    const kernel = url.hostname === "naif.jpl.nasa.gov";
    if (!upstream.ok || !upstream.body || kernel && (upstream.status !== 200 || upstream.headers.has("content-range"))) {
      await upstream.body?.cancel();
      return new Response("Catalogue or model download failed", { status: upstream.status === 404 ? 404 : 502 });
    }
    const max = kernel ? 128 * 1024**2 : 32 * 1024**2;
    if (Number(upstream.headers.get("content-length")) > max) { await upstream.body.cancel(); return new Response("Catalogue download exceeds its limit", { status: 413 }); }
    let bytes = 0;
    const reader = upstream.body.getReader();
    const finished = release; release = undefined;
    let ended = false;
    const finish = () => { if (!ended) { ended = true; finished(); } };
    const stream = new ReadableStream<Uint8Array>({
      async pull(controller) {
        try {
          const item = await reader.read();
          if (item.done) { finish(); controller.close(); return; }
          bytes += item.value.byteLength;
          if (bytes > max) { await reader.cancel(); throw new Error("Catalogue download exceeds its limit"); }
          controller.enqueue(item.value);
        } catch (error) { finish(); controller.error(error); }
      },
      async cancel() { finish(); await reader.cancel(); },
    });
    return new Response(stream, { headers: { "Content-Type": "application/octet-stream", "Content-Disposition": 'attachment; filename="public-science-data"',
      "Cache-Control": browserCatalogCacheControl(url, upstream.headers.get("content-length")), "X-Content-Type-Options": "nosniff" } });
  } catch (error) {
    if (error instanceof Response) return error;
    return NextResponse.json({ error: "The public catalogue or model is temporarily unavailable." }, { status: 502 });
  } finally { release?.(); }
}
export const GET = relay;
export const POST = relay;
