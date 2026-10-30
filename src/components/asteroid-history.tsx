"use client";
import Link from "next/link";
import { useEffect, useState } from "react";
import { readApiResponse, apiErrorMessage } from "@/lib/api-response";
import { asteroidRunHref, type AsteroidRun } from "@/lib/asteroids";
import styles from "./asteroids.module.css";

type Sort = "updated_at" | "date" | "flags";
export function AsteroidHistory() {
  const [items,setItems]=useState<AsteroidRun[]>([]),[loading,setLoading]=useState(true),[error,setError]=useState("");
  const [scope,setScope]=useState<"mine"|"all">("mine"),[query,setQuery]=useState("");
  const [sort,setSort]=useState<Sort>("updated_at"),[descending,setDescending]=useState(true),[page,setPage]=useState(0);
  useEffect(()=>{const controller=new AbortController();
    void fetch('/api/asteroids/runs',{cache:'no-store',signal:controller.signal}).then(r=>readApiResponse<{items:AsteroidRun[]}>(r,'Could not load previous runs')).then(data=>{setItems(data.items);setLoading(false);}).catch(e=>{if(!controller.signal.aborted){setError(apiErrorMessage(e,'Could not load previous runs'));setLoading(false);}});
    return()=>controller.abort();
  },[]);
  const filtered=items.filter(r=>(scope==='all'||r.mine)&&`${r.search.date} ${r.search.ra.toFixed(3)} ${r.search.dec.toFixed(3)}`.includes(query.trim()));
  filtered.sort((a,b)=>{const x=sort==='date'?a.search.date:sort==='flags'?a.flags:a.updated_at,y=sort==='date'?b.search.date:sort==='flags'?b.flags:b.updated_at;return (x<y?-1:x>y?1:a.id.localeCompare(b.id))*(descending?-1:1);});
  const changeSort=(value:Sort)=>{if(sort===value)setDescending(v=>!v);else {setSort(value);setDescending(true);}setPage(0);};
  const heading=(key:Sort,label:string)=><th scope="col" aria-sort={sort===key?(descending?'descending':'ascending'):'none'}><button className="text-button" onClick={()=>changeSort(key)}>{label}{sort===key?(descending?' ↓':' ↑'):''}</button></th>;
  return <section className={styles.history} aria-label="Previous runs">
    <div className={styles.runHeading}><h2>Previous runs</h2><div className={styles.runTabs} aria-label="Run scope"><button className="text-button" aria-pressed={scope==='mine'} onClick={()=>{setScope('mine');setPage(0);}}>My runs</button><button className="text-button" aria-pressed={scope==='all'} onClick={()=>{setScope('all');setPage(0);}}>All runs</button></div></div>
    <label className={styles.runSearch}>Find a date or coordinates<input type="search" value={query} onChange={e=>{setQuery(e.target.value);setPage(0);}} /></label>
    {loading?<p role="status">Loading runs…</p>:error?<p role="alert">{error}</p>:<>
      <div className={styles.runTable}><table><thead><tr>{heading('date','Observed')}<th scope="col">Sky position</th>{heading('updated_at','Updated')}{heading('flags','Your decisions')}<th scope="col"><span className={styles.srOnly}>Open</span></th></tr></thead><tbody>
        {filtered.slice(page*20,(page+1)*20).map(r=><tr key={r.id}><td>{r.search.date}</td><td>{r.search.ra.toFixed(3)}°, {r.search.dec.toFixed(3)}°</td><td>{r.updated_at.slice(0,16).replace('T',' ')}</td><td>{([['keep','Yes'],['artifact','No'],['unsure','Unsure']] as const).filter(([key])=>r.decisions[key]).map(([key,label])=>`${label}${r.decisions[key]>1?` × ${r.decisions[key]}`:''}`).join(' · ')||'—'}</td><td><Link href={asteroidRunHref(r.id,r.mine?'results':'review',r.finding_id)} aria-label={`${r.mine?'View results':'Review images'} for ${r.search.date} · ${r.search.ra.toFixed(3)}°, ${r.search.dec.toFixed(3)}°`}>{r.mine?'View results':'Review images'}</Link></td></tr>)}
      </tbody></table></div>
      {!filtered.length&&<p>{scope==='mine'?'No decisions yet. Runs appear here after you save Yes, No, or Unsure.':'No matching classified runs.'}</p>}
      {filtered.length>20&&<nav className={styles.navigation} aria-label="Runs pages"><button className="text-button" disabled={!page} onClick={()=>setPage(p=>p-1)}>Previous</button><span>{page+1} / {Math.ceil(filtered.length/20)}</span><button className="text-button" disabled={(page+1)*20>=filtered.length} onClick={()=>setPage(p=>p+1)}>Next</button></nav>}
    </>}
  </section>;
}
