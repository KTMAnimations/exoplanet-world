import { lstat, rm } from "node:fs/promises";
import { join, resolve } from "node:path";

//web owns uploads, worker mounts read only
export async function removeSubmittedArchive(jobId: string) {
  if (!/^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/i.test(jobId)) return;
  //uploads are external data, not bundle inputs
  const root = resolve(/*keep turbopack from tracing this path*/ (process.env.EXOPLANET_WORLD_DATA_ROOT ?? process.env.EXORELAY_DATA_ROOT) ?? join(process.cwd(), "runtime", "data"));
  const directory = join(/*keep turbopack from tracing this path*/ root, jobId);
  const info = await lstat(directory).catch((error: NodeJS.ErrnoException) => {
    if (error.code === "ENOENT") return null;
    throw error;
  });
  if (!info?.isDirectory() || info.isSymbolicLink()) return;
  await rm(join(directory, "input.zip"), { force: true });
}
