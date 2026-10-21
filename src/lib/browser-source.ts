import { createHmac, timingSafeEqual } from "node:crypto";

type Source = { owner: string; jobId: string; checksum: string; size: number; name: string; expires: number };
function signature(body: string, secret: string) { return createHmac("sha256", secret).update(`browser-source-v1\n${body}`).digest("base64url"); }
export function browserSourceReceipt(input: Omit<Source, "expires">, secret: string, now = Date.now()) {
  if (secret.length < 32) throw new Error("Browser transfer signing is unavailable.");
  const body = Buffer.from(JSON.stringify({ ...input, expires: now + 24 * 60 * 60_000 })).toString("base64url");
  return `${body}.${signature(body, secret)}`;
}
export function verifyBrowserSourceReceipt(token: unknown, owner: string, jobId: string, secret: string, now = Date.now()): Source | null {
  if (typeof token !== "string" || token.length > 2048 || secret.length < 32) return null;
  const [body, signed, extra] = token.split(".");
  if (!body || !signed || extra !== undefined || !/^[\w-]{43}$/.test(signed)) return null;
  if (!timingSafeEqual(Buffer.from(signed), Buffer.from(signature(body, secret)))) return null;
  try {
    const source: Source = JSON.parse(Buffer.from(body, "base64url").toString("utf8"));
    return source.owner === owner && source.jobId === jobId && /^[a-f0-9]{64}$/.test(source.checksum)
      && Number.isSafeInteger(source.size) && source.size > 0 && source.size <= 256 * 1024**2
      && typeof source.name === "string" && source.name.length <= 180 && /\.(zip|txt)$/i.test(source.name)
      && Number.isSafeInteger(source.expires) && source.expires > now && source.expires <= now + 24 * 60 * 60_000 ? source : null;
  } catch { return null; }
}
