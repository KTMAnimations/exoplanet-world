"use client";

import { Suspense, useContext } from "react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { ArrowRight, FlaskConical, Play, Plus } from "lucide-react";
import { queryFrom } from "@/lib/roman-client";
import { useDashboardAccount } from "@/components/transit-dashboard";
import type { RomanRun } from "@/lib/roman-types";
import { Back, LockAction } from "./access";
import { RequestForm } from "./request";
import { WatchSummary } from "./release-watch";
import { ResultView } from "./result";
import { RunView, RunState, pollRun } from "./runs";
import { Loading, Problem, SignIn, dataKinds, useRomanRead, utc } from "./shared";
import styles from "./roman.module.css";

type Account = ReturnType<typeof useDashboardAccount>;
type History = { runs: RomanRun[] };

function pollList({ runs }: History) {
  return runs.some(run => pollRun(run)) ? 15_000 : 0;
}

function SearchList({ runs }: History) {
  return <div className={styles.history}>
    <div className={styles.historyRow} aria-hidden>
      <span>Search</span><span>Status</span><span>Stars searched</span><span>Signals</span><span>Unreviewed</span><span>Updated (UTC)</span>
    </div>
    {runs.map(run => {
      const { searched, sources, signals, reviewed, failed } = run.counts;
      const benchmark = run.mode === "benchmark";
      const remaining = Math.max(0, signals - reviewed);
      const path = `/roman/${run.id}`;
      const showAll = !signals && (searched || failed) && run.state !== "queued" && run.state !== "running";
      return <div key={run.id} className={styles.historyRow}>
        <span className={styles.source}>
          <Link prefetch={false} href={showAll ? path + "?filter=all" : path}>
            {run.name}<ArrowRight size={15} aria-hidden />
          </Link>
          <small>{benchmark ? "Recovery tests" : dataKinds[run.data_kind]}{run.watch && (run.watch_seconds === 60 ? " · Every minute" : " · Hourly")}</small>
        </span>
        <RunState run={run} />
        <span className={styles.count}>{benchmark ? null : <>{searched.toLocaleString("en-US")}{sources > searched && ` / ${sources.toLocaleString("en-US")}`}<small> searched</small></>}</span>
        <span className={styles.count}>{!benchmark && (searched || signals) ? <>{signals}<small>{signals === 1 ? " signal" : " signals"}</small></> : null}</span>
        <span className={styles.count}>{benchmark || !signals ? null : remaining ?
          <Link prefetch={false} className={styles.reviewLink} href={path + "?filter=unreviewed"} aria-label={`Review ${remaining} unreviewed signals in ${run.name}`}>
            {remaining}<small> unreviewed</small>
          </Link> : <>0<small> unreviewed</small></>}</span>
        <time className={styles.updated} dateTime={run.updated_at}>{utc(run.updated_at, false)}<small> UTC</small></time>
      </div>;
    })}
  </div>;
}

function Searches({ owner, loading, onSignIn }: Account) {
  const lock = useContext(LockAction);
  const { data, error, retry } = useRomanRead<History>(owner ? "" : null, pollList, owner);
  const runs = data?.runs ?? [];
  const observed = runs.filter(run => run.data_kind !== "synthetic");
  const tests = runs.filter(run => run.data_kind === "synthetic");
  return <>
    <header className={`page-head ${styles.homeHead}`}>
      <h1>Roman</h1>
      <div className={styles.actions}>
        {lock}
        <Link href="/roman/new" className="primary-button" prefetch={false}><Plus aria-hidden />New search</Link>
      </div>
    </header>
    <WatchSummary />
    <section className={styles.historySection} aria-labelledby="personal-searches">
      <h2 id="personal-searches">My searches</h2>
      {loading || (owner && !data && !error) ? <Loading>Loading searches…</Loading> : !owner ?
        <button type="button" className={styles.text} onClick={onSignIn}>Sign in to view your searches</button> : null}
      <Problem error={error} retry={retry} />
      {data && (observed.length ? <SearchList runs={observed} /> :
        <p>No saved searches. Use <Link className={styles.text} href="/roman/new" prefetch={false}>New search</Link> to search the WFI archive or upload light curves.</p>)}
    </section>
    <details className={styles.testTools}>
      <summary>Test tools{tests.length > 0 && ` · ${tests.length} saved`}</summary>
      <div className={styles.actions}>
        <Link className="secondary-button" href="/roman/new?mode=demo" prefetch={false}><Play aria-hidden />Simulation</Link>
        <Link className="secondary-button" href="/roman/new?mode=benchmark" prefetch={false}><FlaskConical aria-hidden />Recovery tests</Link>
      </div>
      {tests.length > 0 && <SearchList runs={tests} />}
    </details>
  </>;
}

function RomanRoute({ path, account }: { path: string[]; account: Account }) {
  const [runId, , resultId] = path;
  const params = useSearchParams();
  const { loading, owner, onSignIn } = account;
  if (runId === "new") {
    const mode = params.get("mode");
    const tool = mode === "demo" || mode === "benchmark" ? mode : undefined;
    return <>
      <Back />
      <header className="page-head"><h1>{tool === "demo" ? "Simulation" : tool === "benchmark" ? "Recovery tests" : "New search"}</h1></header>
      <RequestForm key={tool} signedIn={!!owner} tool={tool} loading={loading} />
    </>;
  }
  if (loading) return <Loading>Opening Roman searches…</Loading>;
  if (!owner) return <>
    <Back />
    <header className="page-head"><h1>Roman results</h1></header>
    <button type="button" className="primary-button" onClick={onSignIn}>Sign in to view results</button>
  </>;
  const query = queryFrom(params);
  return resultId
    ? <ResultView key={`${owner}/${runId}/${resultId}`} runId={runId} resultId={resultId} query={query} />
    : <RunView key={`${owner}/${runId}`} runId={runId} query={query} />;
}

export function RomanWorkspace({ path }: { path: string[] }) {
  const account = useDashboardAccount();
  return <div className={`product-page page-enter ${styles.page} ${path[0] === "new" ? styles.create : ""}`}>
    <SignIn.Provider value={account.onSignIn}>
      {path.length === 0 ? <Searches {...account} /> :
        <Suspense fallback={<Loading>Opening Roman searches…</Loading>}>
          <RomanRoute path={path} account={account} />
        </Suspense>}
    </SignIn.Provider>
  </div>;
}
