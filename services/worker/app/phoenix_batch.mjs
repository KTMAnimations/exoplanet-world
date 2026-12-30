//only the low resolution visible library
const root = "https://ftp.gwdg.de/pub/misc/phoenix/SpecInt50FITS/PHOENIX-ACES-AGSS-COND-SPECINT-2011/";
const resource = /^Z([+-]\d\.\d)\/(?:lte(\d{5})-(\d\.\d{2})\1\.PHOENIX-ACES-AGSS-COND-SPECINT-2011\.fits)?$/;
export const PHOENIX_LIMIT = 512_000;

export function validPhoenixBatch(urls) {
  if (!Array.isArray(urls) || urls.length < 2 || urls.length > 3 || new Set(urls).size !== urls.length) return false;
  return urls.every(url => typeof url === "string" && url.startsWith(root) && resource.test(url.slice(root.length))
    && url.endsWith("/") === urls[0].endsWith("/"));
}

function matches(url, bytes) {
  if (url.endsWith("/")) {
    const page = bytes.toString("utf8");
    return page.includes("Index of " + new URL(url).pathname) && /href="lte[^"]+\.fits"/.test(page) && /<\/html>\s*$/i.test(page);
  }
  if (bytes.length !== 334080) return false;
  const [, metal, temperature, gravity] = resource.exec(url.slice(root.length));
  const header = bytes.toString("ascii", 0, 2880);
  const value = name => Number(header.match(new RegExp(name + " +=\\s*([^ /]+)"))?.[1]);
  return header.startsWith("SIMPLE  =                    T") && value("NAXIS1") === 510 && value("NAXIS2") === 78
    && value("PHXTEFF") === Number(temperature) && value("PHXLOGG") === Number(gravity) && value("PHXM_H") === Number(metal);
}

async function read(url, fetchOne) {
  const response = await fetchOne(url);
  const length = response.headers.get("content-length");
  if (response.status !== 200 || !response.body || response.headers.has("content-range") || Number(length) > PHOENIX_LIMIT) {
    await response.body?.cancel();
    throw Error("Incomplete PHOENIX response");
  }
  const chunks = [];
  let size = 0;
  for await (const chunk of response.body) {
    size += chunk.byteLength;
    if (size > PHOENIX_LIMIT) throw Error("PHOENIX response exceeds its limit");
    chunks.push(chunk);
  }
  const bytes = Buffer.concat(chunks);
  const encoding = response.headers.get("content-encoding")?.toLowerCase();
  if (length !== null && (!encoding || encoding === "identity") && Number(length) !== size || !matches(url, bytes))
    throw Error("Unexpected PHOENIX response");
  const prefix = Buffer.alloc(4);
  prefix.writeUInt32BE(size);
  return { prefix, bytes, immutable: url.endsWith(".fits") && Number(length) === size };
}

export async function downloadPhoenixBatch(urls, fetchOne) {
  if (!validPhoenixBatch(urls)) throw Error("Invalid PHOENIX request");
  //keep quota until every transfer settles
  const replies = await Promise.allSettled(urls.map(url => read(url, fetchOne)));
  const parts = replies.map(reply => {
    if (reply.status === "rejected") throw reply.reason;
    return reply.value;
  });
  return { data: Buffer.concat(parts.flatMap(part => [part.prefix, part.bytes])),
    headers: { "x-phoenix-files": String(parts.length), "cache-control": parts.every(part => part.immutable)
      ? "private, max-age=31536000, immutable" : "private, max-age=86400" } };
}
