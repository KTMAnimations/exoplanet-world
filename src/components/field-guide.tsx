"use client";

import { useEffect, useMemo, useState } from "react";
import { BookOpen, LoaderCircle } from "lucide-react";
import { fieldGuide, type GuideExample as DipsExample } from "@/lib/field-guide";
import { GUIDE_EXAMPLES_URL, GUIDE_PANELS, guideCases, type GuideCase, type GuideExample, type GuideExamples } from "@/lib/second-look-guide";
import { secondLookFlags } from "@/lib/second-look";
import { bins, dipRange } from "@/lib/hunt";
import type { ReviewCurve } from "@/lib/review-curve";
import { CurvePlots, Fold } from "./second-look-review";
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

type Rules = Map<string, { kind: string; label: string; description?: string }>;

/** Dips: one real example per decision. Second look: each decision in all four review panels. */
export function FieldGuide({ screen, rules }: { screen: Screen; rules?: Rules }) {
  if (screen === "secondLook") return <SecondLookGuide rules={rules ?? new Map()} />;
  return <section className={guide.guide} aria-label="What to look for">
    <div className={guide.examples}>{fieldGuide.map(example => <Example key={example.id} example={example} />)}</div>
    <p className={guide.note}>Not sure? Skip.</p>
  </section>;
}

function Example({ example }: { example: DipsExample }) {
  const series = useMemo(() => example.series.map(points => ({ bins: bins(points) })), [example]);
  const range = useMemo(() => dipRange(example.series.flat(), example.depth_ppm), [example]);
  const title = example.title.length === 2
    ? <><span className={local.oddKey}>{example.title[0]}</span> · <span className={local.evenKey}>{example.title[1]}</span></> : example.title[0];
  return <div className={guide.example}>
    <Fold title={title} note={example.source} series={series} half={example.half} hours={example.hours} range={range} label={example.label} />
    <p><strong>{example.name}</strong> · {example.decision}</p>
    <p>{example.tell}</p>
  </div>;
}

/** Examples load when the guide opens; tests pass them in. */
export function SecondLookGuide({ rules, initial }: { rules: Rules; initial?: GuideExamples }) {
  const [chosen, setChosen] = useState<GuideCase["id"]>("planet");
  const [data, setData] = useState<GuideExamples | null>(initial ?? null);
  const [failed, setFailed] = useState(false);
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    if (initial) return;
    let live = true;
    fetch(GUIDE_EXAMPLES_URL).then(response => response.ok ? response.json() : Promise.reject(new Error(`HTTP ${response.status}`)))
      .then(value => { if (live) setData(value); }).catch(() => { if (live) setFailed(true); });
    return () => { live = false; };
  }, [initial, attempt]);
  const current = guideCases.find(item => item.id === chosen) ?? guideCases[0];
  return <section className={guide.guide} aria-label="What to look for">
    <div className={`record-tabs ${guide.cases}`} aria-label="Decision">{guideCases.map(item =>
      <button key={item.id} className={item.id === chosen ? "active" : ""} aria-pressed={item.id === chosen} onClick={() => setChosen(item.id)}>{item.name}</button>)}</div>
    <p className={guide.note}><strong>{current.name}</strong> · {current.decision}{current.note && `. ${current.note}`}</p>
    <dl className={guide.look}>{GUIDE_PANELS.map((panel, index) => <div key={panel}><dt>{panel}</dt><dd>{current.panels[index]}</dd></div>)}</dl>
    {data ? data.cases[chosen].map(example => <CaseExample key={example.id} example={example} rules={rules} />)
      : failed ? <p className={guide.note} role="alert">Examples unavailable. <button className="text-button" onClick={() => { setFailed(false); setAttempt(value => value + 1); }}>Retry</button></p>
        : <p className={guide.note} role="status"><LoaderCircle className="spin" size={14} /> Loading examples…</p>}
    <p className={guide.note}>No clear dip in Transit, or not sure? Skip.</p>
  </section>;
}

function CaseExample({ example, rules }: { example: GuideExample; rules: Rules }) {
  const curve = useMemo<ReviewCurve>(() => ({
    ...example.curve, state: "ready", skipped: [],
    ephemeris: { ...example.curve.ephemeris, epoch_btjd: 0, duration_assumed: false },
    sectors: example.curve.timeline.map(part => ({ sector: part.sector, pipeline: "SPOC", cadence_seconds: null })),
    transit: { bins: example.curve.transit.bins, points: [] },
  }), [example]);
  const flags = secondLookFlags(example.tags, rules, curve);
  return <div className={guide.case}>
    <p className={guide.note}><strong>{example.name}</strong> · {example.note} · {curve.ephemeris.period_days.toFixed(2)} d</p>
    <p className={local.flags}>{flags.length ? <><strong>Against a planet</strong> · {flags.join(" · ")}</> : "No flags against a planet."}</p>
    <CurvePlots curve={curve} compact />
  </div>;
}
