/** Fail before upload when a cached worker still returns the old JSON protocol. */
export function browserReferenceImage(value: unknown): Uint8Array<ArrayBuffer> {
  const image = value && typeof value === "object" && "image" in value ? value.image : null;
  if (!(image instanceof Uint8Array) || image.byteLength < 2880
    || image[0] !== 83 || image[1] !== 73 || image[2] !== 77 || image[3] !== 80 || image[4] !== 76 || image[5] !== 69) {
    throw new Error("The browser science runtime is out of date. Reload this workspace and try again; your saved observation is preserved.");
  }
  return image as Uint8Array<ArrayBuffer>;
}
