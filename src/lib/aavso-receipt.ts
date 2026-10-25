/** A confirmed AAVSO Exosite record, or null. Shared by the server and the browser runtime. */
export function receiptUrl(receipt: string | null | undefined) {
  if (!receipt) return null;
  try {
    const url = new URL(receipt);
    return url.protocol === "https:" && url.hostname === "apps.aavso.org" && /^\/exosite\/(g|d)\/[1-9]\d*\/?$/.test(url.pathname) && !url.search && !url.hash ? url.toString() : null;
  } catch { return null; }
}
