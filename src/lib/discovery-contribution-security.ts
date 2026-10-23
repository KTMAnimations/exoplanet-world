import { createHmac, randomUUID, timingSafeEqual } from "node:crypto";

export const CONTRIBUTOR_COOKIE = "exoplanet-discovery-contributor";
export const CONTRIBUTOR_SECONDS = 24 * 60 * 60;
const uuid = /^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$/;

function signature(body: string, secret: string) {
  return createHmac("sha256", secret).update(`discovery-contributor-v1\n${body}`).digest("base64url");
}

/** This capability grants contribution only; it is not an account/unlock token. */
export function contributorToken(secret: string, id: string = randomUUID(), now = Date.now()) {
  if (secret.length < 32 || !uuid.test(id)) throw new Error("Contribution is not configured.");
  const body = Buffer.from(JSON.stringify({ id, expires: Math.floor(now / 1000) + CONTRIBUTOR_SECONDS })).toString("base64url");
  return `${body}.${signature(body, secret)}`;
}

export function verifyContributor(token: string, secret: string, now = Date.now()): string | null {
  if (secret.length < 32 || token.length > 1024) return null;
  const [body, signed, extra] = token.split(".");
  if (!body || extra !== undefined || !/^[A-Za-z0-9_-]+$/.test(body) || !/^[A-Za-z0-9_-]{43}$/.test(signed ?? "")) return null;
  const expected = signature(body, secret);
  if (!timingSafeEqual(Buffer.from(signed), Buffer.from(expected))) return null;
  try {
    const value = JSON.parse(Buffer.from(body, "base64url").toString());
    const seconds = Math.floor(now / 1000);
    return typeof value.id === "string" && uuid.test(value.id) && Number.isInteger(value.expires)
      && value.expires > seconds && value.expires <= seconds + CONTRIBUTOR_SECONDS ? value.id : null;
  } catch { return null; }
}

const buckets = new Map<string, { tokens: number; at: number; seen: number }>();
/** Volatile admission control only; no raw addresses or scientific data stored. */
export function contributionRateLimit(subject: string, secret: string, bootstrap = false, now = Date.now()) {
  const key = createHmac("sha256", secret).update(`${bootstrap ? "new" : "peer"}:${subject.slice(0, 512)}`).digest("hex");
  const maximum = bootstrap ? 60 : 12;
  const interval = bootstrap ? 60_000 : 500;
  const previous = buckets.get(key) ?? { tokens: maximum, at: now, seen: now };
  const available = Math.min(maximum, previous.tokens + Math.max(0, now - previous.at) / interval);
  buckets.delete(key);
  buckets.set(key, { tokens: Math.max(0, available - 1), at: now, seen: now });
  if (buckets.size > 10_000) buckets.delete(buckets.keys().next().value!);
  return available >= 1;
}
