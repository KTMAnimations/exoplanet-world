"use client";

import { useState } from "react";
import { MicroObservatoryBrowser } from "@/components/microobservatory-browser";
import type { JobRecord } from "@/lib/jobs";
import { LockKeyhole } from "lucide-react";
import { PrivateWorkspacePrompt, usePrivateWorkspaceAccess } from "./private-workspace-access";
import styles from "./private-workspace-access.module.css";

function LcoArchiveBrowser(props: { onImported: (job: JobRecord) => void }) {
  const access = usePrivateWorkspaceAccess();
  if (access.checking || !access.unlocked) return <PrivateWorkspacePrompt access={access} title="LCO" />;
  return <>
    <div className={styles.toolbar}><button className="secondary-button" disabled={access.busy} onClick={() => void access.lock()}><LockKeyhole size={14} /> Lock</button></div>
    {access.error && <p className={styles.error} role="alert">{access.error}</p>}
    <MicroObservatoryBrowser {...props} provider="lco" />
  </>;
}

export function PublicArchiveBrowser(props: { onImported: (job: JobRecord) => void }) {
  const [provider, setProvider] = useState<"microobservatory" | "lco">("microobservatory");
  return <>
    <div className="record-tabs archive-providers" role="group" aria-label="Data archive">
      <button className={provider === "microobservatory" ? "active" : ""} aria-pressed={provider === "microobservatory"} onClick={() => setProvider("microobservatory")}>MicroObservatory</button>
      <button className={provider === "lco" ? "active" : ""} aria-pressed={provider === "lco"} onClick={() => setProvider("lco")}>Las Cumbres Observatory</button>
    </div>
    {provider === "lco" ? <LcoArchiveBrowser {...props} /> : <MicroObservatoryBrowser {...props} onChooseLco={() => setProvider("lco")} />}
  </>;
}
