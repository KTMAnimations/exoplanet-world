/** Read-only relay for public catalogue/model bytes. No pixels or science jobs. */
export function validBrowserCatalogQuery(body: string): boolean {
  const form = new URLSearchParams(body);
  const allowed = new Set(["REQUEST", "LANG", "FORMAT", "MAXREC", "QUERY"]);
  return [...form.keys()].every(key => allowed.has(key) && form.getAll(key).length === 1)
    && form.get("REQUEST")?.toLowerCase() === "doquery" && form.get("LANG")?.toUpperCase() === "ADQL"
    && form.get("FORMAT")?.toLowerCase() === "csv" && /^\d{1,4}$/.test(form.get("MAXREC") ?? "")
    && Number(form.get("MAXREC")) >= 1 && Number(form.get("MAXREC")) <= 2000
    && /^\s*SELECT\b/i.test(form.get("QUERY") ?? "");
}

export function allowedBrowserCatalog(address: string, method: string): URL | null {
  let url: URL;
  try { url = new URL(address); } catch { return null; }
  if (!['https:', 'http:'].includes(url.protocol) || url.username || url.password || url.port || address.length > 16000) return null;
  const host = url.hostname, path = url.pathname;
  url.protocol = "https:";
  if (method === "POST") return ["gaia.ari.uni-heidelberg.de", "gea.esac.esa.int"].includes(host) && /\/(?:tap|tap-server\/tap)\/sync$/.test(path) ? url : null;
  if (method !== "GET") return null;
  const allowed = host === "exoplanetarchive.ipac.caltech.edu" && /^\/(TAP\/sync|cgi-bin\/nstedAPI\/nph-nstedAPI|cgi-bin\/I\/DataDownload\/nph-download)$/.test(path)
    || host === "apps.aavso.org" && path.startsWith("/vsp/api/chart/")
    || host === "vsx.aavso.org" && path === "/index.php"
    || ["gaia.ari.uni-heidelberg.de", "gea.esac.esa.int"].includes(host) && /\/(?:tap|tap-server\/tap)\/sync$/.test(path)
    || host === "ftp.gwdg.de" && /^\/pub\/misc\/phoenix\/(?:SpecInt(?:50)?FITS|v3\.0\/SpecInt(?:50)?FITS)\/[A-Za-z0-9_+./-]*$/.test(path) && !path.includes("..")
    || host === "naif.jpl.nasa.gov" && /^\/pub\/naif\/generic_kernels\/spk\/planets\/de4(?:30|32s)\.bsp$/.test(path)
    || host === "maia.usno.navy.mil" && ["/ser7/tai-utc.dat", "/ser7/finals2000A.all"].includes(path)
    || host === "datacenter.iers.org" && (/^\/data\/\d+\/eopc04\.\d+-now$/.test(path) || path === "/data/9/finals2000A.all")
    || host === "hpiers.obspm.fr" && (path.startsWith("/iers/eop/eopc04/") || path === "/iers/bul/bulc/Leap_Second.dat");
  if (!allowed) return null;
  url.protocol = "https:";
  return url;
}

/**
 * How long a browser may keep a relayed answer. A PHOENIX model spectrum is a published file that never changes,
 * and each reduction asks for dozens of them one at a time, so a complete one is kept and not asked for again.
 * Directory listings and catalogue answers can change and are asked again after a day.
 */
export function browserCatalogCacheControl(url: URL, declaredBytes: string | null): string {
  const bytes = Number(declaredBytes);
  // A FITS file is a whole number of 2880-byte blocks. Anything else answering for one is not kept.
  const spectrum = url.hostname === "ftp.gwdg.de" && /\/lte[\w.+-]+\.fits$/.test(url.pathname)
    && Number.isSafeInteger(bytes) && bytes > 0 && bytes % 2880 === 0;
  return spectrum ? "private, max-age=31536000, immutable" : "private, max-age=86400";
}
