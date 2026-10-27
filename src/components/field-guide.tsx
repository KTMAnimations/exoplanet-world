"use client";

import { useMemo, useState } from "react";
import { BookOpen } from "lucide-react";
import { fieldGuide, nearbySource, type GuideExample } from "@/lib/field-guide";
import { guidePanels, guideSectors, type GuidePanel } from "@/lib/second-look-guide";
import { bins, dipRange } from "@/lib/hunt";
import { foldRange, sectorList } from "@/lib/review-curve";
import { Fold, Timeline } from "./second-look-review";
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

/** Real examples drawn like the review panels: one per decision on Dips; on Second look, what its queue shows most. */
export function FieldGuide({ screen }: { screen: Screen }) {
  return <section className={guide.guide} aria-label="What to look for">
    <div className={`${guide.examples} ${screen === "secondLook" ? guide.panels : ""}`}>{screen === "secondLook"
      ? <>{guidePanels.map(example => <PanelExample key={example.verdict} example={example} />)}<SectorsExample /></>
      : fieldGuide.map(example => <Example key={example.id} example={example} />)}</div>
    <p className={guide.note}>{screen === "secondLook" && <><strong>Nearby source</strong> · Dismiss: Nearby source. {nearbySource} No clear dip in Transit, or not sure? Skip.</>}{screen === "dips" && "Not sure? Skip."}</p>
  </section>;
}

function Example({ example }: { example: GuideExample }) {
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

function PanelExample({ example }: { example: GuidePanel }) {
  const series = useMemo(() => example.series.map(part => ({ bins: part })), [example]);
  const range = useMemo(() => foldRange({ transit: { bins: example.transit ?? example.series[0] } }), [example]);
  const title = example.panel === "Odd · Even" ? <><span className={local.oddKey}>Odd</span> · <span className={local.evenKey}>Even</span></> : example.panel;
  return <div className={guide.example}>
    <Fold title={title} note={example.source} series={series} half={Math.min(example.period_days * 12, example.duration_hours * 3)} hours={example.duration_hours}
      range={range} label={example.panel === "Phase 0.5" ? "Hours from phase 0.5" : "Hours from mid-transit"} />
    <p><strong>{example.verdict}</strong> · {example.decision}</p>
    <p>{example.tell}</p>
  </div>;
}

function SectorsExample() {
  const { curve } = guideSectors;
  return <div className={guide.example}>
    <Timeline curve={curve} title={`Sectors ${sectorList(curve.timeline.map(part => part.sector))}`} note={guideSectors.source} />
    <p><strong>{guideSectors.verdict}</strong> · {guideSectors.decision}</p>
    <p>{guideSectors.tell}</p>
  </div>;
}
