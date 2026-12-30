const irsa = "https://irsa.ipac.caltech.edu/TAP/sync";
const mirrors = new Set(["https://gea.esac.esa.int/tap-server/tap/sync", "https://gaia.ari.uni-heidelberg.de/tap/sync", irsa]);
const columns = ["source_id", "ra", "dec", "phot_g_mean_mag", "bp_rp", "ruwe", "phot_g_mean_flux_over_error",
  "phot_variable_flag", "pmra", "pmdec", "ref_epoch"];
const select = `SELECT TOP 2000 ${columns.join(",")} FROM gaiadr3.gaia_source WHERE CONTAINS(POINT('ICRS',ra,dec),CIRCLE('ICRS',`;
const irsaSelect = select.replace("gaiadr3.gaia_source", "gaia_dr3_source");
const cache = new Map<string, { saved: number; bytes: Buffer<ArrayBuffer> }>();
const pending = new Map<string, Promise<Buffer<ArrayBuffer>>>();
const maxBytes = 5_000_000;

//only the worker's public cone queries
function gaiaField(url: URL, body: string) {
  if (!mirrors.has(url.href) || body.length > 1000) return;
  const form = new URLSearchParams(body);
  if (form.size !== 5 || form.get("REQUEST") !== "doQuery" || form.get("LANG") !== "ADQL"
    || form.get("FORMAT") !== "csv" || form.get("MAXREC") !== "2000") return;
  const query = form.get("QUERY")?.trim().replace(/\s+/g, " ").replace(/, /g, ",");
  const prefix = url.href === irsa ? irsaSelect : select;
  if (!query?.startsWith(prefix)) return;
  const suffix = query.slice(prefix.length);
  const cone = /^(\d{1,3}\.\d{8}),(-?\d{1,2}\.\d{8}),(\d{1,3}\.\d{8})\)\)=1 AND phot_g_mean_mag<(17|21) ORDER BY phot_g_mean_mag ASC$/.exec(suffix);
  if (!cone) return;
  const [ra, dec, radius, limit] = cone.slice(1).map(Number);
  if (ra >= 360 || Math.abs(dec) > 90 || radius <= 0 || radius > 180) return;
  return { query: select + suffix, ra, dec, radius, limit };
}

type Field = NonNullable<ReturnType<typeof gaiaField>>;
const numeric = (text: string) => /^[+-]?(?:\d+\.?\d*|\.\d+)(?:e[+-]?\d+)?$/i.test(text) && Number.isFinite(Number(text));
const fields = (line: string) => line.split(",", columns.length + 1).map(value => value.trim().replace(/^"([^"]*)"$/, "$1"));

function complete(bytes: Buffer, field: Field) {
  const lines = new TextDecoder("utf-8", { fatal: true }).decode(bytes).split(/\r?\n/, 2003);
  if (lines.pop() !== "" || lines.length < 2 || lines.length > 2001) return false;
  const header = fields(lines.shift()!.toLowerCase());
  const order = columns.map(name => header.indexOf(name));
  if (header.length !== columns.length || order.includes(-1)) return false;
  const radians = Math.PI / 180;
  const edge = Math.sin((field.radius + 1e-6) * radians / 2) ** 2;
  const seen = new Set<string>();
  for (const line of lines) {
    if (line.length > 2048) return false;
    const values = fields(line);
    if (values.length !== columns.length) return false;
    const [id, ra, dec, magnitude, color, ruwe, flux, variability, pmra, pmdec, epoch] = order.map(i => values[i]);
    if (!/^\d{1,19}$/.test(id) || seen.has(id) || ![ra, dec, magnitude].every(numeric)
      || Number(ra) < 0 || Number(ra) >= 360 || Math.abs(Number(dec)) > 90 || Number(magnitude) > field.limit
      || !/^[a-z_]*$/i.test(variability) || [color, ruwe, flux, pmra, pmdec, epoch].some(value =>
        value && !/^(?:null|nan)$/i.test(value) && !numeric(value))) return false;
    //reject unrelated fields across ra zero
    const distance = Math.sin((Number(dec) - field.dec) * radians / 2) ** 2
      + Math.cos(Number(dec) * radians) * Math.cos(field.dec * radians) * Math.sin((Number(ra) - field.ra) * radians / 2) ** 2;
    if (distance > edge) return false;
    seen.add(id);
  }
  return true;
}

async function readField(url: URL, body: string, field: Field) {
  //python owns failover to the other mirror
  const reply = await fetch(url, { method: "POST", body, redirect: "error", cache: "no-store", signal: AbortSignal.timeout(url.href === irsa ? 20_000 : 15_000),
    headers: { Accept: "text/csv", "Content-Type": "application/x-www-form-urlencoded" } });
  const length = reply.headers.get("content-length");
  const encoding = reply.headers.get("content-encoding")?.toLowerCase();
  if (reply.status !== 200 || !reply.body || reply.headers.has("content-range") || /html|xml|json/i.test(reply.headers.get("content-type") ?? "")
    || length !== null && (!/^\d+$/.test(length) || !Number(length) || Number(length) > maxBytes)) {
    await reply.body?.cancel();
    throw new Error("Incomplete Gaia response");
  }
  const reader = reply.body.getReader(), chunks: Uint8Array[] = [];
  let size = 0;
  while (true) {
    const item = await reader.read();
    if (item.done) break;
    size += item.value.byteLength;
    if (size > maxBytes) { await reader.cancel(); throw new Error("Gaia response exceeds field limit"); }
    chunks.push(item.value);
  }
  const bytes = Buffer.concat(chunks);
  if (length !== null && (!encoding || encoding === "identity") && size !== Number(length) || !complete(bytes, field))
    throw new Error("Invalid Gaia response");
  if (size <= 512_000) {
    cache.set(field.query, { saved: Date.now(), bytes });
    if (cache.size > 24) cache.delete(cache.keys().next().value!);
  }
  return bytes;
}

export async function browserGaiaField(url: URL, body: string) {
  const field = gaiaField(url, body);
  if (!field) return;
  const saved = cache.get(field.query);
  if (saved) {
    cache.delete(field.query);
    const age = Date.now() - saved.saved;
    if (age >= 0 && age < 600_000) { cache.set(field.query, saved); return saved.bytes; }
  }
  //keep mirror failures independent
  const key = url.href + field.query;
  const active = pending.get(key);
  if (active) return active;
  const request = readField(url, body, field);
  if (pending.size >= 24) return request;
  pending.set(key, request);
  try { return await request; } finally { pending.delete(key); }
}
