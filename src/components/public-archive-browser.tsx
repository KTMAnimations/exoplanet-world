"use client";

import { useState } from "react";
import { MicroObservatoryBrowser } from "@/components/microobservatory-browser";
import { LiverpoolBrowser } from "./liverpool-browser";
import type { JobRecord } from "@/lib/jobs";

type Provider = "microobservatory" | "lco" | "liverpool";

export function PublicArchiveBrowser(props: { onImported: (job: JobRecord) => void }) {
  const [provider, setProvider] = useState<Provider>("microobservatory");
  const [visited, setVisited] = useState<Provider[]>(["microobservatory"]);
  const choose = (next: Provider) => {
    setProvider(next);
    setVisited(current => current.includes(next) ? current : [...current, next]);
  };
  return <>
    <div className="record-tabs archive-providers" role="group" aria-label="Data archive">
      <button className={provider === "microobservatory" ? "active" : ""} aria-pressed={provider === "microobservatory"} onClick={() => choose("microobservatory")}>MicroObservatory</button>
      <button className={provider === "lco" ? "active" : ""} aria-pressed={provider === "lco"} onClick={() => choose("lco")}>Las Cumbres Observatory</button>
      <button className={provider === "liverpool" ? "active" : ""} aria-pressed={provider === "liverpool"} onClick={() => choose("liverpool")}>Liverpool Telescope</button>
    </div>
    <div hidden={provider !== "microobservatory"}><MicroObservatoryBrowser {...props} onChooseLco={() => choose("lco")} /></div>
    {visited.includes("lco") && <div hidden={provider !== "lco"}><MicroObservatoryBrowser {...props} provider="lco" active={provider === "lco"} /></div>}
    {visited.includes("liverpool") && <div hidden={provider !== "liverpool"}><LiverpoolBrowser {...props} active={provider === "liverpool"} /></div>}
  </>;
}
