"use client";

import { useEffect, useRef, useState } from "react";
import { importPlanetParameters, planetParameterTemplate, type PlanetaryParameters } from "@/lib/planet-parameters";
import styles from "./observation-settings.module.css";

export function CandidateParameters({ planet, value, disabled, onChange }: {
  planet: string; value?: PlanetaryParameters | null; disabled: boolean;
  onChange: (parameters: PlanetaryParameters | null) => void;
}) {
  const [error, setError] = useState("");
  const generation = useRef(0);
  useEffect(() => () => { generation.current++; }, []);
  return <div className={styles.parameters}>
    <strong>Candidate fit parameters</strong>
    <p className="review-help">{value ? `Using imported parameters for ${planet}.` : "Import an EXOTIC initialization JSON with this candidate’s orbital and stellar parameters."}</p>
    <p className="review-help">Use BJD_TDB for the transit epoch. EXOTIC’s JSON field retains its legacy BJD-UTC label.</p>
    <label>EXOTIC initialization JSON<input type="file" accept=".json,application/json" disabled={disabled} onChange={async event => {
      const file = event.target.files?.[0];
      event.target.value = "";
      if (!file) return;
      const attempt = ++generation.current;
      setError(""); onChange(null);
      try {
        if (file.size > 64 * 1024) throw new Error("Use an initialization JSON smaller than 64 KB.");
        const data = JSON.parse(await file.text());
        const parameters = importPlanetParameters(data, planet);
        if (attempt === generation.current) onChange(parameters);
      } catch (reason) {
        if (attempt === generation.current) setError(reason instanceof Error ? reason.message : "Could not read the fit parameters.");
      }
    }} /></label>
    {error && <p className="star-error" role="alert">{error}</p>}
    {value ? <><details><summary>Review imported parameters</summary><table className={styles.values}><tbody>{Object.entries(value).filter(([, item]) => item !== null).map(([name, item]) => <tr key={name}><th scope="row">{name}</th><td>{item}</td></tr>)}</tbody></table></details>
      <button className="secondary-button" disabled={disabled} onClick={() => { generation.current++; setError(""); onChange(null); }}>Remove parameters</button></>
      : <a href={`data:application/json;charset=utf-8,${encodeURIComponent(JSON.stringify(planetParameterTemplate(planet), null, 2))}`} download={`${planet}-parameters.json`}>Download parameter template</a>}
  </div>;
}
