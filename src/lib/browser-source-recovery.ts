/** Only original-input read failures can be repaired by choosing the source again. */
export function browserSourceNeedsReconnect(job: { sourceUnavailable?: boolean; error?: string | null }): boolean {
  return job.sourceUnavailable === true
    // Recognize saved failures from workers predating the structured flag.
    || /^The (?:browser could not read the saved observation file|saved observation file is unavailable)\b/i.test(job.error ?? "");
}
