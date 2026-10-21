import { createHmac, randomBytes, scrypt as scryptCallback, timingSafeEqual } from "node:crypto";
import { promisify } from "node:util";

const scrypt = promisify(scryptCallback);
export const DISCOVERY_SECONDS = 12 * 60 * 60;

export async function hashDiscoveryPassword(password: string) {
  const salt = randomBytes(24).toString("hex");
  const key = await scrypt(password, salt, 64) as Buffer;
  return `scrypt:${salt}:${key.toString("hex")}`;
}

export function validDiscoveryConfig(hash: string, secret: string) {
  return /^scrypt:[a-f0-9]{48}:[a-f0-9]{128}$/.test(hash) && secret.length >= 32;
}

export async function checkDiscoveryPassword(password: string, hash: string) {
  if (password.length > 256 || !/^scrypt:[a-f0-9]{48}:[a-f0-9]{128}$/.test(hash)) return false;
  const [, salt, expected] = hash.split(":");
  const actual = await scrypt(password, salt, 64) as Buffer;
  return timingSafeEqual(actual, Buffer.from(expected, "hex"));
}

function signature(body: string, session: string, hash: string, secret: string) {
  return createHmac("sha256", secret).update(`discovery-v1\n${session}\n${hash}\n${body}`).digest("base64url");
}

export function discoveryToken(owner: string, session: string, hash: string, secret: string, now = Date.now()) {
  if (!validDiscoveryConfig(hash, secret) || !session) throw new Error("Discovery is not configured.");
  const body = Buffer.from(JSON.stringify({ owner, expires: Math.floor(now / 1000) + DISCOVERY_SECONDS })).toString("base64url");
  return `${body}.${signature(body, session, hash, secret)}`;
}

export function verifyDiscoveryToken(token: string, owner: string, session: string, hash: string, secret: string, now = Date.now()) {
  if (!validDiscoveryConfig(hash, secret) || !session || token.length > 1024) return false;
  const parts = token.split(".");
  if (parts.length !== 2) return false;
  const [body, signed] = parts;
  const expected = signature(body, session, hash, secret);
  if (!/^[A-Za-z0-9_-]{43}$/.test(signed) || signed.length !== expected.length || !timingSafeEqual(Buffer.from(signed), Buffer.from(expected))) return false;
  try {
    const data = JSON.parse(Buffer.from(body, "base64url").toString());
    const seconds = Math.floor(now / 1000);
    return data.owner === owner && Number.isInteger(data.expires) && data.expires > seconds && data.expires <= seconds + DISCOVERY_SECONDS;
  } catch { return false; }
}
