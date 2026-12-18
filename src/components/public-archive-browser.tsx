"use client";

import { useContext, useEffect, useState } from "react";
import { MicroObservatoryBrowser } from "@/components/microobservatory-browser";
import { LiverpoolBrowser } from "./liverpool-browser";
import { RawArchiveBrowser } from "./raw-archive-browser";
import type { JobRecord } from "@/lib/jobs";
import type { AutoPicks } from "@/lib/auto-mode";

import { ListingPreloadsContext } from "./listing-preloads-context";
import { firstLcoSessions, whenIdle } from "@/lib/listing-preloads";

type Provider = "microobservatory" | "lco" | "liverpool" | "eso" | "noirlab";
// Raw-frame archives with a tab. NOIRLab joins when its importer ships.
const RAW_TABS = ["eso"] as const;

export function PublicArchiveBrowser(props: { onImported: (job: JobRecord) => void; queueing?: boolean; picks?: AutoPicks }) {
  const [provider, setProvider] = useState<Provider>("microobservatory");
  const [visited, setVisited] = useState<Provider[]>(["microobservatory"]);
  const preloads = useContext(ListingPreloadsContext);
  useEffect(() => {
    if (!preloads) return;
    return whenIdle(() => {
      if (!visited.includes("liverpool")) void preloads.warm("/api/liverpool");
      if (!visited.includes("lco")) void preloads.warm(firstLcoSessions);
    });
  }, [preloads, visited]);
  const warm = (tab: Provider, url: string) => { if (!visited.includes(tab)) preloads?.warm(url); };
  const choose = (next: Provider) => {
    setProvider(next);
    setVisited(current => current.includes(next) ? current : [...current, next]);
  };
  return <>
    <div className="record-tabs archive-providers" role="group" aria-label="Data archive">
      <button className={provider === "microobservatory" ? "active" : ""} aria-pressed={provider === "microobservatory"} onClick={() => choose("microobservatory")}>MicroObservatory</button>
      <button className={provider === "liverpool" ? "active" : ""} aria-pressed={provider === "liverpool"} onPointerEnter={() => warm("liverpool", "/api/liverpool")} onFocus={() => warm("liverpool", "/api/liverpool")} onTouchStart={() => warm("liverpool", "/api/liverpool")} onClick={() => choose("liverpool")}>Liverpool Telescope</button>
      <button className={provider === "lco" ? "active" : ""} aria-pressed={provider === "lco"} onPointerEnter={() => warm("lco", firstLcoSessions)} onFocus={() => warm("lco", firstLcoSessions)} onTouchStart={() => warm("lco", firstLcoSessions)} onClick={() => choose("lco")}>Las Cumbres Observatory</button>
      {RAW_TABS.map(tab => <button key={tab} className={provider === tab ? "active" : ""} aria-pressed={provider === tab} onPointerEnter={() => warm(tab, `/api/${tab}`)} onFocus={() => warm(tab, `/api/${tab}`)} onTouchStart={() => warm(tab, `/api/${tab}`)} onClick={() => choose(tab)}>{tab === "eso" ? "ESO SPECULOOS" : "NOIRLab"}</button>)}
    </div>
    <div hidden={provider !== "microobservatory"}><MicroObservatoryBrowser {...props} preloads={preloads ?? undefined} onChooseLco={() => choose("lco")} /></div>
    {visited.includes("liverpool") && <div hidden={provider !== "liverpool"}><LiverpoolBrowser {...props} preloads={preloads ?? undefined} active={provider === "liverpool"} /></div>}
    {visited.includes("lco") && <div hidden={provider !== "lco"}><MicroObservatoryBrowser {...props} preloads={preloads ?? undefined} provider="lco" active={provider === "lco"} /></div>}
    {RAW_TABS.map(tab => visited.includes(tab) && <div key={tab} hidden={provider !== tab}><RawArchiveBrowser {...props} provider={tab} preloads={preloads ?? undefined} active={provider === tab} /></div>)}
  </>;
}
