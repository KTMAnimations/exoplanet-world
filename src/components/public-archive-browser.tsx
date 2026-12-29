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
//raw frame archives each get a tab
const RAW_TABS = ["eso", "noirlab"] as const;
//quickest archive to run first
const TABS: [Provider, string, string | null][] = [
  ["microobservatory", "MicroObservatory", null],
  ["noirlab", "NOIRLab", "/api/noirlab"],
  ["liverpool", "Liverpool Telescope", "/api/liverpool"],
  ["eso", "ESO SPECULOOS", "/api/eso"],
  ["lco", "Las Cumbres Observatory", firstLcoSessions],
];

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
      {TABS.map(([tab, label, url]) => <button key={tab} className={provider === tab ? "active" : ""} aria-pressed={provider === tab} onPointerEnter={url ? () => warm(tab, url) : undefined} onFocus={url ? () => warm(tab, url) : undefined} onTouchStart={url ? () => warm(tab, url) : undefined} onClick={() => choose(tab)}>{label}</button>)}
    </div>
    <div hidden={provider !== "microobservatory"}><MicroObservatoryBrowser {...props} preloads={preloads ?? undefined} onChooseLco={() => choose("lco")} /></div>
    {visited.includes("liverpool") && <div hidden={provider !== "liverpool"}><LiverpoolBrowser {...props} preloads={preloads ?? undefined} active={provider === "liverpool"} /></div>}
    {visited.includes("lco") && <div hidden={provider !== "lco"}><MicroObservatoryBrowser {...props} preloads={preloads ?? undefined} provider="lco" active={provider === "lco"} /></div>}
    {RAW_TABS.map(tab => visited.includes(tab) && <div key={tab} hidden={provider !== tab}><RawArchiveBrowser {...props} provider={tab} preloads={preloads ?? undefined} active={provider === tab} /></div>)}
  </>;
}
