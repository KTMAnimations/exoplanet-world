import { useEffect, useRef, useState, type FormEvent } from "react";
import { useRouter } from "next/navigation";
import { checkInventory, checkSky, programs, romanPost, targetSelection } from "@/lib/roman-client";
import type { RomanInventory, RomanOrigin, RomanRequest, RomanRun, RomanSkyHistory } from "@/lib/roman-types";
import { ArchiveInventory, Loading, Metrics, Notices, Problem, utc } from "./shared";
import styles from "./roman.module.css";

type Position = { origin: RomanOrigin; ra: number; dec: number };
type Ready = { info: RomanInventory; selection: ReturnType<typeof targetSelection> };
type Policy = NonNullable<RomanRequest["ramp_policy"]>;

export function OtherObservations({ origin, ra, dec }: Position) {
  const router = useRouter();
  const [history, setHistory] = useState<RomanSkyHistory>();
  const [index, setIndex] = useState(0);
  const [pending, setPending] = useState<"history" | "products" | "run">();
  const [progress, setProgress] = useState("");
  const [error, setError] = useState<unknown>();
  const [ready, setReady] = useState<Ready>();
  const [product, setProduct] = useState<"catalog" | "image">("image");
  const [policy, setPolicy] = useState<Policy>("recovered");
  const [additional, setAdditional] = useState(false);
  const controller = useRef<AbortController | null>(null);
  useEffect(() => () => controller.current?.abort(), []);

  const group = history?.groups[index];
  const supported = group && Object.hasOwn(programs, group.program);
  const distinct = group && group.in_original > 0 && group.additional_visits.length > 0;
  const limit = product === "image" ? 200 : 2000;
  function clear() {
    setReady(undefined);
    setError(undefined);
  }

  async function inspect(event: FormEvent<HTMLFormElement>, kind: "history" | "products") {
    event.preventDefault();
    if (pending) return;
    const values = new FormData(event.currentTarget);
    const abort = new AbortController();
    controller.current = abort;
    setPending(kind);
    setProgress("Checking MAST.");
    clear();
    try {
      if (kind === "history") {
        setHistory(undefined);
        const response = await checkSky(origin, String(values.get("before") || ""), abort.signal, setProgress);
        let best = 0;
        for (const [i, option] of response.groups.entries()) {
          const current = response.groups[best];
          if (Object.hasOwn(programs, option.program) &&
            (!Object.hasOwn(programs, current.program) || option.datasets.length > current.datasets.length)) best = i;
        }
        setHistory(response);
        setIndex(best);
        setAdditional(false);
      } else if (group) {
        const selection = targetSelection(group, product, policy, !!distinct && additional, Number(values.get("limit")));
        const info = await checkInventory({
          mode: "archive", ...selection, ra_deg: ra, dec_deg: dec, max_sources: 1,
        }, abort.signal, setProgress);
        setReady({ selection, info });
      }
    } catch (problem) {
      if (!abort.signal.aborted) setError(problem);
    } finally {
      if (controller.current === abort) {
        controller.current = null;
        setPending(undefined);
      }
    }
  }

  async function start() {
    if (pending || !ready?.info.exposures) return;
    setPending("run");
    setError(undefined);
    try {
      const run = await romanPost<RomanRun>("", { target_origin: origin, selection: ready.selection });
      router.push("/roman/" + run.id + "?filter=all");
    } catch (problem) {
      setError(problem);
      setPending(undefined);
    }
  }

  return <section className={styles.section} aria-label="Other WFI observations">
    <h2>Other WFI observations</h2>
    <p>Send this position to MAST to find visits across programs, detectors and filters. The most recent 500 records are checked.</p>
    <form onSubmit={event => void inspect(event, "history")} onChange={() => { setHistory(undefined); clear(); }}>
      <fieldset className={styles.row} disabled={!!pending}>
        <label>Before UTC date (optional)
          <input name="before" type="date" min="2026-08-31" max="2100-01-01" />
        </label>
        <button className="secondary-button" type="submit">Find WFI visits</button>
      </fieldset>
    </form>
    {history && <>
      <p>MAST · {utc(history.checked_utc)} · {history.matched_datasets} matching records out of {history.scanned_datasets} checked.</p>
      <Notices messages={history.warnings} />
    </>}
    {group && history && <form onSubmit={event => void inspect(event, "products")} onChange={clear}>
      <fieldset className={styles.stack} disabled={!!pending}>
        <label>Program, detector and filter
          <select name="sky_group" value={index} onChange={event => { setIndex(Number(event.target.value)); setAdditional(false); }}>
            {history.groups.map((item, i) => <option key={i} value={i}>
              {item.program} · {item.detector} · {item.band} · {item.datasets.length} records{item.chunks > 1 ? " · " + item.chunk + "/" + item.chunks : ""}
            </option>)}
          </select>
        </label>
        <Metrics items={{
          "First start": utc(group.first_utc), "Last end": utc(group.last_utc),
          Visits: group.visits.length, "In original search": group.in_original + " / " + group.datasets.length,
          "Raw only": group.raw_only_count,
        }} />
        <details><summary>Visit IDs</summary><code>{group.visits.join(", ")}</code></details>
        {supported ? <>
          {distinct && <label className={styles.check}>
            <input name="additional" type="checkbox" checked={additional} onChange={event => setAdditional(event.target.checked)} />
            Exclude exposures in this search ({group.additional_datasets.length} remaining)
          </label>}
          <div className={styles.fields}>
            <label>Product
              <select name="sky_product" value={product} onChange={event => setProduct(event.target.value === "catalog" ? "catalog" : "image")}>
                <option value="image">Level 2 images</option><option value="catalog">Source catalogs</option>
              </select>
            </label>
            <label>Exposure limit (1–{limit})
              <input name="limit" type="number" min={1} max={limit} key={index + ":" + limit} required defaultValue={Math.min(limit, group.datasets.length)} />
            </label>
          </div>
          {product === "image" && <label>Ramp quality
            <select name="sky_policy" value={policy} onChange={event => setPolicy(event.target.value as Policy)}>
              <option value="recovered">Recovered</option><option value="strict">Strict</option>
              <option value="partial">Include partial saturation</option>
              <option value="uniform">Uniform weights with proxy errors</option>
            </select>
          </label>}
          <p>Only the selected exposure IDs are checked. Some records may lack the requested product.</p>
          <button className="secondary-button" type="submit">Check selected visits</button>
        </> : <p>Use the local Roman tools to search this program.</p>}
      </fieldset>
    </form>}
    {pending && pending !== "run" && <div className={styles.row}>
      <Loading>{progress}</Loading>
      <button type="button" className={styles.text} onClick={() => controller.current?.abort()}>Stop check</button>
    </div>}
    <Problem error={error} />
    {ready && <ArchiveInventory info={ready.info} preview />}
    {!!ready?.info.exposures && <>
      <p>Measure this source in a separate search. Compare overlapping exposure IDs before using the result as new evidence.</p>
      <button type="button" className="primary-button" disabled={!!pending} onClick={() => void start()}>
        {pending === "run" ? "Starting…" : "Measure this source"}
      </button>
    </>}
  </section>;
}
