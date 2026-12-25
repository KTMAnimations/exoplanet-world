//only read failures can reconnect source
export function browserSourceNeedsReconnect(job: { sourceUnavailable?: boolean; error?: string | null }): boolean {
  return job.sourceUnavailable === true
    //catch failures from older workers
    || /^The (?:browser could not read the saved observation file|saved observation file is unavailable)\b/i.test(job.error ?? "");
}
