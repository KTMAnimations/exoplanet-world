import { Archive, FlaskConical, LoaderCircle, Play, Telescope, Upload } from "lucide-react";
import { useContext, useEffect, useRef, useState, type FormEvent } from "react";
import { useRouter } from "next/navigation";
import { bands, checkInventory, curveColumns, programs, romanPost, romanRequest, sourceColumns } from "@/lib/roman-client";
import type { RomanInventory, RomanMode, RomanRun } from "@/lib/roman-types";
import { ArchiveInventory, Problem, SignIn } from "./shared";
import styles from "./roman.module.css";

const modes = [
  { mode: "commissioning", label: "Commissioning", detail: "Program 1054", icon: Telescope },
  { mode: "archive", label: "WFI archive", detail: "MAST exposures", icon: Archive },
  { mode: "upload", label: "Upload light curves", detail: "CSV", icon: Upload },
  { mode: "demo", label: "Simulation", detail: "Two light curves", icon: Play },
  { mode: "benchmark", label: "Recovery tests", detail: "Synthetic injections", icon: FlaskConical },
] as const;

export function CsvField({ roster = false, optional = false }: { roster?: boolean; optional?: boolean }) {
  const header = roster ? sourceColumns : curveColumns;
  return <div className={styles.csv}>
    <label>{roster ? "Source list (optional, 256 KiB)" : "Light curves (up to 8 MiB)"}
      <input type="file" required={!roster && !optional} name={roster ? "sources_csv" : "light_curve_csv"} accept=".csv,text/csv" />
    </label>
    <div className={styles.row}>
      <code>{header}</code>
      <a href={`data:text/csv;charset=utf-8,${encodeURIComponent(header + "\n")}`} download={roster ? "roman-sources.csv" : "roman-light-curves.csv"}>CSV template</a>
    </div>
    {roster ? <p>Use ICRS coordinates in degrees. Leave empty to detect sources automatically.</p> :
      <details>
        <summary>CSV format</summary>
        <p>Use one row per exposure and source. Supply absolute midpoint days in BJD_TDB, MJD_UTC, MJD_TDB, JD_UTC or JD_TDB. Keep one time system per source.</p>
        <p>Use a band such as F146, linear flux and positive 1σ uncertainty in matching units, and exposure time in seconds. Set quality to 0 for usable rows.</p>
        <p>Optional columns include <code>ra_deg,dec_deg,exposure_id,flux_unit,flux_kind,reference_flux,radius_solar,mass_solar,f146_mag</code>. For difference flux, include reference flux to recover transit depth.</p>
      </details>}
  </div>;
}

type SelectionProps = { inventory?: RomanInventory; clearInventory: () => void };

function ArchiveFields({ inventory, clearInventory }: SelectionProps) {
  const [program, setProgram] = useState("1420");
  const [visits, setVisits] = useState(false);
  const target = useRef<HTMLDetailsElement>(null);
  const ra = useRef<HTMLInputElement>(null);
  const dec = useRef<HTMLInputElement>(null);
  const points = inventory?.pointings ?? [];
  function selectField(index: number) {
    const center = points[index];
    if (!target.current || !ra.current || !dec.current || !center) return;
    ra.current.value = String(center.ra_deg);
    dec.current.value = String(center.dec_deg);
    target.current.open = true;
    clearInventory();
    ra.current.focus();
  }
  return <>
    <div className={styles.fields}>
      <label>Program
        <select name="program" value={program} onChange={event => setProgram(event.target.value)}>
          {[1420, 1054, 1018].map(id => <option key={id} value={id}>{id} · {programs[id as keyof typeof programs]}</option>)}
        </select>
      </label>
      <label>Detector
        <select name="detector" defaultValue="WFI06">
          {Array.from({ length: 18 }, (_, n) => `WFI${String(n + 1).padStart(2, "0")}`).map(id => <option key={id}>{id}</option>)}
        </select>
      </label>
      <label>Filter
        <select name="band">{bands.map(band => <option key={band}>{band}</option>)}</select>
      </label>
    </div>
    <div className={styles.fields}>
      <label>Exposures by
        <select name="window" value={visits ? "visits" : "dates"} onChange={event => setVisits(event.target.value === "visits")}>
          <option value="dates">UTC dates</option><option value="visits">Visit IDs</option>
        </select>
      </label>
      {visits ? <label className={styles.wide}>Up to 100 visit IDs, 19 digits each
        <input name="visits" type="text" autoComplete="off" required />
      </label> : <>
        <label>Start date <input type="date" min="2026-08-30" max="2099-12-31" required name="start_utc" /></label>
        <label>End date (excluded) <input type="date" min="2026-08-31" max="2100-01-01" required name="end_utc" /></label>
      </>}
    </div>
    {!visits && <p>Use a window of 1 to 14 days. Only public exposures are available.</p>}
    {program === "1420" && <p>
      The <a className={styles.text} href="https://roman-docs.stsci.edu/roman-community-defined-surveys/roman-observations-in-the-first-two-years-of-science-operations" target="_blank" rel="noreferrer">first high-cadence season</a> is planned for 12 February to 24 April 2027.
      Check Level 2 images first. Dedicated survey photometry will follow later.
    </p>}
    {!visits && program === "1420" &&
      <label className={styles.check}><input type="checkbox" name="watch" />Check hourly for newer exposures in a rolling window.</label>}
    {points.length > 1 && <div className={styles.stack}>
      <h3>Choose a pointing</h3>
      <p>These groups use approximate detector centers. Select a position and check availability again for exposures covering it.</p>
      <div className={styles.actions}>
        {points.map((p, index) => <button key={index} type="button" className="secondary-button" onClick={() => selectField(index)}>
          {p.ra_deg.toFixed(4)}°, {p.dec_deg.toFixed(4)}° · {p.exposures} {p.exposures === 1 ? "exposure" : "exposures"}
        </button>)}
      </div>
    </div>}
    <details ref={target}>
      <summary>Target and source list</summary>
      <p>Limit exposures to those containing an ICRS position. A source list selects the stars to measure.</p>
      <div className={styles.fields}>
        <label>Right ascension (°)<input ref={ra} type="number" name="ra_deg" min={0} step="any" /></label>
        <label>Declination (°)<input ref={dec} type="number" name="dec_deg" min={-90} max={90} step="any" /></label>
      </div>
      <CsvField roster />
    </details>
  </>;
}

function RequestFields({ mode, ...selection }: { mode: RomanMode } & SelectionProps) {
  const [image, setImage] = useState(mode === "archive");
  const [lensing, setLensing] = useState(false);
  const archive = mode === "commissioning" || mode === "archive";
  const synthetic = mode === "demo" || mode === "benchmark";
  const maxExposures = image ? 200 : 2000;
  return <div className={styles.setupFields}>
    {mode === "commissioning" && <div>
      <h2>Field 3 · WFI06 · F146</h2>
      <p>Search 11 visits with a fixed roster of 1,000 stars. The five-hour span limits period recovery.</p>
    </div>}
    {mode === "archive" && <ArchiveFields {...selection} />}
    {mode === "upload" && <CsvField />}
    {mode === "demo" && <p>Search a simulated transit and a simulated microlensing event.</p>}
    {mode === "benchmark" && <p>Measure recovery and false alerts on simulated light curves with known signals and controls.</p>}
    {archive && <div className={styles.fields}>
      <label>Photometry
        <select name="product" value={image ? "image" : "catalog"} onChange={event => setImage(event.target.value === "image")}>
          <option value="catalog">Source catalogs</option><option value="image">Level 2 images</option>
        </select>
      </label>
      <label>Exposure limit (1–{maxExposures})
        <input type="number" name="max_exposures" min={1} max={maxExposures} required defaultValue={mode === "commissioning" ? 37 : 120} />
      </label>
      <label>Source limit (1–1000)<input type="number" name="max_sources" min={1} max={1000} required defaultValue={mode === "commissioning" ? 1000 : 100} /></label>
    </div>}
    {image && <>
      <p>Image photometry can locate the changing light. Each detector frame can exceed 200 MB. Check availability for the total transfer size.</p>
      <label>Ramp quality
        <select name="ramp_policy" defaultValue="recovered">
          <option value="recovered">Recovered · retain jump-corrected pixels</option>
          <option value="strict">Strict · exclude jumps and saturation</option>
          <option value="partial">Exploratory · also retain partially saturated pixels</option>
          <option value="uniform">Comparison · uniform ramp weights with recovered jumps</option>
        </select>
      </label>
    </>}
    <div className={styles.fields}>
      {mode !== "benchmark" && <label>Search for
        <select name="search" onChange={event => setLensing(event.target.value === "lensing")}>
          <option value="both">Transits and microlensing</option>
          <option value="transit">Transits</option>
          <option value="lensing">Microlensing</option>
        </select>
      </label>}
      {mode === "upload" && <label>Source limit (1–1000)<input type="number" name="max_sources" min={1} max={1000} required defaultValue={1000} /></label>}
      {mode === "benchmark" && <label>Trials (6–48)<input type="number" required name="trials" min={6} max={48} defaultValue={12} /></label>}
      {synthetic && <label>Random seed<input type="number" required min={0} max={2147483647} name="seed" defaultValue={1420} /></label>}
      <label>Search name (optional)<input name="name" type="text" autoComplete="off" maxLength={80} /></label>
    </div>
    {mode === "benchmark" && <details>
      <summary>Use observed light curves as backgrounds</summary>
      <p>Optional. Test the same injections with your cadence, measurement errors and quality masks.</p>
      <CsvField optional />
    </details>}
    {mode === "benchmark" ? <label className={styles.check}>
      <input type="checkbox" name="include_pixels" />Include simulated image tests
    </label> : <details>
      <summary>Detection thresholds{!synthetic && " and catalogs"}</summary>
      <div className={styles.fields}>
        {!lensing && <>
          <label>Minimum period (d)<input name="min_period_days" type="number" step="any" required min={0.2} max={60} defaultValue={0.5} /></label>
          <label>Maximum period (d)<input name="max_period_days" type="number" step="any" required min={0.2} max={60} defaultValue={10} /></label>
        </>}
        <label>Minimum S/N<input name="min_snr" type="number" step="any" required min={5} max={50} defaultValue={7} /></label>
      </div>
      {!synthetic && <label className={styles.check}>
        <input type="checkbox" name="catalog_checks" />Send shortlisted coordinates to public catalogs for cross-matching.
      </label>}
    </details>}
  </div>;
}

export function RequestForm({ signedIn }: { signedIn: boolean }) {
  const [mode, setMode] = useState<RomanMode>("commissioning");
  const [pending, setPending] = useState<"search" | "inventory">();
  const [inventory, setInventory] = useState<RomanInventory>();
  const [progress, setProgress] = useState("");
  const query = useRef<AbortController | null>(null);
  useEffect(() => () => query.current?.abort(), []);
  const [error, setError] = useState<unknown>();
  const signIn = useContext(SignIn);
  const router = useRouter();

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!signedIn) return signIn();
    if (pending) return;
    const fields = new FormData(event.currentTarget);
    const check = (event.nativeEvent as SubmitEvent).submitter?.getAttribute("name") === "inventory";
    setError(undefined);
    setPending(check ? "inventory" : "search");
    try {
      if (check) {
        fields.delete("sources_csv");
        fields.delete("light_curve_csv");
        setInventory(undefined);
        setProgress("Checking public products at MAST.");
        const controller = new AbortController();
        query.current = controller;
        const request = await romanRequest(mode, fields);
        setInventory(await checkInventory(request, controller.signal, setProgress));
        query.current = null;
        setPending(undefined);
        return;
      }
      const request = await romanRequest(mode, fields);
      const run = await romanPost<RomanRun>("", request);
      router.push(`/roman/${run.id}`);
    } catch (error) {
      if (!query.current?.signal.aborted) setError(error);
      query.current = null;
      setPending(undefined);
    }
  }
  return <form onSubmit={submit} onChange={() => { setInventory(undefined); setError(undefined); }} className={styles.request} aria-label="New Roman search">
    <fieldset className={styles.modes} disabled={!!pending}>
      <legend className="sr-only">Data source</legend>
      {modes.map(({ mode: key, label, detail, icon: Icon }) => <label key={key}>
        <input type="radio" name="mode" value={key} checked={mode === key} onChange={() => { setMode(key); setError(undefined); }} />
        <Icon size={18} aria-hidden />
        <span>{label}<small>{detail}</small></span>
      </label>)}
    </fieldset>
    <fieldset className={styles.options} disabled={!!pending}>
      <legend className="sr-only">Search options</legend>
      <RequestFields key={mode} mode={mode} inventory={inventory} clearInventory={() => setInventory(undefined)} />
      <Problem error={error} />
      {inventory && <div role="status"><ArchiveInventory info={inventory} preview /></div>}
      <div className={styles.row}>
        <p>Results stay in your account. No external submissions.</p>
        {signedIn ?
          <div className={styles.actions}>
            <button type="submit" className="primary-button">{pending === "search" && <LoaderCircle className="spin" aria-hidden />}
              {pending === "search" ? "Starting…" : mode === "benchmark" ? "Run tests" : "Start search"}</button>
            {(mode === "archive" || mode === "commissioning") &&
              <button type="submit" name="inventory" className="secondary-button">
                {pending === "inventory" ? "Checking MAST…" : "Check availability"}</button>}
          </div>
          : <button type="button" className="primary-button" onClick={signIn}>Sign in to start</button>}
      </div>
    </fieldset>
    {pending === "inventory" && <div className={styles.row}>
      <p role="status">{progress}</p>
      <button type="button" className="secondary-button" onClick={() => query.current?.abort()}>Stop check</button>
    </div>}
  </form>;
}
