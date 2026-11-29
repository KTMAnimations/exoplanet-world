import { cookies } from "next/headers";
import { NextResponse } from "next/server";
import { createHash } from "node:crypto";
import { mkdir, readFile, rename, writeFile } from "node:fs/promises";
import path from "node:path";
import { requireUser, type SessionUser } from "@/lib/session";
import { checkDiscoveryPassword, discoveryToken, DISCOVERY_SECONDS, validDiscoveryConfig, verifyDiscoveryToken } from "@/lib/discovery-security";

const COOKIE = "exoplanet_world_discovery";
const LEGACY_COOKIE = "exorelay_discovery";
function config() {
  return { hash: (process.env.EXOPLANET_WORLD_DISCOVERY_PASSWORD_HASH ?? process.env.EXORELAY_DISCOVERY_PASSWORD_HASH) ?? "", secret: (process.env.EXOPLANET_WORLD_SESSION_SECRET ?? process.env.EXORELAY_SESSION_SECRET) ?? "" };
}
export async function discoveryAccess(user: SessionUser) {
  const jar = await cookies();
  const session = jar.get("exoplanet_world_session")?.value ?? jar.get("exorelay_session")?.value ?? "";
  return privateWorkspaceAccess(user.id, session, jar.get(COOKIE)?.value ?? jar.get(LEGACY_COOKIE)?.value ?? "");
}
export function privateWorkspaceAccess(owner: string, session: string, token: string) {
  const { hash, secret } = config();
  return { configured: validDiscoveryConfig(hash, secret), unlocked: verifyDiscoveryToken(token, owner, session, hash, secret) };
}
export async function requireDiscovery(section: string) {
  const user = await requireUser();
  if (!(await discoveryAccess(user)).unlocked) throw new Response(`Unlock ${section} to continue.`, { status: 403 });
  return user;
}

// Persist attempt windows across web restarts; the queue serializes writes in this process.
let attemptQueue = Promise.resolve();
async function consumeAttempt(owner: string) {
  let release!: () => void;
  const previous = attemptQueue;
  attemptQueue = new Promise<void>(resolve => { release = resolve; });
  await previous;
  try {
    const directory = path.join((process.env.EXOPLANET_WORLD_DATA_ROOT ?? process.env.EXORELAY_DATA_ROOT) ?? "./runtime/data", "discovery-access");
    await mkdir(directory, { recursive: true, mode: 0o700 });
    const file = path.join(directory, createHash("sha256").update(owner).digest("hex") + ".json");
    let attempts: number[] = [];
    try { attempts = JSON.parse(await readFile(file, "utf8")); } catch (error) { if ((error as NodeJS.ErrnoException).code !== "ENOENT") throw error; }
    attempts = attempts.filter(t => t > Date.now() - 15 * 60_000);
    if (attempts.length >= 8) throw new Response("Too many attempts. Try again in 15 minutes.", { status: 429, headers: { "Retry-After": "900" } });
    attempts.push(Date.now());
    await writeFile(`${file}.tmp`, JSON.stringify(attempts), { mode: 0o600 });
    await rename(`${file}.tmp`, file);
  } finally { release(); }
}

export async function unlockDiscovery(user: SessionUser, password: string) {
  const jar = await cookies();
  const session = jar.get("exoplanet_world_session")?.value ?? jar.get("exorelay_session")?.value ?? "";
  return unlockPrivateWorkspace(user.id, session, password);
}
export async function unlockPrivateWorkspace(owner: string, session: string, password: string) {
  const { hash, secret } = config();
  if (!validDiscoveryConfig(hash, secret)) throw new Response("Private access is not configured. Contact support.", { status: 503 });
  await consumeAttempt(owner);
  if (!await checkDiscoveryPassword(password, hash)) throw new Response("Incorrect access code.", { status: 403 });
  return discoveryToken(owner, session, hash, secret);
}
export function discoveryCookie(response: NextResponse, token: string) {
  response.cookies.set(LEGACY_COOKIE, "", { httpOnly: true, sameSite: "strict", secure: process.env.NODE_ENV === "production" && process.env.NEXT_PUBLIC_APP_URL?.startsWith("https://"), path: "/", maxAge: 0 });
  response.cookies.set(COOKIE, token, { httpOnly: true, sameSite: "strict", secure: process.env.NODE_ENV === "production" && process.env.NEXT_PUBLIC_APP_URL?.startsWith("https://"), path: "/", maxAge: token ? DISCOVERY_SECONDS : 0 });
}

export async function discoveryBody(request: Request, maxBytes = 16_384) {
  const reader = request.body?.getReader();
  if (!reader) throw new Response("Request body required.", { status: 400 });
  const chunks: Uint8Array[] = [];
  let bytes = 0;
  while (true) {
    const { value, done } = await reader.read();
    if (done) break;
    bytes += value.byteLength;
    if (bytes > maxBytes) { await reader.cancel(); throw new Response("Request too large.", { status: 413 }); }
    chunks.push(value);
  }
  try { return JSON.parse(Buffer.concat(chunks).toString()); }
  catch { throw new Response("Invalid request.", { status: 400 }); }
}

export async function discoveryError(error: unknown) {
  if (error instanceof Response) return NextResponse.json({ error: await error.text() }, { status: error.status, headers: { "Cache-Control": "private, no-store", ...(error.headers.has("Retry-After") ? { "Retry-After": error.headers.get("Retry-After")! } : {}) } });
  // A refused connection means the worker is restarting, as it does on every release.
  const cause = error instanceof Error ? error.cause as { code?: unknown } | undefined : undefined;
  if (cause?.code === "ECONNREFUSED") return NextResponse.json({ error: "The service is restarting. Retry shortly." }, { status: 503, headers: { "Cache-Control": "private, no-store", "Retry-After": "5" } });
  console.error("Private workspace request failed", error instanceof Error ? error.name : "Unknown error");
  return NextResponse.json({ error: "The service is temporarily unavailable. Retry or contact support." }, { status: 502, headers: { "Cache-Control": "private, no-store" } });
}
