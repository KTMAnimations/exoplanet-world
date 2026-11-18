import type { LocalDirectoryDescriptor, LocalSource } from "./browser-disk-storage";

// Each request streams directly to disk. Keep both connections and hashers bounded.
export const ORIGINAL_DOWNLOAD_CONCURRENCY = 4;
type Frame = LocalDirectoryDescriptor["files"][number];
export async function downloadDirectoryFrames(options: {
  descriptor: LocalDirectoryDescriptor; key: string; files: (LocalSource | null)[]; signal: AbortSignal;
  readCached: (file: LocalSource) => Promise<unknown>;
  download: (frame: Frame, signal: AbortSignal) => Promise<LocalSource>;
  remove: (file: LocalSource) => Promise<void>;
  checkpoint: () => Promise<unknown>;
  frameReady?: (path: string, source: LocalSource) => void;
  onProgress: (completed: number, total: number) => void;
}) {
  const { descriptor, key, files } = options;
  // Match the native archive descriptor; Liverpool originals use a different
  // filename convention and may arrive with or without gzip compression.
  const framePattern = descriptor.kind === "lco-directory" ? /^science\/[A-Za-z0-9-]+-e91\.fits\.fz$/i
    : descriptor.kind === "liverpool-directory" ? /^science\/[qh]_e_\d{8}_\d+_\d+_\d+_1\.fits(?:\.gz)?$/ : null;
  if (!framePattern) throw new Error("Invalid original frame manifest");
  const paths = new Set<string>();
  let bytes = 0;
  for (const [index, frame] of descriptor.files.entries()) {
    if (frame.index !== index || !framePattern.test(frame.path)
      || paths.has(frame.path) || !Number.isSafeInteger(frame.bytes) || frame.bytes <= 0
      || !/^[a-f0-9]{64}$/.test(frame.sha256)) throw new Error("Invalid original frame manifest");
    paths.add(frame.path); bytes += frame.bytes;
  }
  if (!descriptor.files.length || !Number.isSafeInteger(bytes) || bytes !== descriptor.source_size)
    throw new Error("Invalid original frame manifest");
  const controller = new AbortController();
  const signal = AbortSignal.any([options.signal, controller.signal]);
  let next = 0, completed = 0, failed = false, failure: unknown;
  let saving = Promise.resolve();
  options.onProgress(0, descriptor.files.length);
  const worker = async () => {
    try {
      while (next < descriptor.files.length) {
        signal.throwIfAborted();
        const index = next++, frame = descriptor.files[index], cached = files[index];
        let valid = false;
        if (cached?.key === key && cached.size === frame.bytes && cached.sha256 === frame.sha256
          && cached.name === frame.path.slice(8)) {
          try { await options.readCached(cached); valid = true; } catch { /* Resume missing or evicted originals. */ }
        }
        signal.throwIfAborted();
        if (!valid) {
          const file = await options.download(frame, signal);
          // Only one checkpoint mutates the saved manifest at a time. A failed
          // write cannot leak a removed file into another worker's checkpoint.
          const commit = saving.then(async () => {
            const previous = files[index];
            files[index] = file;
            try { await options.checkpoint(); }
            catch (error) { files[index] = previous; throw error; }
          });
          saving = commit.catch(() => {});
          try { await commit; }
          catch (error) { await options.remove(file).catch(() => {}); throw error; }
          if (cached) await options.remove(cached).catch(() => {});
        }
        options.frameReady?.(frame.path, files[index]!);
        options.onProgress(++completed, descriptor.files.length);
      }
    } catch (error) {
      if (!failed) { failed = true; failure = error; controller.abort(error); }
    }
  };
  // Wait for every stream and checkpoint to settle before cancellation or
  // failure returns, so retries cannot race outstanding writes from this run.
  await Promise.all(Array.from({ length: Math.min(ORIGINAL_DOWNLOAD_CONCURRENCY, descriptor.files.length) }, worker));
  if (failed) throw failure;
  signal.throwIfAborted();
}
