"use client";

import { Suspense, useState } from "react";
import Link from "next/link";
import { usePathname, useSearchParams } from "next/navigation";
import { ArrowRight, Plus, X } from "lucide-react";
import { queryFrom } from "@/lib/roman-client";
import { useDashboardAccount } from "@/components/transit-dashboard";
import type { RomanRun } from "@/lib/roman-types";
import { RequestForm } from "./request";
import { WatchSummary } from "./release-watch";
import { ResultView } from "./result";
import { RunView, RunState, pollRun } from "./runs";
import { Back, Loading, Problem, SignIn, dataKinds, useRomanRead, utc } from "./shared";
import styles from "./roman.module.css";

type Props = { loading: boolean; owner?: string; onSignIn: () => void };
type History = { runs: RomanRun[] };

function pollList({ runs }: History) {
  return runs.some(run => pollRun(run)) ? 15_000 : 0;
}

function Searches({ owner }: { owner?: string }) {
  const { data, error, retry } = useRomanRead<History>(owner ? "" : null, pollList, owner);
  // Keep a guest's configured form open through the sign-in dialog.
  const [opened, setOpened] = useState(!owner);
  const runs = data?.runs ?? [];
  const showForm = opened || runs.length === 0;
  return <>
    <header className="page-head">
      <h1>Roman searches</h1>
      {runs.length > 0 && <button type="button" className={opened ? "secondary-button" : "primary-button"}
        aria-expanded={opened} onClick={() => setOpened(!opened)}>
        {opened ? <><X aria-hidden />Close form</> : <><Plus aria-hidden />New search</>}
      </button>}
    </header>
    {owner && !data && !error && <Loading>Loading searches…</Loading>}
    <Problem error={error} retry={retry} />
    {showForm && (!!data || !!error || opened) && <RequestForm signedIn={!!owner} />}
    {runs.length > 0 && <section className={styles.list} aria-label="Searches">
      <div className={styles.historyRow} aria-hidden>
        <span>Search</span><span>Status</span><span>Sources searched</span><span>Signals</span><span>Updated</span>
      </div>
      {runs.map(run => <Link key={run.id} href={`/roman/${run.id}`} prefetch={false} className={styles.historyRow}>
        <span className={styles.source}><strong>{run.name}</strong><small>{dataKinds[run.data_kind]}{run.watch ? (run.watch_seconds === 60 ? " · Every minute" : " · Hourly") : ""}</small></span>
        <RunState run={run} />
        <span className={styles.count}>{run.mode === "benchmark" ? "—" : run.counts.searched}<small> searched</small></span>
        <span className={styles.count}>{run.mode === "benchmark" ? "—" : run.counts.signals}<small> signals</small></span>
        <span className={styles.updated}>{utc(run.updated_at)}</span><ArrowRight size={16} aria-hidden />
      </Link>)}
    </section>}
  </>;
}

function RomanRoute({ loading, owner, onSignIn }: Props) {
  const [, , runId, , resultId] = usePathname().split("/");
  const query = queryFrom(useSearchParams());
  if (loading) return <Loading>Opening Roman searches…</Loading>;
  if (!runId) return <Searches owner={owner} />;
  if (!owner) return <>
    <Back />
    <header className="page-head"><h1>Roman results</h1></header>
    <button type="button" className="primary-button" onClick={onSignIn}>Sign in to view results</button>
  </>;
  return resultId
    ? <ResultView key={`${owner}/${runId}/${resultId}`} runId={runId} resultId={resultId} query={query} />
    : <RunView key={`${owner}/${runId}`} runId={runId} query={query} />;
}

export function RomanWorkspace({ home }: { home: boolean }) {
  const props = useDashboardAccount();
  return <div className={`product-page page-enter ${styles.page}`}>
    {home && <WatchSummary />}
    <SignIn.Provider value={props.onSignIn}>
      <Suspense fallback={<Loading>Opening Roman searches…</Loading>}>
        <RomanRoute {...props} />
      </Suspense>
    </SignIn.Provider>
  </div>;
}
