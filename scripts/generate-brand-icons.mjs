import { readFile, writeFile } from "node:fs/promises";
import sharp from "sharp";

// Render the code-native SVGs; keep all app icons planet-only.
const appIcon = await readFile(new URL("../public/brand/app-icon.svg", import.meta.url));
const frames = await Promise.all(
  [16, 32, 48, 96].map(async (size) => ({
    size,
    png: await sharp(appIcon).resize(size, size).png().toBuffer(),
  })),
);
const header = Buffer.alloc(6 + frames.length * 16);
header.writeUInt16LE(1, 2);
header.writeUInt16LE(frames.length, 4);
let offset = header.length;
frames.forEach(({ size, png }, index) => {
  const entry = 6 + index * 16;
  header[entry] = size;
  header[entry + 1] = size;
  header.writeUInt16LE(1, entry + 4);
  header.writeUInt16LE(32, entry + 6);
  header.writeUInt32LE(png.length, entry + 8);
  header.writeUInt32LE(offset, entry + 12);
  offset += png.length;
});
await writeFile(
  new URL("../public/favicon.ico", import.meta.url),
  Buffer.concat([header, ...frames.map(({ png }) => png)]),
);
await sharp(appIcon).resize(192, 192).png().toFile(
  new URL("../public/brand/favicon.png", import.meta.url).pathname,
);
await sharp(appIcon).resize(180, 180).png().toFile(
  new URL("../src/app/apple-icon.png", import.meta.url).pathname,
);
