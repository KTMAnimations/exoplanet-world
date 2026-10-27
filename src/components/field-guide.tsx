"use client";

import { useMemo, useState } from "react";
import { BookOpen } from "lucide-react";
import { fieldGuide, nearbySource, type GuideExample } from "@/lib/field-guide";
import { bins, dipRange } from "@/lib/hunt";
import { Fold } from "./second-look-review";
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

/** One real example of each decision, drawn like the review panels. */
export function FieldGuide({ screen }: { screen: Screen }) {
  return <section className={guide.guide} aria-label="What to look for">
    <div className={guide.examples}>{fieldGuide.map(example => <Example key={example.id} example={example} screen={screen} />)}</div>
    <p className={guide.note}>{screen === "secondLook" && <><strong>Nearby source</strong> · Dismiss: Nearby source. {nearbySource} </>}Not sure? Skip.</p>
  </section>;
}

function Example({ example, screen }: { example: GuideExample; screen: Screen }) {
  const series = useMemo(() => example.series.map(points => ({ bins: bins(points) })), [example]);
  const range = useMemo(() => dipRange(example.series.flat(), example.depth_ppm), [example]);
  const title = example.title.length === 2
    ? <><span className={local.oddKey}>{example.title[0]}</span> · <span className={local.evenKey}>{example.title[1]}</span></> : example.title[0];
  return <div className={guide.example}>
    <Fold title={title} note={example.source} series={series} half={example.half} hours={example.hours} range={range} label={example.label} />
    <p><strong>{example.name}</strong> · {example.decision[screen]}</p>
    <p>{example.tell[screen]}</p>
  </div>;
}
