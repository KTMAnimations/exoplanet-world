// Bounded public reference downloads for the Node-hosted science interpreter.
// A separate process permits the same synchronous Python request interface used
// by the browser worker, without blocking Node's own fetch event loop.
let input = "";
for await (const chunk of process.stdin) input += chunk;
try {
  const request = JSON.parse(input);
  const url = new URL(request.url);
  if (!["https:", "http:"].includes(url.protocol) || url.username || url.password
      || !["GET", "POST"].includes(request.method)) throw Error("Invalid public reference request");
  const address = process.env.EXOPLANET_WORLD_SCIENCE_REFERENCE_PROXY
    ? `${process.env.EXOPLANET_WORLD_SCIENCE_REFERENCE_PROXY}?${new URLSearchParams({ url: url.href })}` : url;
  const response = await fetch(address, { method: request.method, body: request.body ?? undefined,
    headers: request.body ? { "Content-Type": "application/x-www-form-urlencoded" } : {},
    redirect: "error", signal: AbortSignal.timeout(60_000) });
  const limit = url.hostname === "naif.jpl.nasa.gov" ? 128 * 1024 ** 2 : 32 * 1024 ** 2;
  if (Number(response.headers.get("content-length")) > limit) throw Error("Public reference download exceeds its limit");
  const chunks = []; let size = 0;
  for await (const chunk of response.body ?? []) {
    size += chunk.length;
    if (size > limit) throw Error("Public reference download exceeds its limit");
    chunks.push(chunk);
  }
  process.stdout.write(JSON.stringify({ status: response.status, headers: Object.fromEntries(response.headers),
    data: Buffer.concat(chunks).toString("base64") }));
} catch (error) {
  process.stderr.write(`${error.message}\n`);
  process.exitCode = 1;
}
