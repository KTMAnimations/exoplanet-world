// Optional finite-float64 rank selection shared by the browser and Node hosts.
// Only code is reused. Every call copies its input and returns independent bytes.
import { alignmentMedianBase64, alignmentMedianSha256 } from "./exotic_alignment_kernel_data.mjs";

export const alignmentMedianBytes = () => Uint8Array.from(globalThis.atob(alignmentMedianBase64), character => character.charCodeAt(0));

export async function createAlignmentMedian(bytes = alignmentMedianBytes()) {
  try {
    if (!(bytes instanceof Uint8Array) || bytes.length > 16 * 1024) return null;
    const digest = Array.from(new Uint8Array(await globalThis.crypto.subtle.digest("SHA-256", bytes)), value => value.toString(16).padStart(2, "0")).join("");
    if (digest !== alignmentMedianSha256 || !WebAssembly.validate(bytes)) return null;
    const compiledModule = await WebAssembly.compile(bytes);
    if (WebAssembly.Module.imports(compiledModule).length) return null;
    let instance;
    let disabled = false;
    const statistics = { calls: 0, failures: 0 };
    const filter = (pixels, height, width) => {
      if (disabled || !Number.isSafeInteger(height) || !Number.isSafeInteger(width)
          || height < 5 || width < 5 || height * width > 16 * 1024 ** 2) return null;
      let view;
      try {
        view = pixels.getBuffer("u8");
        if (!(view.data instanceof Uint8Array) || view.data.byteLength !== height * width * 8) return null;
        instance ??= new WebAssembly.Instance(compiledModule);
        const { memory, median25, __heap_base } = instance.exports;
        const offset = Math.ceil(Number(__heap_base.value) / 64) * 64;
        const output = offset + view.data.byteLength;
        const outputBytes = (height - 4) * (width - 4) * 8;
        const needed = output + outputBytes;
        if (needed > memory.buffer.byteLength) memory.grow(Math.ceil((needed - memory.buffer.byteLength) / 65536));
        new Uint8Array(memory.buffer, offset, view.data.byteLength).set(view.data);
        median25(offset, output, height, width);
        const result = Uint8Array.from(new Uint8Array(memory.buffer, output, outputBytes));
        statistics.calls++;
        return result;
      } catch {
        // An optional allocation/engine failure must not stop a reduction or
        // repeat the same failed allocation on every subsequent frame.
        statistics.failures++;
        disabled = true;
        instance = undefined;
        return null;
      } finally {
        try { view?.release(); }
        catch { disabled = true; instance = undefined; statistics.failures++; }
      }
    };
    filter.statistics = statistics;
    filter.release = () => { instance = undefined; disabled = false; };
    return filter;
  } catch { return null; }
}

export async function installAlignmentMedian(python) {
  try {
    const filter = await createAlignmentMedian();
    if (!filter) return null;
    python.globals.set("_host_alignment_median", filter);
    python.runPython("from app import exotic_alignment; exotic_alignment.host_median = _host_alignment_median");
    return filter;
  } catch { return null; }
}
