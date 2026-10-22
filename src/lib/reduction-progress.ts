/** Counts describe the current phase; the job percentage is an overall estimate. */
export function reductionProgress(message: string): { label: string; percent: number } | null {
  const phases: [RegExp, string][] = [
    [/^Downloading (?:LCO )?FITS (\d+) of (\d+)$/, "FITS download"],
    [/^Extracting files (\d+) of (\d+)$/, "Archive extraction"],
    [/^Verifying imported FITS (\d+) of (\d+)$/, "FITS verification"],
    [/^Reading FITS headers (\d+) of (\d+)$/, "FITS headers"],
    [/^Preparing EXOTIC images (\d+) of (\d+)$/, "Image preparation"],
    [/^Checking EXOTIC FITS (\d+) of (\d+)$/, "EXOTIC input checks"],
    [/^Reading EXOTIC timestamps (\d+) of (\d+)$/, "Exposure timestamps"],
    [/^Registering frame (\d+) of (\d+)$/, "Frame registration"],
    [/^Testing photometry · (\d+) of (\d+) combinations$/, "Photometry combinations"],
  ];
  for (const [pattern, label] of phases) {
    const match = pattern.exec(message);
    if (!match) continue;
    const completed = Number(match[1]), total = Number(match[2]);
    if (!Number.isSafeInteger(completed) || !Number.isSafeInteger(total)
      || total <= 0 || completed < 0 || completed > total) return null;
    return { label, percent: Math.round(completed / total * 1000) / 10 };
  }
  const fit = /^EXOTIC posterior fit · current pass (\d+(?:\.\d+)?)%$/.exec(message);
  if (fit) {
    const percent = Number(fit[1]);
    if (percent >= 0 && percent <= 100) return { label: "Current fit pass", percent };
  }
  return null;
}
