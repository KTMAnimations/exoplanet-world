import { createCipheriv, createDecipheriv, createHmac, randomBytes } from "node:crypto";
import { mkdir, readdir, readFile, rename, rm, writeFile } from "node:fs/promises";
import { isIP } from "node:net";
import { join } from "node:path";

const retention = 30 * 24 * 60 * 60 * 1000;
const filename = /^(\d{13})-([a-f0-9]{64})-([a-f0-9]{24})\.signin(\.tmp)?$/;
type SignIn = { at: string; event: "signup" | "login" | "active"; ip: string };

function directory() {
  const root = process.env.EXOPLANET_WORLD_DATA_ROOT ?? process.env.EXORELAY_DATA_ROOT;
  if (!root) throw new Error("Sign-in storage is not configured.");
  return join(/* turbopackIgnore: true */ root, "account-settings", "sign-ins");
}

function accountKeys(code: string) {
  if (!/^[A-Z0-9-]{2,16}$/.test(code)) throw new Error("Invalid observer code.");
  const secret = process.env.EXOPLANET_WORLD_SESSION_SECRET ?? process.env.EXORELAY_SESSION_SECRET;
  if (!secret || secret.length < 32) throw new Error("Sign-in encryption is not configured.");
  const derive = (purpose: string) => createHmac("sha256", secret).update(`sign-in:${purpose}:${code}`).digest();
  return { index: derive("index").toString("hex"), key: derive("key") };
}

// Only the production Cloudflare Tunnel feeds this loopback listener. Never
// substitute X-Forwarded-For, X-Real-IP or a value supplied in a request body.
function visitorIP(headers: Headers) {
  if (headers.get("host") !== "exoplanet.world") return null;
  const ip = headers.get("cf-connecting-ip");
  if (!ip || ip.includes("%") || !isIP(ip)) return null;
  // Cloudflare's optional Pseudo IPv4 overwrite uses Class E addresses.
  if (isIP(ip) === 4 && Number(ip.split(".")[0]) >= 240) {
    const ipv6 = headers.get("cf-connecting-ipv6");
    return ipv6 && !ipv6.includes("%") && isIP(ipv6) === 6 ? ipv6 : null;
  }
  return ip;
}

const recording = () => process.env.NODE_ENV === "production" && process.env.NEXT_PUBLIC_APP_URL === "https://exoplanet.world";

export async function recordSignIn(headers: Headers, code: string, event: "signup" | "login") {
  if (!recording()) return;
  const ip = visitorIP(headers);
  if (!ip) {
    console.warn("Sign-in address unavailable from the tunnel.");
    return;
  }
  await save(code, event, ip);
}

// Logins never expire, so sign-ins alone say little about where an account is used. Every signed-in
// request reaches this; it keeps one record per account and address each UTC day.
const active = new Map<string, string>();
export async function recordActivity(headers: Headers, code: string) {
  if (!recording()) return;
  const ip = visitorIP(headers);
  if (!ip) return;
  const day = new Date(Date.now()).toISOString().slice(0, 10);
  const seen = `${code} ${ip}`;
  if (active.get(seen) === day) return;
  if (active.size >= 20_000) active.clear();
  active.set(seen, day);
  try { await save(code, "active", ip); }
  catch (error) {
    active.delete(seen);
    throw error;
  }
}

async function save(code: string, event: SignIn["event"], ip: string) {
  const { index, key } = accountKeys(code);
  const iv = randomBytes(12);
  const name = `${Date.now()}-${index}-${iv.toString("hex")}.signin`;
  const cipher = createCipheriv("aes-256-gcm", key, iv);
  cipher.setAAD(Buffer.from(name));
  const data = Buffer.concat([cipher.update(JSON.stringify({ event, ip })), cipher.final(), cipher.getAuthTag()]);
  const dir = directory();
  await mkdir(dir, { recursive: true, mode: 0o700 });
  const path = join(dir, name);
  await writeFile(path + ".tmp", data, { flag: "wx", mode: 0o600 });
  await rename(path + ".tmp", path);
}

async function entries() {
  try { return await readdir(directory(), { withFileTypes: true }); }
  catch (error) {
    if ((error as NodeJS.ErrnoException).code === "ENOENT") return [];
    throw error;
  }
}

// Only the operator's command reads these records. The timestamp, account
// index and nonce are authenticated together to prevent relabeling a file.
export async function signInHistory(code: string): Promise<SignIn[]> {
  const { index, key } = accountKeys(code);
  const cutoff = Date.now() - retention;
  const history: SignIn[] = [];
  for (const entry of await entries()) {
    const match = filename.exec(entry.name);
    if (!entry.isFile() || !match || match[4] || match[2] !== index || Number(match[1]) <= cutoff) continue;
    const data = await readFile(join(directory(), entry.name));
    const decipher = createDecipheriv("aes-256-gcm", key, Buffer.from(match[3], "hex"));
    decipher.setAAD(Buffer.from(entry.name));
    decipher.setAuthTag(data.subarray(-16));
    const { event, ip } = JSON.parse(Buffer.concat([decipher.update(data.subarray(0, -16)), decipher.final()]).toString());
    history.push({ at: new Date(Number(match[1])).toISOString(), event, ip });
  }
  return history.sort((a, b) => b.at.localeCompare(a.at));
}

export async function expireSignIns() {
  const cutoff = Date.now() - retention;
  for (const entry of await entries()) {
    const match = filename.exec(entry.name);
    if (entry.isFile() && match && Number(match[1]) <= cutoff) {
      await rm(join(directory(), entry.name), { force: true });
    }
  }
}
