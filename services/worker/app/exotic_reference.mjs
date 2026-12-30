//separate process keeps downloads from blocking fetch
import { fileURLToPath, pathToFileURL } from "node:url";
import { spawnSync } from "node:child_process";
import { setTimeout as delay } from "node:timers/promises";
import { realpathSync } from "node:fs";
import { readFile } from "node:fs/promises";
import path from "node:path";
import { downloadPhoenixBatch, PHOENIX_LIMIT } from "./phoenix_batch.mjs";

//matches saved nasa ps table url
export const SAVED_NASA_URL = "https://exoplanet.world/api/nasa-ps";

function binaryKernel(request) {
  return request.method === "GET" && request.body == null && request.phoenix === undefined
    && /^https:\/\/naif\.jpl\.nasa\.gov\/pub\/naif\/generic_kernels\/spk\/planets\/de4(?:30|32s)\.bsp$/.test(request.url);
}

//pass large kernels without base64 in wasm
export function hostReference(input) {
  const binary = binaryKernel(JSON.parse(input));
  const args = [fileURLToPath(import.meta.url)];
  if (binary) args.push("--kernel-bytes");
  const result = spawnSync(process.execPath, args, { input, encoding: binary ? undefined : "utf8",
    maxBuffer: 180 * 1024 ** 2, timeout: 65_000 });
  if (result.error || result.status !== 0)
    throw Error(result.error?.message || result.stderr?.toString() || "Public reference download failed");
  if (!binary) return result.stdout;
  const output = result.stdout;
  const end = output.indexOf(10);
  if (end <= 0 || end > 65_536) throw Error("Invalid kernel response");
  const metadata = output.toString("utf8", 0, end);
  const data = new Uint8Array(output.buffer, output.byteOffset + end + 1, output.byteLength - end - 1);
  if (JSON.parse(metadata).size !== data.byteLength) throw Error("Incomplete kernel response");
  return { metadata, data };
}

export async function savedNasaCatalog(workRoot = process.env.EXOPLANET_WORLD_WORK_ROOT || "/work") {
  const folder = path.join(workRoot, "nasa-ps");
  try {
    const metadata = JSON.parse(await readFile(path.join(folder, "ps.json"), "utf8"));
    if (typeof metadata.sha256 !== "string" || metadata.file !== `ps-${metadata.sha256.slice(0, 16)}.csv`
        || !Number.isFinite(metadata.retrieved_at)) throw Error("Invalid saved NASA catalog");
    const data = await readFile(path.join(folder, metadata.file));
    if (data.length > 64 * 1024 ** 2) throw Error("Saved NASA catalog exceeds its limit");
    //engine checks checksum and age first
    return { status: 200, data: data.toString("base64"), headers: { "content-type": "text/csv",
      "x-exoplanet-world-retrieved-at": String(metadata.retrieved_at), "x-exoplanet-world-sha256": metadata.sha256 } };
  } catch {
    return { status: 404, headers: {}, data: "" };
  }
}

export async function downloadReference(request, options = {}) {
  if (request.phoenix !== undefined) {
    if (request.method !== "GET" || request.body != null || !Array.isArray(request.phoenix)) throw Error("Invalid PHOENIX request");
    const result = await downloadPhoenixBatch([request.url, ...request.phoenix], async url => {
      const item = await downloadBytes({ url, method: "GET" }, options, PHOENIX_LIMIT);
      return new Response(item.data, { status: item.status, headers: item.headers });
    });
    return { status: 200, headers: result.headers, data: result.data.toString("base64") };
  }
  if (request.url === SAVED_NASA_URL && request.method === "GET") return savedNasaCatalog();
  const item = await downloadBytes(request, options);
  return { ...item, data: item.data.toString("base64") };
}

async function downloadBytes(request, { fetchImpl = fetch, sleep = delay, timeoutMs = 60_000 }, maxBytes = Infinity) {
  const url = new URL(request.url);
  if (!["https:", "http:"].includes(url.protocol) || url.username || url.password
      || !["GET", "POST"].includes(request.method)) throw Error("Invalid public reference request");
  const address = process.env.EXOPLANET_WORLD_SCIENCE_REFERENCE_PROXY
    ? `${process.env.EXOPLANET_WORLD_SCIENCE_REFERENCE_PROXY}?${new URLSearchParams({ url: url.href })}` : url;
  const signal = AbortSignal.timeout(timeoutMs);
  const limit = Math.min(maxBytes, url.hostname === "naif.jpl.nasa.gov" ? 128 * 1024 ** 2 : 32 * 1024 ** 2);
  for (let attempt = 0; ; attempt++) {
    try {
      const response = await fetchImpl(address, { method: request.method, body: request.body ?? undefined,
        headers: request.body ? { "Content-Type": "application/x-www-form-urlencoded" } : {},
        redirect: "error", signal });
      if (request.method === "GET" && attempt === 0 && (response.status === 429 || response.status >= 500)) {
        await response.body?.cancel();
        await sleep(500, undefined, { signal });
        continue;
      }
      if (Number(response.headers.get("content-length")) > limit) {
        await response.body?.cancel();
        throw Object.assign(Error("Public reference download exceeds its limit"), { permanent: true });
      }
      const chunks = []; let size = 0;
      for await (const chunk of response.body ?? []) {
        size += chunk.length;
        if (size > limit) throw Object.assign(Error("Public reference download exceeds its limit"), { permanent: true });
        chunks.push(chunk);
      }
      return { status: response.status, headers: Object.fromEntries(response.headers), data: Buffer.concat(chunks) };
    } catch (error) {
      if (request.method === "GET" && attempt === 0 && !signal.aborted && !error.permanent) {
        await sleep(500, undefined, { signal });
        continue;
      }
      const reason = error.cause?.code || error.cause?.message || error.message;
      //hide catalogue queries and proxy addresses
      throw Error(`Public reference ${url.hostname}${url.pathname}: ${reason}`, { cause: error });
    }
  }
}

if (process.argv[1] && import.meta.url === pathToFileURL(realpathSync(process.argv[1])).href) {
  let input = "";
  for await (const chunk of process.stdin) input += chunk;
  try {
    const request = JSON.parse(input);
    if (process.argv[2] === "--kernel-bytes") {
      if (!binaryKernel(request)) throw Error("Invalid kernel request");
      const { status, headers, data } = await downloadBytes(request, {});
      if (status === 206 || "content-range" in headers) throw Error("Incomplete kernel response");
      process.stdout.write(JSON.stringify({ status, headers, size: data.byteLength }) + "\n");
      process.stdout.write(data);
    } else process.stdout.write(JSON.stringify(await downloadReference(request)));
  } catch (error) {
    process.stderr.write(`${error.message}\n`);
    process.exitCode = 1;
  }
}
