"use client";

import { useEffect, useMemo, useState, type ReactNode } from "react";
import { BookOpen, ChevronLeft, ChevronRight, LoaderCircle, Pause, Play } from "lucide-react";
import { DIPS_EXAMPLES_URL, DIPS_PANELS, dipsCases, guideFigures, type DipsExample, type DipsExamples } from "@/lib/dips-guide";
import { GUIDE_EXAMPLES_URL, GUIDE_PANELS, guideCases, type GuideExample, type GuideExamples } from "@/lib/second-look-guide";
import { secondLookFlags } from "@/lib/second-look";
import { huntFlags } from "@/lib/hunt";
import type { ReviewCurve } from "@/lib/review-curve";
import { CurvePlots } from "./second-look-review";
import { DipPlots } from "./dip-plots";
import local from "./second-look.module.css";
import guide from "./field-guide.module.css";

type Screen = "dips" | "secondLook";
const KEY = "exoplanet-world:field-guide";

/** Whether the guide is open: shown until a reviewer first hides it, remembered in this browser. */
export function useFieldGuide() {
  const [open, setOpen] = useState(() => { try { return localStorage.getItem(KEY) !== "hidden"; } catch { return true; } });
  const toggle = () => setOpen(value => {
    try { localStorage.setItem(KEY, value ? "hidden" : "shown"); } catch { /* the guide still toggles for this visit */ }
    return !value;
  });
  return [open, toggle] as const;
}

export function FieldGuideButton({ open, onToggle }: { open: boolean; onToggle: () => void }) {
  return <button className="text-button" aria-expanded={open} onClick={onToggle}><BookOpen size={14} /> {open ? "Hide guide" : "What to look for"}</button>;
}

/** Each decision in every review panel, with real examples of it. */
export function FieldGuide({ screen }: { screen: Screen }) {
  return screen === "dips" ? <DipsGuide /> : <SecondLookGuide />;
}

type Case = { id: string; name: string; decision: string; panels: readonly string[]; note?: string };

/** Examples load when the guide opens; tests pass them in. One example shows at a time,
 * so the guide fits beside the signal under review. */
function CaseGuide<Example extends { id: string }, Data extends { cases: Record<string, Example[]> }>({ cases, panels, url, initial, skip, children }: {
  cases: Case[]; panels: readonly string[]; url: string; initial?: Data; skip: string; children: (example: Example, data: Data) => ReactNode;
}) {
  const [chosen, setChosen] = useState(cases[0].id);
  const [shown, setShown] = useState(0);
  const [playing, setPlaying] = useState(true);
  const [data, setData] = useState<Data | null>(initial ?? null);
  const [failed, setFailed] = useState(false);
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    if (initial) return;
    let live = true;
    fetch(url).then(response => response.ok ? response.json() : Promise.reject(new Error(`HTTP ${response.status}`)))
      .then(value => { if (live) setData(value); }).catch(() => { if (live) setFailed(true); });
    return () => { live = false; };
  }, [url, initial, attempt]);
  const current = cases.find(item => item.id === chosen) ?? cases[0];
  const examples = data?.cases[chosen] ?? [];
  const index = examples.length ? shown % examples.length : 0;
  useEffect(() => {
    if (!playing || examples.length < 2) return;
    const timer = window.setInterval(() => {
      if (!document.hidden) setShown(value => (value + 1) % examples.length);
    }, 2000);
    return () => window.clearInterval(timer);
  }, [playing, examples.length, chosen, shown]);
  return <section className={guide.guide} aria-label="What to look for">
    <div className={`record-tabs ${guide.cases}`} aria-label="Decision">{cases.map(item =>
      <button key={item.id} className={item.id === chosen ? "active" : ""} aria-pressed={item.id === chosen} onClick={() => { setChosen(item.id); setShown(0); }}>{item.name}</button>)}</div>
    <p className={guide.note}><strong>{current.name}</strong> · {current.decision}{current.note && `. ${current.note}`}</p>
    <dl className={guide.look}>{panels.map((panel, panelIndex) => <div key={panel}><dt>{panel}</dt><dd>{current.panels[panelIndex]}</dd></div>)}</dl>
    {data ? examples.length > 0 && <div className={guide.case}>
      {examples.length > 1 && <div className={guide.step}>
        <button className="text-button" aria-label="Previous example" onClick={() => setShown(index + examples.length - 1)}><ChevronLeft size={15} /></button>
        <span>Example {index + 1} of {examples.length}</span>
        <button className="text-button" aria-label="Next example" onClick={() => setShown(index + 1)}><ChevronRight size={15} /></button>
        <button className="text-button" aria-label={playing ? "Pause examples" : "Play examples"} onClick={() => setPlaying(value => !value)}>{playing ? <Pause size={15} /> : <Play size={15} />}</button>
      </div>}
      {children(examples[index], data)}
    </div>
      : failed ? <p className={guide.note} role="alert">Examples unavailable. <button className="text-button" onClick={() => { setFailed(false); setAttempt(value => value + 1); }}>Retry</button></p>
        : <p className={guide.note} role="status"><LoaderCircle className="spin" size={14} /> Loading examples…</p>}
    <p className={guide.note}>{skip}</p>
  </section>;
}

export function SecondLookGuide({ initial }: { initial?: GuideExamples }) {
  return <CaseGuide<GuideExample, GuideExamples> cases={guideCases} panels={GUIDE_PANELS} url={GUIDE_EXAMPLES_URL} initial={initial} skip="No clear dip in Transit, or not sure? Skip.">
    {(example, data) => <CaseExample example={example} rules={data.rules} />}
  </CaseGuide>;
}

function CaseExample({ example, rules }: { example: GuideExample; rules: GuideExamples["rules"] }) {
  const curve = useMemo<ReviewCurve>(() => ({
    ...example.curve, state: "ready", skipped: [],
    ephemeris: { ...example.curve.ephemeris, epoch_btjd: 0, duration_assumed: false },
    sectors: example.curve.timeline.map(part => ({ sector: part.sector, pipeline: "SPOC", cadence_seconds: null })),
    transit: { bins: example.curve.transit.bins, points: [] },
  }), [example]);
  const flags = secondLookFlags(example.tags, new Map(Object.entries(rules)), curve);
  return <>
    <p className={guide.note}><strong>{example.name}</strong> · {example.note} · {curve.ephemeris.period_days.toFixed(2)} d</p>
    <p className={local.flags}>{flags.length ? <><strong>Against a planet</strong> · {flags.join(" · ")}</> : "No flags against a planet."}</p>
    <CurvePlots curve={curve} compact />
  </>;
}

export function DipsGuide({ initial }: { initial?: DipsExamples }) {
  return <CaseGuide<DipsExample, DipsExamples> cases={dipsCases} panels={DIPS_PANELS} url={DIPS_EXAMPLES_URL} initial={initial} skip="Not sure? Skip.">
    {example => <DipExample example={example} />}
  </CaseGuide>;
}

function DipExample({ example }: { example: DipsExample }) {
  const detail = useMemo(() => guideFigures(example.detail), [example]);
  return <>
    <p className={guide.note}><strong>{example.name}</strong> · {example.note} · S{detail.sector}</p>
    {detail.flags.length > 0 && <p className={local.flags}>{detail.flags.map(flag => huntFlags[flag] ?? flag).join(" · ")}</p>}
    <DipPlots detail={detail} compact />
  </>;
}
