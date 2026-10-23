"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { apiErrorMessage, readApiResponse } from "@/lib/api-response";
import { useObservationFetch } from "@/lib/execution-context";
import { candidateParameterDraft, importPlanetParameters, parameterFields, planetParameterTemplate, validatePlanetParameters,
  type CandidateParameterDraft, type PlanetaryParameters, type ParameterSources } from "@/lib/planet-parameters";
import type { CandidateCatalog } from "@/lib/candidate-catalog";
import styles from "./observation-settings.module.css";
import { CandidateInvestigationLink } from "./candidate-investigation-link";

export function CandidateParameters({ planet, observationId, value, draft, disabled, onChange }: {
  planet: string; value?: PlanetaryParameters | null; draft?: CandidateParameterDraft; disabled: boolean;
  observationId?: string;
  onChange: (parameters: PlanetaryParameters | null, draft?: CandidateParameterDraft) => void;
}) {
  const fetch = useObservationFetch();
  const initial: CandidateParameterDraft = candidateParameterDraft(draft, planet) ?? { planet, values: value ?? planetParameterTemplate(planet).planetary_parameters,
    sources: {}, warnings: [], loaded: Boolean(value) };
  const [editor, setEditor] = useState<CandidateParameterDraft>(initial);
  const current = useRef(initial), changed = useRef(new Set<string>()), generation = useRef(0);
  const onChangeRef = useRef(onChange), controller = useRef<AbortController | null>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(!disabled && !value && !draft?.loaded);
  useEffect(() => { onChangeRef.current = onChange; }, [onChange]);
  const stop = useCallback(() => { controller.current?.abort(); generation.current += 1; }, []);
  const apply = useCallback((next: CandidateParameterDraft) => {
    current.current = next; setEditor(next);
    let complete: PlanetaryParameters | null = null;
    try { complete = validatePlanetParameters(next.values, next.planet); } catch { /* The editor retains partial values until complete. */ }
    onChangeRef.current(complete, next);
  }, []);
  const load = useCallback(async () => {
    controller.current?.abort(); controller.current = new AbortController();
    const attempt = ++generation.current;
    setLoading(true); setError("");
    try {
      const response = await fetch(`/api/candidate-parameters?${new URLSearchParams({ name: planet })}`, {
        cache: "no-store", signal: AbortSignal.any([controller.current.signal, AbortSignal.timeout(25_000)]),
      });
      const result = await readApiResponse<CandidateCatalog>(response, "Could not load candidate parameters");
      const catalog = candidateParameterDraft({ ...result, loaded: true }, planet);
      if (!catalog) throw new Error("The catalog returned parameters for a different candidate.");
      if (attempt !== generation.current) return;
      const values = { ...current.current.values }, sources = { ...current.current.sources };
      for (const field of parameterFields) {
        if (!changed.current.has(field.name) && (values[field.name] == null || sources[field.name]) && catalog.values[field.name] != null) {
          values[field.name] = catalog.values[field.name];
          if (catalog.sources[field.name]) sources[field.name] = catalog.sources[field.name];
        }
      }
      setLoading(false);
      apply({ planet, values, sources, loaded: true, warnings: catalog.warnings });
    } catch (reason) {
      if (attempt === generation.current) setError(apiErrorMessage(reason, "Could not load candidate parameters"));
    } finally { if (attempt === generation.current) setLoading(false); }
  }, [planet, apply, fetch]);
  const hasParameters = Boolean(value), loaded = Boolean(draft?.loaded);
  useEffect(() => {
    if (disabled || hasParameters || loaded) return;
    const timer = setTimeout(() => { void load(); }, 0);
    return () => { clearTimeout(timer); stop(); };
  }, [disabled, hasParameters, loaded, load, stop]);
  useEffect(() => stop, [stop]);
  // Check each value through the shared validator without treating a parameter's
  // uncertainty as the same field merely because their labels share a prefix.
  const invalidNames = (() => {
    try { validatePlanetParameters(editor.values, planet); return new Set<string>(); }
    catch (reason) { return new Set(reason instanceof Error ? reason.message.replace("Missing or invalid fit parameters: ", "").split("; ") : []); }
  })();
  const needed = parameterFields.filter(field => !field.optional && invalidNames.has(field.name)).length;
  const present = parameterFields.filter(field => !field.optional).length - needed;
  const update = (name: string, text: string) => {
    changed.current.add(name); setError("");
    const numeric = Number(text), value = text.trim() === "" ? null : Number.isFinite(numeric) ? numeric : text;
    const sources: ParameterSources = { ...current.current.sources }; delete sources[name];
    apply({ ...current.current, values: { ...current.current.values, [name]: value }, sources });
  };
  return <div className={styles.parameters}>
    <strong>Candidate fit parameters</strong>
    {/^TOI[ _-]?\d+\.\d{2}$/i.test(planet) && <p><CandidateInvestigationLink name={planet} observationId={observationId} /></p>}
    <p className="review-help" role="status">{loading ? "Loading candidate and stellar catalog values…" : needed ? `${present} required values filled; ${needed} still needed.` : `Fit parameters are ready for ${planet}.`}</p>
    <button type="button" className="secondary-button" disabled={disabled || loading} onClick={() => { void load(); }}>Retry catalog lookup</button>
    {error && <p className="star-error" role="alert">{error}</p>}
    {editor.warnings.map(warning => <p className="review-help" key={warning}>{warning}</p>)}
    <details open={needed > 0} className={styles.parameterDetails}><summary>Review fit parameters{needed ? ` (${needed} missing)` : ""}</summary>
      <p className="review-help">Catalog values include their sources. Fill any missing values using a published or independently reviewed parameter set. Transit epochs must use BJD_TDB.</p>
      <div className={styles.parameterGrid}>{parameterFields.map(field => {
        const source = editor.sources[field.name];
        const label = field.name === "Published Mid-Transit Time (BJD-UTC)" ? "Transit epoch (BJD_TDB)" : field.name;
        return <label key={field.name}>{label}{field.optional ? " (optional)" : ""}<input type="text" inputMode="decimal" aria-label={label}
          value={editor.values[field.name] ?? ""} disabled={disabled} aria-invalid={invalidNames.has(field.name) && editor.values[field.name] != null || undefined}
          placeholder={field.optional ? "Optional" : "Required"} onChange={event => update(field.name, event.target.value)} />
          {source && <small className={styles.source}><a href={source.url} target="_blank" rel="noreferrer">{source.label}</a>{source.note ? ` · ${source.note}` : ""}</small>}
        </label>;
      })}</div>
    </details>
    <details className={styles.parameterDetails}><summary>Import an existing EXOTIC JSON</summary>
      <label>EXOTIC initialization JSON<input type="file" accept=".json,application/json" disabled={disabled} onChange={async event => {
        const file = event.target.files?.[0]; event.target.value = "";
        if (!file) return;
        const attempt = ++generation.current; controller.current?.abort(); setLoading(false); setError("");
        try {
          if (file.size > 64 * 1024) throw new Error("Use an initialization JSON smaller than 64 KB.");
          const parameters = importPlanetParameters(JSON.parse(await file.text()), planet);
          if (attempt === generation.current) {
            changed.current = new Set(parameterFields.map(field => field.name));
            apply({ planet, values: parameters, sources: {}, warnings: [], loaded: true });
          }
        } catch (reason) {
          if (attempt === generation.current) setError(reason instanceof SyntaxError ? "Invalid JSON file. Choose a fit-parameter JSON."
            : reason instanceof Error && reason.message.startsWith("Missing or invalid fit parameters:") ? "Fit-parameter file is incomplete or invalid."
              : apiErrorMessage(reason, "Could not read fit parameters"));
        }
      }} /></label>
      <a href={`data:application/json;charset=utf-8,${encodeURIComponent(JSON.stringify(planetParameterTemplate(planet), null, 2))}`} download={`${planet}-parameters.json`}>Download parameter template</a>
    </details>
    {Object.values(editor.values).some(value => typeof value === "number") && <button type="button" className="secondary-button" disabled={disabled} onClick={() => {
      generation.current++; controller.current?.abort(); setLoading(false); setError(""); changed.current.clear();
      apply({ planet, values: planetParameterTemplate(planet).planetary_parameters, sources: {}, warnings: [], loaded: true });
    }}>Clear fit parameters</button>}
  </div>;
}
