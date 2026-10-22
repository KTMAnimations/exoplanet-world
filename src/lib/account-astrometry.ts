import { createCipheriv, createDecipheriv, createHash, randomBytes } from "node:crypto";
import { mkdir, readFile, rename, rm, writeFile } from "node:fs/promises";
import path from "node:path";

function accountPath(userId: string) {
  if (!/^[a-f0-9-]{36}$/i.test(userId)) throw new Error("Invalid account.");
  return path.join((process.env.EXOPLANET_WORLD_DATA_ROOT ?? process.env.EXORELAY_DATA_ROOT) ?? "/data", "account-settings", `${userId}.astrometry.json`);
}
function encryptionKey() {
  const secret = (process.env.EXOPLANET_WORLD_SESSION_SECRET ?? process.env.EXORELAY_SESSION_SECRET);
  if (!secret || secret.length < 32) throw new Error("Account encryption is not configured.");
  return createHash("sha256").update(`astrometry-account-key:${secret}`).digest();
}
export async function getAccountAstrometryKey(userId: string): Promise<string | null> {
  let contents: string;
  try { contents = await readFile(accountPath(userId), "utf8"); }
  catch (error) { if ((error as NodeJS.ErrnoException).code === "ENOENT") return null; throw error; }
  const payload = JSON.parse(contents);
  const decipher = createDecipheriv("aes-256-gcm", encryptionKey(), Buffer.from(payload.iv, "base64"));
  decipher.setAAD(Buffer.from(userId));
  decipher.setAuthTag(Buffer.from(payload.tag, "base64"));
  return Buffer.concat([decipher.update(Buffer.from(payload.encrypted, "base64")), decipher.final()]).toString("utf8");
}
export async function saveAccountAstrometryKey(userId: string, value: string | null) {
  const destination = accountPath(userId);
  if (value === null) { await rm(destination, { force: true }); return; }
  if (!/^[A-Za-z0-9_-]{8,128}$/.test(value)) throw new Error("Invalid Astrometry.net API key.");
  const iv = randomBytes(12);
  const cipher = createCipheriv("aes-256-gcm", encryptionKey(), iv);
  cipher.setAAD(Buffer.from(userId));
  const encrypted = Buffer.concat([cipher.update(value, "utf8"), cipher.final()]);
  await mkdir(path.dirname(destination), { recursive: true, mode: 0o700 });
  const temporary = `${destination}.${randomBytes(12).toString("hex")}.tmp`;
  try {
    await writeFile(temporary, JSON.stringify({ iv: iv.toString("base64"), tag: cipher.getAuthTag().toString("base64"), encrypted: encrypted.toString("base64") }), { mode: 0o600 });
    await rename(temporary, destination);
  } finally { await rm(temporary, { force: true }); }
}
