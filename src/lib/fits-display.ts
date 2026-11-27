export type DisplayStretch = "linear" | "sqrt" | "log" | "asinh";

export type FitsDisplaySettings = {
  mode: "auto" | "full" | "fixed";
  limits: [number, number] | null;
  stretch: DisplayStretch;
  inverted: boolean;
  zoom: number;
  /** Star circles and labels drawn over the image; shown unless false. */
  markers?: boolean;
};

export const DEFAULT_FITS_DISPLAY: FitsDisplaySettings = { mode: "auto", limits: null, stretch: "linear", inverted: false, zoom: 1 };

/** Black and white levels for one frame under the chosen mode. */
export function displayLimits(display: Pick<FitsDisplaySettings, "mode" | "limits">, frame: { minimum: number; maximum: number; auto_limits: [number, number] }): [number, number] {
  return display.mode === "full" ? [frame.minimum, frame.maximum] : display.mode === "fixed" && display.limits ? display.limits : frame.auto_limits;
}

/** What the frame viewer needs from a frame; reduction previews and asteroid field exposures both satisfy it. */
export type ViewerFrame = {
  index: number; width: number; height: number; minimum: number; maximum: number; mean: number; constant?: boolean; unit?: string;
  auto_limits: [number, number]; histogram: { counts: number[] };
  resolution?: "preview"; sample_method?: "mean"; sample_stride?: number; source_width?: number; source_height?: number;
  pixels?: { encoding: string; dtype: string; data: string };
  /** 16-bit steps over [minimum, maximum] of the exposure itself; 0 marks no data. */
  steps?: { values: Uint16Array; minimum: number; maximum: number };
};

type RawFrame = Pick<ViewerFrame, "width" | "height" | "pixels" | "steps">;
const decodedFrames = new WeakMap<RawFrame, Float64Array>();

export function pixelsForFrame(frame: RawFrame): Float64Array {
  const cached = decodedFrames.get(frame);
  if (cached) return cached;
  let pixels: Float64Array;
  if (frame.steps) {
    const { values, minimum, maximum } = frame.steps, count = frame.width * frame.height;
    if (values.length !== count) throw new Error("Incomplete FITS pixel buffer. Reload this frame.");
    const step = (maximum - minimum) / 65534;
    pixels = new Float64Array(count);
    // Steps arrive with the top row first; the viewer draws FITS order, bottom row first.
    for (let row = 0; row < frame.height; row++) {
      const source = row * frame.width, target = (frame.height - 1 - row) * frame.width;
      for (let x = 0; x < frame.width; x++) { const q = values[source + x]; pixels[target + x] = q ? minimum + (q - 1) * step : NaN; }
    }
  } else if (frame.pixels) {
    // Full-detail frames may also use float32 transport when the producer has
    // verified an exact float64 round trip. Always decode into Float64Array.
    const compact = frame.pixels.dtype === "float32-le";
    if ((!compact && frame.pixels.dtype !== "float64-le") || frame.pixels.encoding !== "base64") throw new Error("Unsupported FITS display format.");
    pixels = decodeFitsPixels(frame.pixels.data, frame.width, frame.height, compact ? 4 : 8);
  } else throw new Error("Unsupported FITS display format.");
  decodedFrames.set(frame, pixels);
  return pixels;
}

const littleEndian = new Uint8Array(new Uint16Array([1]).buffer)[0] === 1;

export function decodeFitsPixels(encoded: string, width: number, height: number, bytesPerPixel: 4 | 8 = 8): Float64Array {
  const count = width * height;
  if (!Number.isSafeInteger(width) || !Number.isSafeInteger(height) || !Number.isSafeInteger(count) || width < 1 || height < 1) throw new Error("Invalid FITS dimensions.");
  const decoder = Uint8Array as typeof Uint8Array & { fromBase64?: (value: string) => Uint8Array };
  let bytes: Uint8Array;
  if (typeof decoder.fromBase64 === "function") {
    // Decode straight into bytes instead of allocating a large binary string
    // and copying it character by character on the browser's main thread.
    bytes = decoder.fromBase64(encoded);
  } else {
    const binary = atob(encoded);
    if (binary.length !== count * bytesPerPixel) throw new Error("Incomplete FITS pixel buffer. Reload this frame.");
    bytes = new Uint8Array(binary.length);
    for (let index = 0; index < binary.length; index++) bytes[index] = binary.charCodeAt(index);
  }
  if (bytes.byteLength !== count * bytesPerPixel) throw new Error("Incomplete FITS pixel buffer. Reload this frame.");
  if (littleEndian && bytes.byteOffset % bytesPerPixel === 0) {
    return bytesPerPixel === 8 ? new Float64Array(bytes.buffer, bytes.byteOffset, count)
      : new Float64Array(new Float32Array(bytes.buffer, bytes.byteOffset, count));
  }
  const source = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  const pixels = new Float64Array(count);
  for (let index = 0; index < count; index++) pixels[index] = bytesPerPixel === 4 ? source.getFloat32(index * 4, true) : source.getFloat64(index * 8, true);
  return pixels;
}

export function displayByte(value: number, black: number, white: number, stretch: DisplayStretch, inverted: boolean): number {
  if (!Number.isFinite(value)) return 0;
  let scaled = white > black ? Math.max(0, Math.min(1, (value - black) / (white - black))) : 0;
  if (stretch === "sqrt") scaled = Math.sqrt(scaled);
  if (stretch === "log") scaled = Math.log1p(1000 * scaled) / Math.log1p(1000);
  if (stretch === "asinh") scaled = Math.asinh(10 * scaled) / Math.asinh(10);
  return Math.round((inverted ? 1 - scaled : scaled) * 255);
}

export function displayRgba(pixels: Float64Array, width: number, height: number,
  black: number, white: number, stretch: DisplayStretch, inverted: boolean, result: Uint8ClampedArray = new Uint8ClampedArray(width * height * 4)): Uint8ClampedArray {
  for (let y = 0; y < height; y++) {
    for (let x = 0; x < width; x++) {
      // FITS coordinates increase upwards. Flip only the display, not the data.
      const value = displayByte(pixels[y * width + x], black, white, stretch, inverted);
      const offset = ((height - 1 - y) * width + x) * 4;
      result[offset] = result[offset + 1] = result[offset + 2] = value;
      result[offset + 3] = 255;
    }
  }
  return result;
}

export function fitsPixelAt(pixels: Float64Array, width: number, height: number, fractionX: number, fractionY: number) {
  const x = Math.max(0, Math.min(width - 1, Math.floor(fractionX * width)));
  const y = Math.max(0, Math.min(height - 1, height - 1 - Math.floor(fractionY * height)));
  return { x, y, value: pixels[y * width + x] };
}

export function fitsClickPixel(pixels: Float64Array, width: number, height: number,
  bounds: { left: number; top: number; width: number; height: number }, clientX: number, clientY: number) {
  if (bounds.width <= 0 || bounds.height <= 0) return null;
  const fractionX = (clientX - bounds.left) / bounds.width;
  const fractionY = (clientY - bounds.top) / bounds.height;
  if (!Number.isFinite(fractionX) || !Number.isFinite(fractionY)
    || fractionX < 0 || fractionX >= 1 || fractionY < 0 || fractionY >= 1) return null;
  return fitsPixelAt(pixels, width, height, fractionX, fractionY);
}

export function fitsPointerDragged(start: { x: number; y: number }, clientX: number, clientY: number) {
  return Math.hypot(clientX - start.x, clientY - start.y) > 4;
}

export function fitsMarkerPosition(pixel: readonly [number, number], width: number, height: number) {
  return { left: `${(pixel[0] + .5) / width * 100}%`, top: `${(height - pixel[1] - .5) / height * 100}%` };
}
