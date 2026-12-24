import type { ArchiveRun } from "./microobservatory";

export type AavsoObservation = { id: string; target: string; star: string; observedAt: string; observerCode: string; url: string };
const ROOT = "https://apps.aavso.org/exosite/";
const pending = new Map<string, Promise<AavsoObservation[]>>();
// A read that failed is not repeated for a minute: while Exosite is down, each check would otherwise wait out
// its timeouts again, about 40 seconds, before failing the same way.
const failures = new Map<string, { at: number; error: unknown }>();
const FAILURE_PAUSE = 60_000;

export function aavsoSearchUrl(observerCode: string) {
  return ROOT+"?"+new URLSearchParams({obscode:observerCode,in_notes:"",star_name:"",exoplanet_name:"",start_date:"",end_date:"",results_per_page:"100",search:"true"});
}

function htmlText(value: string) {
  const entities: Record<string, string> = {amp:"&",quot:'"',apos:"'",lt:"<",gt:">",nbsp:" ",raquo:"»"};
  return value.replace(/<[^>]*>/g," ").replace(/&(#x[\da-f]+|#\d+|\w+);/gi, (raw, code: string) => {
    if (!code.startsWith("#")) return entities[code.toLowerCase()] ?? raw;
    const number = code[1].toLowerCase()==="x" ? parseInt(code.slice(2),16) : Number(code.slice(1));
    return number>0 && number<=0x10ffff ? String.fromCodePoint(number) : "";
  }).replace(/\s+/g," ").trim();
}

export function parseAavsoObservations(html: string, observerCode: string) {
  const table = html.match(/<table\b[^>]*\bid=["']results_table["'][^>]*>([\s\S]*?)<\/table>/i)?.[1];
  if (!table) {
    const code = html.match(/<input\b(?=[^>]*\bname=["']obscode["'])(?=[^>]*\bvalue=["']([^"']*)["'])[^>]*>/i)?.[1];
    if (/No results were found/i.test(html) && code?.toUpperCase()===observerCode.toUpperCase()) return {observations:[],next:null};
    throw new Error("AAVSO did not return an observation list. Try again.");
  }
  const headings = [...table.matchAll(/<th\b[^>]*>([\s\S]*?)<\/th>/gi)].map(match=>htmlText(match[1]));
  const columns = ["Star","Exoplanet","Observation Date","Primary Observer"].map(name=>headings.indexOf(name));
  if (columns.some(index=>index<0)) throw new Error("AAVSO's observation list changed. Open your AAVSO records to check.");
  const observations: AavsoObservation[] = [];
  let candidates = 0;
  for (const match of table.matchAll(/<tr\b[^>]*>([\s\S]*?)<\/tr>/gi)) {
    const record = match[1].match(/href=["'](?:https:\/\/apps\.aavso\.org\/exosite\/|\/exosite\/)?g\/([1-9]\d{0,9})\/?["']/i)?.[1];
    if (!record) continue;
    candidates++;
    const cells = [...match[1].matchAll(/<td\b[^>]*>([\s\S]*?)<\/td>/gi)].map(cell=>htmlText(cell[1]));
    const [star,target,observedAt,code] = columns.map(index=>cells[index]);
    if (!star || !target || !/^\d{4}-\d{2}-\d{2}$/.test(observedAt ?? "") || !/^[a-z0-9]{1,10}$/i.test(code ?? "")) throw new Error("AAVSO returned an incomplete observation record.");
    if (code.toUpperCase()===observerCode.toUpperCase()) observations.push({id:record,star,target,observedAt,observerCode:code.toUpperCase(),url:ROOT+`g/${record}/`});
  }
  if (candidates && !observations.length) throw new Error("Could not verify the observer in AAVSO's results.");
  if (!candidates && /<td\b/i.test(table)) throw new Error("AAVSO returned unrecognized observation records.");
  const next = [...html.matchAll(/<a\b([^>]*)>([\s\S]*?)<\/a>/gi)].find(match=>/\brel=["']next["']/i.test(match[1]) || /^(next(?:\s*[›»])?|[›»])$/i.test(htmlText(match[2])))?.[1].match(/\bhref=["']([^"']*)["']/i)?.[1];
  // Exosite's own "next" control is a script with no link; its "page 2 of 6" label gives the page to request.
  const position = html.match(/\bpage\s+(\d{1,4})\s+of\s+(\d{1,4})\b/i);
  const following = position && Number(position[1]) < Number(position[2]) ? `?page=${Number(position[1]) + 1}` : null;
  return {observations,next:next ? htmlText(next) : following};
}

const recentRecords = new Map<string, { at: number; records: AavsoObservation[] }>();
export function recentAavsoObservations(observerCode: string | null, maxAge: number) {
  const saved = recentRecords.get(observerCode?.toUpperCase() ?? "");
  return saved && Date.now() - saved.at < maxAge ? saved.records : undefined;
}

export async function aavsoObservations(observerCode: string | null, maxAge = 0): Promise<AavsoObservation[]> {
  if (!observerCode || !/^[a-z0-9]{1,10}$/i.test(observerCode)) throw new Error("Connect an AAVSO observer code to check submissions.");
  const key = observerCode.toUpperCase();
  const recent = recentAavsoObservations(key, maxAge);
  if (recent) return recent;
  const inFlight = pending.get(key);
  if (inFlight) return inFlight;
  const failed = failures.get(key);
  if (failed && Date.now() - failed.at < FAILURE_PAUSE) throw failed.error;
  const read = async () => {
    const visited = new Set<string>(), records = new Map<string,AavsoObservation>();
    let url = aavsoSearchUrl(key);
    for (let page=0;page<40;page++) {
      if (visited.has(url)) throw new Error("AAVSO pagination could not be checked completely.");
      visited.add(url);
      const signal = AbortSignal.timeout(20_000);  // each page has its own allowance
      const response = await fetch(url,{cache:"no-store",redirect:"error",signal,headers:{"User-Agent":"Mozilla/5.0","Accept":"text/html","Cache-Control":"no-cache"}});
      if (!response.ok || !/text\/html/i.test(response.headers.get("content-type") ?? "")) throw new Error("AAVSO is unavailable. Try checking again.");
      const reader = response.body?.getReader();
      if (!reader) throw new Error("AAVSO returned an empty response.");
      const chunks: Uint8Array[] = [];let size=0;
      for (;;) {
        const {done,value} = await reader.read();if (done) break;
        size+=value.length;if(size>2*1024*1024) {await reader.cancel();throw new Error("AAVSO's response is too large to check.");}
        chunks.push(value);
      }
      const {observations,next} = parseAavsoObservations(Buffer.concat(chunks).toString("utf8"),key);
      observations.forEach(record=>records.set(record.id,record));
      if (!next) return [...records.values()].sort((a,b)=>b.observedAt.localeCompare(a.observedAt));
      const nextUrl = new URL(next,ROOT);
      if (nextUrl.origin!==new URL(ROOT).origin || nextUrl.pathname.replace(/\/$/,"")!=="/exosite") throw new Error("AAVSO returned an invalid pagination link.");
      const filters = new URL(aavsoSearchUrl(key));
      for (const [name,value] of filters.searchParams) nextUrl.searchParams.set(name,value);
      url=nextUrl.toString();
    }
    throw new Error("Your AAVSO records could not be checked completely. Open AAVSO to review them.");
  };
  const request = (async () => {
    // Exosite is occasionally slow or briefly unavailable. Retry once; a changed
    // or unrecognized page is reported immediately.
    for (let attempt=1;;attempt++) {
      try { return await read(); }
      catch (error) {
        const transient = error instanceof TypeError || error instanceof Error && (["TimeoutError","AbortError"].includes(error.name) || /^AAVSO (is unavailable|returned an empty response)/.test(error.message));
        if (!transient || attempt>=2) {
          console.warn("Could not read AAVSO submissions:", error instanceof Error ? `${error.name}: ${error.message}` : error);
          if (failures.size >= 128) failures.delete(failures.keys().next().value!);
          failures.set(key, { at: Date.now(), error });
          throw error;
        }
        await new Promise(resolve=>setTimeout(resolve,1000));
      }
    }
  })();
  pending.set(key,request);
  try {
    const records = await request;
    failures.delete(key);
    if (recentRecords.size >= 128) recentRecords.delete(recentRecords.keys().next().value!);
    recentRecords.set(key, { at: Date.now(), records });
    return records;
  } finally { if(pending.get(key)===request) pending.delete(key); }
}

export function matchingAavsoObservations(run: ArchiveRun, records: AavsoObservation[], planetAliases: string[] = []) {
  const normalized = (value: string) => value.normalize("NFKC").toLowerCase().replace(/[\u2010-\u2015]/g, "-")
    .replace(/([jb]\d{4,}(?:\.\d+)?)-(?=\d)/g, "$1−").replace(/^(bd|cd|cpd)\s*-\s*(?=\d)/, "$1−").replace(/[\s_\-]/g, "");
  const target = normalized(run.target);
  const dates = new Set([run.start?.slice(0,10),run.end?.slice(0,10)].filter(Boolean));
  if (!dates.size) dates.add(run.night);
  // Exosite has no source-frame IDs or telescope column. A target/date match
  // warns of a potentially repeated observation, without claiming exact frames.
  const aliases = new Set(planetAliases.map(normalized));
  const explicitPlanet = / [b-z]$/.test(run.target) || /^(TOI|KOI|EPIC)[ _-]?\d+\.\d{2}$/i.test(run.target) || aliases.has(target);
  const stellarComponent = /[A-Z]$/.test(run.target.trim());
  return records.filter(record => dates.has(record.observedAt) && (!stellarComponent && normalized(record.target) === target
    || aliases.has(normalized(record.target)) || !explicitPlanet && normalized(record.star) === target));
}

export function parseEquipmentProfile(html: string): string | null {
  const profile = html.match(/equip profile: ([^"\\<\n]+)/)?.[1];
  return profile ? htmlText(profile) || null : null;
}

const profiles = new Map<string, { at: number; profile: Promise<string | null> }>();

/** The equipment profile named on a public Exosite record. */
export function aavsoEquipmentProfile(recordId: string): Promise<string | null> {
  if (!/^[1-9]\d{0,9}$/.test(recordId)) return Promise.reject(new Error("Invalid AAVSO record."));
  const cached = profiles.get(recordId);
  // A record's equipment does not change; deleted records leave the observer's list.
  if (cached && Date.now() - cached.at < 10 * 60_000) return cached.profile;
  const profile = (async () => {
    const response = await fetch(ROOT + `g/${recordId}/`, { cache: "no-store", redirect: "error", signal: AbortSignal.timeout(20_000),
      headers: { "User-Agent": "Mozilla/5.0", "Accept": "text/html" } });
    if (!response.ok || !/text\/html/i.test(response.headers.get("content-type") ?? "")) throw new Error("AAVSO is unavailable. Try checking again.");
    const html = await response.text();
    if (html.length > 4 * 1024 * 1024) throw new Error("AAVSO's response is too large to check.");
    return parseEquipmentProfile(html);
  })();
  profiles.set(recordId, { at: Date.now(), profile });
  profile.catch(() => { if (profiles.get(recordId)?.profile === profile) profiles.delete(recordId); });
  return profile;
}

/**
 * Records of this planet and date made with the same LCO camera. Exosite rejects
 * a second submission that shares the planet, date and equipment profile, and the
 * profile names created for LCO data begin with the telescope and camera.
 */
export async function sameInstrumentObservations(run: ArchiveRun, records: AavsoObservation[], planetAliases: string[] = []) {
  const instrument = [run.telescope, run.camera].filter(Boolean).join(" ").trim().toLowerCase().replace(/\s+/g, " ");
  if (!run.camera || !instrument) return [];
  const candidates = matchingAavsoObservations(run, records, planetAliases);
  const named = await Promise.all(candidates.map(async record => ({ record, profile: await aavsoEquipmentProfile(record.id) })));
  return named.filter(({ profile }) => {
    const name = profile?.toLowerCase().replace(/\s+/g, " ");
    return name === instrument || name?.startsWith(instrument + " ");
  }).map(({ record }) => record);
}
