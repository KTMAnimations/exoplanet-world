/** Keep proxy error pages and expired sessions out of JSON parsers. */
export function apiErrorMessage(error: unknown, context: string): string {
  const name = error && typeof error === "object" && "name" in error ? error.name : "";
  if (name === "TimeoutError" || name === "AbortError") return `${context}. The request timed out. Try again.`;
  if (name === "TypeError") return `${context}. Check your connection and try again.`;
  if (name === "SyntaxError") return `${context}. The server returned an unexpected response. Try again.`;
  return error instanceof Error ? error.message : `${context}. Try again.`;
}

export async function readApiPayload<T>(response: Response, context: string): Promise<T> {
  let body: string;
  try { body = await response.text(); }
  catch (error) { throw new Error(apiErrorMessage(error, context)); }
  let payload: T & { error?: string };
  try {
    payload = JSON.parse(body);
    if (payload === null || typeof payload !== "object") throw new Error("Invalid API payload");
  } catch {
    const hint = response.status === 504 ? " The server timed out. Try again."
      : response.redirected ? " Your session may have expired. Sign in again."
        : " The server returned an unexpected response. Try again.";
    throw new Error(`${context} (HTTP ${response.status}).${hint}`);
  }
  return payload;
}

export async function readApiResponse<T>(response: Response, context: string): Promise<T> {
  const payload = await readApiPayload<T & { error?: string }>(response, context);
  if (!response.ok) throw new Error(typeof payload.error === "string" ? payload.error : `${context} (HTTP ${response.status}).`);
  return payload;
}
