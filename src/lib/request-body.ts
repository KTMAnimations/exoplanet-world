/** Read a JSON request body up to a byte limit. */
export async function jsonBody(request: Request, maxBytes = 16_384) {
  const reader = request.body?.getReader();
  if (!reader) throw new Response("Request body required.", { status: 400 });
  const chunks: Uint8Array[] = [];
  let bytes = 0;
  while (true) {
    const { value, done } = await reader.read();
    if (done) break;
    bytes += value.byteLength;
    if (bytes > maxBytes) { await reader.cancel(); throw new Response("Request too large.", { status: 413 }); }
    chunks.push(value);
  }
  try { return JSON.parse(Buffer.concat(chunks).toString()); }
  catch { throw new Response("Invalid request.", { status: 400 }); }
}
