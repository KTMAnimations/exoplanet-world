import { statfs } from "node:fs/promises";
import { dirname, resolve } from "node:path";

// Keep headroom for status/database writes while large uploads are streamed.
export async function requireStorageSpace(path: string, additionalBytes = 0) {
  let existing = resolve(path);
  let disk;
  while (true) {
    try { disk = await statfs(existing, { bigint: true }); break; }
    catch (error) {
      if ((error as NodeJS.ErrnoException).code !== "ENOENT" || dirname(existing) === existing) throw error;
      existing = dirname(existing);
    }
  }
  const reserve = BigInt((process.env.EXOPLANET_WORLD_MIN_FREE_BYTES ?? process.env.EXORELAY_MIN_FREE_BYTES) ?? 1024 ** 3);
  if (disk.bavail * disk.bsize < reserve + BigInt(Math.max(0, additionalBytes))) {
    throw new Response("Storage is low. New uploads are paused until space is available.", { status: 507 });
  }
}
