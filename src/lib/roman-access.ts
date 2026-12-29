import "server-only";
import { createHmac, randomBytes, scrypt, timingSafeEqual } from "node:crypto";
import { readFile } from "node:fs/promises";
import { isIP } from "node:net";
import { join } from "node:path";
import { cookies } from "next/headers";
import type { NextResponse } from "next/server";

const name = "exoplanet_world_roman";
const lifetime = 30 * 60;
const windowMs = 5 * 60 * 1000;
const attempts = new Map<string, { count: number; until: number }>();
let checking = false;

type Settings = { salt: string; digest: string; secret: string };

async function settings(): Promise<Settings | null> {
  const root = process.env.EXOPLANET_WORLD_DATA_ROOT;
  const secret = process.env.EXOPLANET_WORLD_SESSION_SECRET;
  if (!root || !secret || secret.length < 32) return null;
  try {
    const file = join(/*keep turbopack from tracing this path*/ root, "account-settings", "roman-access.json");
    const data = JSON.parse(await readFile(file, "utf8"));
    if (data?.version !== 1 || typeof data.salt !== "string" || typeof data.digest !== "string"
      || !/^[a-f0-9]{32}$/.test(data.salt) || !/^[a-f0-9]{64}$/.test(data.digest)) return null;
    return { salt: data.salt, digest: data.digest, secret };
  } catch {
    return null;
  }
}

function signature(config: Settings, value: string) {
  // A new verifier invalidates all previous grants, even when the account is unchanged.
  return createHmac("sha256", config.secret)
    .update(["private-roman-v1", config.salt, config.digest, value].join("\n")).digest("hex");
}

function options(maxAge: number) {
  return {
    httpOnly: true, sameSite: "strict" as const, path: "/", maxAge,
    secure: process.env.NODE_ENV === "production" && !process.env.NEXT_PUBLIC_APP_URL?.startsWith("http://localhost:")
      && !process.env.NEXT_PUBLIC_APP_URL?.startsWith("http://127.0.0.1:"),
  };
}

export function clearRomanAccess(response: NextResponse) {
  response.cookies.set(name, "", options(0));
}

export async function romanAccessExpires() {
  const token = (await cookies()).get(name)?.value;
  if (!token || !/^\d{13}\.[0-9a-f]{32}\.[0-9a-f]{64}$/.test(token)) return null;
  const [time, nonce, mac] = token.split(".");
  const expires = Number(time);
  const now = Date.now();
  if (expires <= now || expires > now + lifetime * 1000) return null;
  const config = await settings();
  if (!config) return null;
  const expected = signature(config, time + "." + nonce);
  return timingSafeEqual(Buffer.from(mac), Buffer.from(expected)) ? expires : null;
}

function retry(seconds: number): never {
  throw new Response("Too many requests. Try again shortly.", {
    status: 429, headers: { "Retry-After": String(seconds) },
  });
}

// Only the web service's private runtime directory holds the salted verifier.
// Keep the expensive check bounded even when many requests arrive at once.
export async function unlockRoman(request: Request, password: string, response: NextResponse) {
  const now = Date.now();
  const address = request.headers.get("cf-connecting-ip") ?? "";
  const key = isIP(address) ? address : "direct";
  for (const [id, entry] of attempts) if (entry.until <= now) attempts.delete(id);
  const entry = attempts.get(key) ?? { count: 0, until: now + windowMs };
  if (entry.count >= 5) retry(Math.max(1, Math.ceil((entry.until - now) / 1000)));
  if (checking || (!attempts.has(key) && attempts.size >= 1024)) retry(2);
  checking = true;
  try {
    const config = await settings();
    if (!config) throw new Response("Private access is unavailable.", { status: 503 });
    const actual = await new Promise<Buffer>((resolve, reject) => {
      scrypt(password, Buffer.from(config.salt, "hex"), 32, { N: 131072, r: 8, p: 1, maxmem: 160 * 1024 ** 2 },
        (error, key) => error ? reject(error) : resolve(key));
    });
    if (!timingSafeEqual(actual, Buffer.from(config.digest, "hex"))) {
      entry.count += 1;
      attempts.set(key, entry);
      throw new Response("Incorrect password.", { status: 403 });
    }
    attempts.delete(key);
    const value = String(Date.now() + lifetime * 1000) + "." + randomBytes(16).toString("hex");
    response.cookies.set(name, value + "." + signature(config, value), options(lifetime));
  } finally {
    checking = false;
  }
}
