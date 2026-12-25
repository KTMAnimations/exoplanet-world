import type { LocalDirectoryDescriptor, LocalSource } from "./browser-disk-storage";
import { ARCHIVE_DIRECTORIES, archiveFrameName, archiveFramePath, directoryProvider } from "./archive-providers.ts";

//bound download connections and hashers
export const ORIGINAL_DOWNLOAD_CONCURRENCY = 4;
//progress line changes once per frame
export function frameTransferReport(framesDone: number, frameTotal: number) {
  return `Downloading frames ${framesDone} of ${frameTotal}`;
}
type Frame = LocalDirectoryDescriptor["files"][number];
//retry delays outlast a site restart
export const FRAME_RETRY_DELAYS = [2_000, 5_000, 10_000, 20_000, 40_000, 60_000, 60_000];
//failures that pass on their own
export function passingTransferFailure(error: unknown) {
  if (!(error instanceof Error) || error.name === "AbortError") return false;
  const status = (error as { status?: unknown }).status;
  if (typeof status === "number") return status >= 500 || status === 408 || status === 429;
  return error instanceof TypeError;
}
const pause = (ms: number, signal: AbortSignal) => new Promise<void>((resolve, reject) => {
  if (signal.aborted) { reject(signal.reason); return; }
  const stop = () => { clearTimeout(timer); reject(signal.reason); };
  const timer = setTimeout(() => { signal.removeEventListener("abort", stop); resolve(); }, ms);
  signal.addEventListener("abort", stop, { once: true });
});
export async function downloadDirectoryFrames(options: {
  descriptor: LocalDirectoryDescriptor; key: string; files: (LocalSource | null)[]; signal: AbortSignal;
  readCached: (file: LocalSource) => Promise<unknown>;
  download: (frame: Frame, signal: AbortSignal) => Promise<LocalSource>;
  remove: (file: LocalSource) => Promise<void>;
  checkpoint: () => Promise<unknown>;
  frameReady?: (path: string, source: LocalSource) => void;
  onProgress: (completed: number, total: number) => void;
  retryDelays?: number[];
}) {
  const { descriptor, key, files } = options;
  //match native archive descriptor layout
  const provider = directoryProvider(descriptor.kind);
  if (!provider) throw new Error("Invalid original frame manifest");
  //only calibrated frames measure early
  const frameReady = ARCHIVE_DIRECTORIES[provider].calibrated ? options.frameReady : undefined;
  const paths = new Set<string>();
  let bytes = 0;
  for (const [index, frame] of descriptor.files.entries()) {
    if (frame.index !== index || !archiveFramePath(provider, frame.path)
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
  const delays = options.retryDelays ?? FRAME_RETRY_DELAYS;
  //retry passing frame failures per frame
  const download = async (frame: Frame) => {
    for (let attempt = 0; ; attempt++) {
      try { return await options.download(frame, signal); }
      catch (error) {
        const delay = delays[attempt];
        if (signal.aborted || delay === undefined || !passingTransferFailure(error)) throw error;
        await pause(delay, signal);
      }
    }
  };
  options.onProgress(0, descriptor.files.length);
  const worker = async () => {
    try {
      while (next < descriptor.files.length) {
        signal.throwIfAborted();
        const index = next++, frame = descriptor.files[index], cached = files[index];
        let valid = false;
        if (cached?.key === key && cached.size === frame.bytes && cached.sha256 === frame.sha256
          && cached.name === archiveFrameName(frame.path)) {
          try { await options.readCached(cached); valid = true; } catch { /*resume missing or evicted originals*/ }
        }
        signal.throwIfAborted();
        if (!valid) {
          const file = await download(frame);
          //one checkpoint writes manifest at once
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
        frameReady?.(frame.path, files[index]!);
        options.onProgress(++completed, descriptor.files.length);
      }
    } catch (error) {
      if (!failed) { failed = true; failure = error; controller.abort(error); }
    }
  };
  //wait for writes before returning
  await Promise.all(Array.from({ length: Math.min(ORIGINAL_DOWNLOAD_CONCURRENCY, descriptor.files.length) }, worker));
  if (failed) throw failure;
  signal.throwIfAborted();
}
