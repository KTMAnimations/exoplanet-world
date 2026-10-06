/** Keep proxy error pages and expired sessions out of JSON parsers. */
export async function readApiResponse<T>(response: Response, context: string): Promise<T> {
  const body = await response.text();
  let payload: T & { error?: string };
  try {
    payload = JSON.parse(body);
  } catch {
    const hint = response.status === 504 ? " The server timed out. Try again."
      : response.redirected ? " Your session may have expired. Sign in again."
        : " The server returned an unexpected response. Try again.";
    throw new Error(`${context} (HTTP ${response.status}).${hint}`);
  }
  if (!response.ok) throw new Error(payload?.error ?? `${context} (HTTP ${response.status}).`);
  return payload;
}
