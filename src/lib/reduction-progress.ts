/** Counts describe the current phase; the job percentage is an overall estimate. */
export function reductionProgress(message: string): { label: string; percent: number } | null {
  const phases: [RegExp, string][] = [
    [/^Preparing Local · (\d+) of (\d+) steps · .+$/, "Local startup steps"],
    [/^Loading scientific libraries · (\d+) of (\d+) packages$/, "Scientific libraries"],
    [/^Downloading analysis files · (\d+) of (\d+) bytes$/, "Analysis file download"],
    [/^(?:Downloading|Checking saved|Retrying) (?:(?:LCO|Liverpool|ESO|NOIRLab) )?FITS (\d+) of (\d+)$/, "FITS download"],
    [/^Downloading frames (\d+) of (\d+)$/, "Original frame transfer"],
    [/^Downloaded (\d+) of (\d+) original frames…$/, "Original frame transfer"],
    [/^Downloaded (\d+) of (\d+) MB · \d+ of \d+ original frames$/, "Original frame transfer"],
    [/^Extracting files (\d+) of (\d+)$/, "Archive extraction"],
    [/^Verifying imported FITS (\d+) of (\d+)$/, "FITS verification"],
    [/^Reading FITS headers (\d+) of (\d+)$/, "FITS headers"],
    [/^Preparing EXOTIC images (\d+) of (\d+)$/, "Image preparation"],
    [/^Checking EXOTIC FITS (\d+) of (\d+)$/, "EXOTIC input checks"],
    [/^Reading EXOTIC timestamps (\d+) of (\d+)$/, "Exposure timestamps"],
    [/^Registered (\d+) of (\d+) frames$/, "Frame registration"],
    [/^Registering frame (\d+) of (\d+)$/, "Frame registration"],
    [/^Testing photometry · (\d+) of (\d+) combinations$/, "Photometry combinations"],
  ];
  for (const [pattern, label] of phases) {
    const match = pattern.exec(message);
    if (!match) continue;
    const count = Number(match[1]), total = Number(match[2]);
    // Older workers announce a frame when they start it.
    const completed = message.startsWith("Registering frame ") ? count - 1 : count;
    if (!Number.isSafeInteger(completed) || !Number.isSafeInteger(total)
      || total <= 0 || completed < 0 || count > total) return null;
    // Very long downloads and grids can otherwise round up to 100% early.
    return { label, percent: completed === total ? 100 : Math.min(99.9, Math.round(completed / total * 1000) / 10) };
  }
  const copy = /^Copying original input · (\d+)%$/.exec(message);
  if (copy && Number(copy[1]) <= 100) return {label:"Original input copy",percent:Number(copy[1])};
  const fit = /^EXOTIC posterior fit · current pass (\d+(?:\.\d+)?)%$/.exec(message);
  if (fit) {
    const percent = Number(fit[1]);
    if (percent >= 0 && percent <= 100) return { label: "Current fit pass", percent };
  }
  return null;
}
