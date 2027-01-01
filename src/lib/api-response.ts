const sentence = (text: string) => text.trim().replace(/[.!:]+$/, "");
export const detectorGainReview = "Select frames with the same detector gain before retrying.";
export const limbReview = "Limb darkening could not be calculated. Review the stellar parameters.";
export const orbitReview = "The orbit fit did not converge. Review the orbital parameters and frame times.";

//keep scientific failures separate from outages
export function fitIssue(job: { error?: string | null; progress?: number }) {
  const error = job.error ?? "";
  if (/Retained science frames have different (?:CCD)?GAIN; reduce each detector\/filter group separately\./.test(error))
    return { kind: "gain" as const, title: "Mixed detector gains", message: detectorGainReview, action: "Review frames" };
  if (job.progress === 24 && (/^QhullError: QH6154 Qhull precision error: Initial simplex is flat\b/.test(error)
    || /^(?:ValueError: )?WD 1856\+534 limb darkening (?:requires |is unavailable )/.test(error)))
    return { kind: "limb" as const, title: "Limb darkening unavailable", message: limbReview, action: "Review fit parameters" };
  if ((job.progress === 75 || job.progress === 76) && error === "Failed to find a solution in 10000 loops")
    return { kind: "orbit" as const, title: "Orbit fit failed", message: orbitReview, action: "Review fit parameters" };
  return null;
}

export function scienceRuntimeNeedsReload(message: string): boolean {
  return /Science download returned HTTP 404|Scientific files unavailable\. Reload this page\.|The browser science download failed its integrity check/.test(message);
}

//keep full failure in logs
export function conciseErrorMessage(message: string, context = "Could not complete this action"): string {
  let text = message.trim();
  if (/Science download returned HTTP 404|Scientific files unavailable\. Reload this page\./.test(text)) return "Scientific files unavailable. Reload this page.";
  if (/browser's 768 MiB limit/i.test(text)) return "Dataset too large for Local. Use Server.";
  if (/No usable target measurement was found in any retained frame/.test(text)) return "EXOTIC could not measure the selected target in any frame. Check the target selection or use another dataset.";
  if (/MemoryError|unable to allocate|out of memory|memory allocation failed/i.test(text)) return "Not enough memory to finish this operation.";
  if (/QuotaExceededError|storage quota (?:exceeded|exhausted)/i.test(text)) return "Browser storage is full. Free some space.";
  if (/ENOSPC|No space left on device/i.test(text)) return "Storage is full. Try again later.";
  if (/^The (?:browser could not read the saved observation file|saved observation file is unavailable)\b/i.test(text)) return "Original file unavailable. Reconnect it.";
  if (/WebAssembly\.RuntimeError|memory access out of bounds|Pyodide already .*can no longer be used/i.test(text)) return "Scientific runtime stopped. Try again.";
  if (/Traceback \(most recent call last\)|\n\s*at /m.test(text)) {
    text = text.split("\n").reverse().find(line => /^[\w.]+(?:Error|Exception):/.test(line.trim()))?.trim() ?? "";
  }
  text = text.replace(/^(?:(?:EXOTIC reduction failed|Unexpected worker error|PythonError|Error|ValueError|RuntimeError|NonFiniteReferenceStar|FitSetupError|CandidateFitError):\s*)+/, "").trim();
  //preserve lost target counts for auto
  const lost = /^(?:LostTarget: )?(EXOTIC lost the target star in \d+ of \d+ frames)\b/.exec(text);
  if (lost) return `${lost[1]}. Check the target position and image alignment.`;
  if (!text || text.length > 200 || /<\/?(?:html|body|!doctype)|^(?:TypeError|SyntaxError|ReferenceError|AttributeError|KeyError|FileNotFoundError|PermissionError|OSError):/i.test(text)) {
    return `${sentence(context)}. Try again.`;
  }
  return text;
}

export function apiErrorMessage(error: unknown, context: string): string {
  const name = error && typeof error === "object" && "name" in error ? error.name : "";
  const message = typeof error === "string" ? error
    : error && typeof error === "object" && "message" in error && typeof error.message === "string" ? error.message : "";
  const action = sentence(context);
  if (name === "AbortError") return "Request cancelled.";
  if (name === "TimeoutError") return `${action}. Request timed out. Try again.`;
  if (name === "QuotaExceededError") return "Browser storage is full. Free some space.";
  if (name === "TypeError") return /failed to fetch|fetch failed|load failed|network(?:error| request failed)/i.test(message)
    ? `${action}. Check your connection.` : `${action}. Try again.`;
  if (name === "SyntaxError") return `${action}. Invalid response. Try again.`;
  return conciseErrorMessage(message, context);
}

export class ApiResponseError extends Error {
  readonly status: number;
  constructor(status: number, message: string, cause?: unknown) {
    super(message, { cause });
    this.name = "ApiResponseError";
    this.status = status;
  }
}

function responseError(response: Response, context: string, cause?: unknown) {
  const action = sentence(context);
  const message = response.status === 401 ? "Sign in to continue."
    : response.status === 403 ? "Access denied. Reload and try again."
      : response.status === 408 || response.status === 504 ? `${action}. Request timed out. Try again.`
        : response.status === 413 ? "Request too large."
          : response.status === 429 ? "Too many requests. Try again shortly."
            : response.status === 507 ? "Storage is low. Try again later."
              : response.status >= 500 ? `${action}. Service unavailable. Try again shortly.`
                : `${action}. Invalid response. Try again.`;
  return new ApiResponseError(response.status, message, cause);
}

export async function readApiPayload<T>(response: Response, context: string): Promise<T> {
  let body: string;
  try { body = await response.text(); }
  catch (error) { throw new Error(apiErrorMessage(error, context), { cause: error }); }
  let payload: T & { error?: string };
  try {
    payload = JSON.parse(body);
    if (payload === null || typeof payload !== "object" || Array.isArray(payload)) throw new Error("Invalid API payload");
  } catch {
    if (response.status === 204 && !body.trim()) return {} as T;
    if (response.status === 401 || response.status === 403) throw responseError(response, context, body);
    //short plain text errors stay readable
    if (response.status >= 400 && response.status < 500 && response.headers.get("content-type")?.startsWith("text/plain")
      && body.trim().length > 0 && body.trim().length <= 160 && !/[<>\n{}]/.test(body)) {
      throw new ApiResponseError(response.status, conciseErrorMessage(body, context), body);
    }
    throw responseError(response, context, body);
  }
  return payload;
}

export async function readApiResponse<T>(response: Response, context: string): Promise<T> {
  const payload = await readApiPayload<T & { error?: string }>(response, context);
  if (!response.ok) {
    const detail = payload.error || (payload as { detail?: unknown }).detail;
    if (typeof detail === "string" && detail.trim()) throw new ApiResponseError(response.status, conciseErrorMessage(detail, context), payload);
    if (Array.isArray(detail)) {
      const first = detail.find(item => item && typeof item.msg === "string");
      if (first) {
        const field = Array.isArray(first.loc) ? first.loc.filter((part: unknown) => typeof part === "string" && part !== "body").at(-1) : null;
        throw new ApiResponseError(response.status, conciseErrorMessage(`${field ? `${field}: ` : ""}${first.msg}`, context), payload);
      }
    }
    throw responseError(response, context, payload);
  }
  return payload;
}
