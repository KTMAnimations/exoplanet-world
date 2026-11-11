// A separate process keeps synchronous Python downloads from blocking Node's
// fetch event loop. One deadline bounds both attempts, including body reads.
import { pathToFileURL } from "node:url";
import { setTimeout as delay } from "node:timers/promises";
import { realpathSync } from "node:fs";
import { readFile } from "node:fs/promises";
import path from "node:path";

// Matches nasa_snapshot.SAVED_URL: the worker's saved copy of NASA's PS table.
export const SAVED_NASA_URL = "https://exoplanet.world/api/nasa-ps";

export async function savedNasaCatalog(workRoot = process.env.EXOPLANET_WORLD_WORK_ROOT || process.env.EXORELAY_WORK_ROOT || "/work") {
  const folder = path.join(workRoot, "nasa-ps");
  try {
    const metadata = JSON.parse(await readFile(path.join(folder, "ps.json"), "utf8"));
    if (typeof metadata.sha256 !== "string" || metadata.file !== `ps-${metadata.sha256.slice(0, 16)}.csv`
        || !Number.isFinite(metadata.retrieved_at)) throw Error("Invalid saved NASA catalog");
    const data = await readFile(path.join(folder, metadata.file));
    if (data.length > 64 * 1024 ** 2) throw Error("Saved NASA catalog exceeds its limit");
    // The engine checks the checksum and age before using any row.
    return { status: 200, data: data.toString("base64"), headers: { "content-type": "text/csv",
      "x-exoplanet-world-retrieved-at": String(metadata.retrieved_at), "x-exoplanet-world-sha256": metadata.sha256 } };
  } catch {
    return { status: 404, headers: {}, data: "" };
  }
}

export async function downloadReference(request, { fetchImpl = fetch, sleep = delay, timeoutMs = 60_000 } = {}) {
  if (request.url === SAVED_NASA_URL && request.method === "GET") return savedNasaCatalog();
  const url = new URL(request.url);
  if (!["https:", "http:"].includes(url.protocol) || url.username || url.password
      || !["GET", "POST"].includes(request.method)) throw Error("Invalid public reference request");
  const address = process.env.EXOPLANET_WORLD_SCIENCE_REFERENCE_PROXY
    ? `${process.env.EXOPLANET_WORLD_SCIENCE_REFERENCE_PROXY}?${new URLSearchParams({ url: url.href })}` : url;
  const signal = AbortSignal.timeout(timeoutMs);
  const limit = url.hostname === "naif.jpl.nasa.gov" ? 128 * 1024 ** 2 : 32 * 1024 ** 2;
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
      return { status: response.status, headers: Object.fromEntries(response.headers),
        data: Buffer.concat(chunks).toString("base64") };
    } catch (error) {
      if (request.method === "GET" && attempt === 0 && !signal.aborted && !error.permanent) {
        await sleep(500, undefined, { signal });
        continue;
      }
      const reason = error.cause?.code || error.cause?.message || error.message;
      // Do not expose catalogue queries, proxy addresses or request bodies.
      throw Error(`Public reference ${url.hostname}${url.pathname}: ${reason}`, { cause: error });
    }
  }
}

if (process.argv[1] && import.meta.url === pathToFileURL(realpathSync(process.argv[1])).href) {
  let input = "";
  for await (const chunk of process.stdin) input += chunk;
  try {
    process.stdout.write(JSON.stringify(await downloadReference(JSON.parse(input))));
  } catch (error) {
    process.stderr.write(`${error.message}\n`);
    process.exitCode = 1;
  }
}
