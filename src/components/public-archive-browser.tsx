"use client";

import { useCallback, useContext, useEffect, useState } from "react";
import { MicroObservatoryBrowser } from "@/components/microobservatory-browser";
import { LiverpoolBrowser } from "./liverpool-browser";
import type { JobRecord } from "@/lib/jobs";

import { ListingPreloadsContext } from "./listing-preloads-context";
import { firstLcoSessions, whenIdle } from "@/lib/listing-preloads";

type Provider = "microobservatory" | "lco" | "liverpool";

export function PublicArchiveBrowser(props: { onImported: (job: JobRecord) => void }) {
  const [provider, setProvider] = useState<Provider>("microobservatory");
  const [visited, setVisited] = useState<Provider[]>(["microobservatory"]);
  const preloads = useContext(ListingPreloadsContext);
  const [listed, setListed] = useState(false);
  const onInitialListing = useCallback(() => setListed(true), []);
  useEffect(() => {
    if (!listed || !preloads || provider !== "microobservatory") return;
    let cancelled = false;
    const cancelIdle = whenIdle(() => {
      void (async () => {
        if (!visited.includes("lco")) await preloads.warm(firstLcoSessions);
        if (!cancelled && !visited.includes("liverpool")) await preloads.warm("/api/liverpool");
      })();
    });
    return () => { cancelled = true; cancelIdle(); };
  }, [listed, preloads, provider, visited]);
  const warm = (tab: Provider, url: string) => { if (!visited.includes(tab)) preloads?.warm(url); };
  const choose = (next: Provider) => {
    setProvider(next);
    setVisited(current => current.includes(next) ? current : [...current, next]);
  };
  return <>
    <div className="record-tabs archive-providers" role="group" aria-label="Data archive">
      <button className={provider === "microobservatory" ? "active" : ""} aria-pressed={provider === "microobservatory"} onClick={() => choose("microobservatory")}>MicroObservatory</button>
      <button className={provider === "lco" ? "active" : ""} aria-pressed={provider === "lco"} onPointerEnter={() => warm("lco", firstLcoSessions)} onFocus={() => warm("lco", firstLcoSessions)} onTouchStart={() => warm("lco", firstLcoSessions)} onClick={() => choose("lco")}>Las Cumbres Observatory</button>
      <button className={provider === "liverpool" ? "active" : ""} aria-pressed={provider === "liverpool"} onPointerEnter={() => warm("liverpool", "/api/liverpool")} onFocus={() => warm("liverpool", "/api/liverpool")} onTouchStart={() => warm("liverpool", "/api/liverpool")} onClick={() => choose("liverpool")}>Liverpool Telescope</button>
    </div>
    <div hidden={provider !== "microobservatory"}><MicroObservatoryBrowser {...props} preloads={preloads ?? undefined} onInitialListing={onInitialListing} onChooseLco={() => choose("lco")} /></div>
    {visited.includes("lco") && <div hidden={provider !== "lco"}><MicroObservatoryBrowser {...props} preloads={preloads ?? undefined} provider="lco" active={provider === "lco"} /></div>}
    {visited.includes("liverpool") && <div hidden={provider !== "liverpool"}><LiverpoolBrowser {...props} preloads={preloads ?? undefined} active={provider === "liverpool"} /></div>}
  </>;
}
