import { lstat, rm } from "node:fs/promises";
import { join, resolve } from "node:path";

// The web service owns uploads; the worker deliberately mounts them read-only.
export async function removeSubmittedArchive(jobId: string) {
  if (!/^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/i.test(jobId)) return;
  // Runtime uploads are external data, not dependencies for the release bundle.
  const root = resolve(/* turbopackIgnore: true */ (process.env.EXOPLANET_WORLD_DATA_ROOT ?? process.env.EXORELAY_DATA_ROOT) ?? join(process.cwd(), "runtime", "data"));
  const directory = join(/* turbopackIgnore: true */ root, jobId);
  const info = await lstat(directory).catch((error: NodeJS.ErrnoException) => {
    if (error.code === "ENOENT") return null;
    throw error;
  });
  if (!info?.isDirectory() || info.isSymbolicLink()) return;
  await rm(join(directory, "input.zip"), { force: true });
}
