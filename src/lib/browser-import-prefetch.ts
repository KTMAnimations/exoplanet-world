import type { LocalSource } from "./browser-disk-storage";
import { frameCheckpoint, frameTransferOrder, ORIGINAL_DOWNLOAD_CONCURRENCY } from "./browser-directory-transfer.ts";
import { ARCHIVE_DIRECTORIES, archiveFrameName, archiveFramePath, isDirectoryProvider, type ArchiveProvider } from "./archive-providers.ts";

export type ArchivePrefetch = {id: string; userId: string; key: string; selection?: string;
  files: Record<string, LocalSource>; zip?: LocalSource; zipToken?: string; updatedAt?: number};
export type ArchivePrefetchStatus = {version: number; provider: ArchiveProvider;
  selection: string; state: string; complete: boolean; total: number;
  files: {index: number; path: string; bytes: number; sha256: string; role?: string}[];
  zip?: {token: string; bytes: number; complete: boolean}};

type PrefetchOptions = {
  saved: ArchivePrefetch; signal: AbortSignal;
  recentOnly?: () => boolean;
  status: (signal: AbortSignal) => Promise<ArchivePrefetchStatus | {pending: true}>;
  download: (query: URLSearchParams, name: string, signal: AbortSignal, bytes?: number, sha256?: string) => Promise<LocalSource>;
  frameReady?: (path: string, source: LocalSource) => void;
  read: (source: LocalSource) => Promise<unknown>; remove: (source: LocalSource) => Promise<void>;
  checkpoint: () => Promise<unknown>; pause: (delayMs: number, signal: AbortSignal) => Promise<void>;
};
type ArchiveFrame = ArchivePrefetchStatus["files"][number];

//prefetch is disposable until receipt binds
export async function prefetchArchive(options: PrefetchOptions) {
  const {saved} = options;
  const verified = new WeakSet<LocalSource>();
  const offered = new WeakSet<LocalSource>();
  const checkpoint = frameCheckpoint(options.checkpoint);
  const controller = new AbortController();
  const downloadSignal = AbortSignal.any([options.signal, controller.signal]);
  const active = new Map<string, {frame: ArchiveFrame; done: Promise<void>}>();
  const drain = () => Promise.all(Array.from(active.values(), task => task.done));
  let wake: (() => void) | undefined;
  const waitForSlot = () => new Promise<void>(resolve => { wake = resolve; });
  let series: {provider: ArchiveProvider; total: number} | undefined;
  const matches = (cached: LocalSource | undefined, frame: ArchiveFrame) =>
    cached?.key === saved.key && cached.size === frame.bytes && cached.sha256 === frame.sha256 && cached.name === archiveFrameName(frame.path);

  const copy = async (frame: ArchiveFrame, selection: string, frameReady: PrefetchOptions["frameReady"]) => {
    const cached = saved.files[frame.path];
    let valid = matches(cached, frame);
    if (valid && !verified.has(cached)) { try { await options.read(cached); verified.add(cached); } catch { valid = false; } }
    downloadSignal.throwIfAborted();
    if (!valid) {
      const source = await options.download(new URLSearchParams({frame:String(frame.index),selection}), archiveFrameName(frame.path), downloadSignal, frame.bytes, frame.sha256);
      try {
        downloadSignal.throwIfAborted();
        await checkpoint(() => { saved.files[frame.path] = source; }, () => {
          if (cached) saved.files[frame.path] = cached;
          else delete saved.files[frame.path];
        });
      }
      catch (error) { await options.remove(source).catch(() => {}); throw error; }
      verified.add(source);
      if (cached?.key === saved.key) await options.remove(cached).catch(() => {});
    }
    downloadSignal.throwIfAborted();
    const source = saved.files[frame.path];
    if (frameReady && !offered.has(source)) {
      offered.add(source);
      frameReady(frame.path, source);
    }
  };

  async function receive() {
    let zipFailures = 0;
    let newest = -1, aheadBytes = 0;
    while (!downloadSignal.aborted) {
      //count fetch and save time in poll
      const polledAt = performance.now();
      const waitForNextPoll = async () => {
        const remaining = 1000 - (performance.now() - polledAt);
        if (remaining > 0) await options.pause(Math.ceil(remaining), downloadSignal);
      };
      const current = await options.status(downloadSignal);
      downloadSignal.throwIfAborted();
      if ("pending" in current && current.pending) { await waitForNextPoll(); continue; }
      if (!("version" in current) || current.version !== 1 || !(current.provider === "microobservatory" || isDirectoryProvider(current.provider))
        || !/^[a-f0-9]{64}$/.test(current.selection) || !Number.isSafeInteger(current.total) || current.total < 1 || current.total > 10_000
        || !Array.isArray(current.files) || current.files.length > current.total) throw new Error("Invalid archive transfer manifest");
      if ((saved.selection && saved.selection !== current.selection)
        || (series && (series.provider !== current.provider || series.total !== current.total))) throw new Error("The selected archive sequence changed.");
      series ??= {provider:current.provider, total:current.total};
      saved.selection = current.selection;
      if (["failed","cancelled","deleting"].includes(current.state)) return;
      const recent = options.recentOnly?.();
      if (recent && (current.provider !== "lco" || current.complete || current.state !== "running")) return;
      if (current.provider === "microobservatory") {
        const zip = current.zip;
        if (zip) {
          if (!/^[a-f0-9-]{36}$/.test(zip.token) || !Number.isSafeInteger(zip.bytes) || zip.bytes < 0) throw new Error("Invalid archive stream");
          let valid = saved.zip && saved.zip.key === saved.key && /^[a-f0-9]{64}$/.test(saved.zip.sha256 ?? "") && saved.zipToken === zip.token;
          if (valid && !verified.has(saved.zip!)) { try { await options.read(saved.zip!); verified.add(saved.zip!); } catch { valid = false; } }
          if (!valid) {
            let source: LocalSource;
            try { source = await options.download(new URLSearchParams({token:zip.token}), "archive.zip", downloadSignal); }
            catch (error) {
              downloadSignal.throwIfAborted();
              //reread stream token once before fallback
              if (++zipFailures > 1) throw error;
              await options.pause(1000, downloadSignal); continue;
            }
            const previous = saved.zip, previousToken = saved.zipToken;
            saved.zip = source; saved.zipToken = zip.token; verified.add(source);
            try { await options.checkpoint(); }
            catch (error) { saved.zip = previous; saved.zipToken = previousToken; await options.remove(source).catch(() => {}); throw error; }
            if (previous?.key === saved.key) await options.remove(previous).catch(() => {});
          }
          if (zip.complete && saved.zip?.size === zip.bytes) return;
        }
        if (current.state === "ready" && !zip) return; //older import already completed
      } else {
        //only calibrated frames measure early
        const frameReady = ARCHIVE_DIRECTORIES[current.provider].calibrated ? options.frameReady : undefined;
        const paths = new Set<string>(), indices = new Map<number, ArchiveFrame>();
        for (const file of current.files) {
          if (!Number.isInteger(file.index) || file.index < 0 || file.index >= current.total || indices.has(file.index)
            || !archiveFramePath(current.provider, file.path) || paths.has(file.path) || !Number.isSafeInteger(file.bytes) || file.bytes <= 0
            || !/^[a-f0-9]{64}$/.test(file.sha256)) throw new Error("Invalid archive original reference");
          paths.add(file.path); indices.set(file.index, file);
        }
        //never mix changing originals in flight
        for (const {frame} of active.values()) {
          const next = indices.get(frame.index);
          if (next ? next.path !== frame.path || next.role !== frame.role || next.sha256 !== frame.sha256 || next.bytes !== frame.bytes
            : paths.has(frame.path) || current.complete) throw new Error("The selected archive sequence changed.");
        }
        const growing = current.provider === "lco" && !current.complete && current.files.length < current.total;
        //one fresh frame per poll
        if (recent) {
          const latest = current.files.reduce<ArchiveFrame | undefined>((last, frame) =>
            !last || frame.index > last.index ? frame : last, undefined);
          if (latest && latest.index > newest) {
            newest = latest.index;
            aheadBytes += latest.bytes;
            if (aheadBytes > 2e9) return;
            await copy(latest, current.selection, undefined);
          }
          await waitForNextPoll();
          continue;
        }
        let started = 0;
        for (const frame of frameTransferOrder(current.provider, current.files)) {
          const cached = saved.files[frame.path];
          if (active.has(frame.path) || (verified.has(cached) && matches(cached, frame) && (!frameReady || offered.has(cached)))) continue;
          if (active.size === ORIGINAL_DOWNLOAD_CONCURRENCY) await waitForSlot();
          downloadSignal.throwIfAborted();
          //refresh arrivals during long transfers
          if (growing && started >= 16 && performance.now() - polledAt >= 8_000) break;
          const done = copy(frame, current.selection, frameReady).catch(error => controller.abort(error)).finally(() => {
            active.delete(frame.path);
            wake?.(); wake = undefined;
          });
          active.set(frame.path, {frame, done});
          started++;
        }
        if (current.complete && current.files.length === current.total) {
          await drain();
          downloadSignal.throwIfAborted();
          return;
        }
        //count status against the transfer limit
        if (active.size === ORIGINAL_DOWNLOAD_CONCURRENCY) await waitForSlot();
        downloadSignal.throwIfAborted();
      }
      await waitForNextPoll();
    }
    downloadSignal.throwIfAborted();
  }

  try { await receive(); }
  finally {
    if (active.size) controller.abort();
    await drain();
  }
}
