"use client";

import { useState } from "react";
import { MicroObservatoryBrowser } from "@/components/microobservatory-browser";
import type { JobRecord } from "@/lib/jobs";

export function PublicArchiveBrowser(props: { onImported: (job: JobRecord) => void; onCheckout: () => void; onHaveData: () => void }) {
  const [provider, setProvider] = useState<"microobservatory" | "lco">("microobservatory");
  return <>
    <div className="record-tabs archive-providers" role="group" aria-label="Data archive">
      <button className={provider === "microobservatory" ? "active" : ""} aria-pressed={provider === "microobservatory"} onClick={() => setProvider("microobservatory")}>MicroObservatory</button>
      <button className={provider === "lco" ? "active" : ""} aria-pressed={provider === "lco"} onClick={() => setProvider("lco")}>Las Cumbres Observatory</button>
    </div>
    <MicroObservatoryBrowser key={provider} {...props} provider={provider} />
  </>;
}
