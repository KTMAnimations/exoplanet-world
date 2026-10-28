import { createHmac, randomUUID, timingSafeEqual } from "node:crypto";

export const MOONS_COOKIE = "exoplanet-moons-contributor";
export const MOONS_SESSION_SECONDS = 86400;
export const MOONS_UUID = /^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$/;
export const MOONS_KEY = /^[a-f0-9]{64}$/;

function signature(body: string, secret: string) {
  return createHmac("sha256", secret).update(`moons-contributor-v1\n${body}`).digest("base64url");
}

export function moonsToken(secret: string, id: string = randomUUID(), now = Date.now()) {
  if (secret.length < 32 || !MOONS_UUID.test(id)) throw new Error("Moons contribution is unavailable.");
  const body = Buffer.from(JSON.stringify({ id, expires: Math.floor(now / 1000) + MOONS_SESSION_SECONDS })).toString("base64url");
  return `${body}.${signature(body, secret)}`;
}

export function verifyMoonsToken(token: string, secret: string, now = Date.now()): string | null {
  if (secret.length < 32 || token.length > 1024) return null;
  const [body, signed, extra] = token.split(".");
  if (!body || extra !== undefined || !/^[A-Za-z0-9_-]+$/.test(body) || !/^[A-Za-z0-9_-]{43}$/.test(signed ?? "")) return null;
  if (!timingSafeEqual(Buffer.from(signed), Buffer.from(signature(body, secret)))) return null;
  try {
    const value = JSON.parse(Buffer.from(body, "base64url").toString());
    const seconds = Math.floor(now / 1000);
    return typeof value.id === "string" && MOONS_UUID.test(value.id) && Number.isInteger(value.expires)
      && value.expires > seconds && value.expires <= seconds + MOONS_SESSION_SECONDS ? value.id : null;
  } catch { return null; }
}

const buckets = new Map<string, { tokens: number; at: number }>();
export function moonsRateLimit(subject: string, secret: string, bootstrap = false, now = Date.now()) {
  const key = createHmac("sha256", secret).update(`${bootstrap ? "new" : "peer"}:${subject.slice(0, 512)}`).digest("hex");
  const maximum = bootstrap ? 12 : 40, interval = bootstrap ? 60_000 : 250;
  const previous = buckets.get(key) ?? { tokens: maximum, at: now };
  const available = Math.min(maximum, previous.tokens + Math.max(0, now - previous.at) / interval);
  buckets.delete(key); buckets.set(key, { tokens: Math.max(0, available - 1), at: now });
  if (buckets.size > 10_000) buckets.delete(buckets.keys().next().value!);
  return available >= 1;
}
