"use client";

import { allowListingPreload } from "@/lib/listing-preloads";
import Link from "next/link";
import { ChevronDown } from "lucide-react";
import { useEffect, useId, useRef, useState } from "react";
import styles from "./coming-soon-nav.module.css";

const pages = [
  { view: "discover", href: "/discover", label: "Discover" },
  { view: "asteroids", href: "/asteroids", label: "Asteroids" },
];

function warmWorkspace(view: string) {
  if (!allowListingPreload()) return;
  if (view === "discover") void import("./discovery-workspace").catch(() => {});
  if (view === "asteroids") void import("./asteroids-workspace").catch(() => {});
}

export function ComingSoonNav({ active, mobile = false, onNavigate }: {
  active: string; mobile?: boolean; onNavigate?: () => void;
}) {
  const [open, setOpen] = useState(false);
  const group = useRef<HTMLDivElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const id = useId();
  useEffect(() => {
    if (!open) return;
    const outside = (event: PointerEvent) => {
      if (!group.current?.contains(event.target as Node)) setOpen(false);
    };
    document.addEventListener("pointerdown", outside);
    return () => document.removeEventListener("pointerdown", outside);
  }, [open]);
  return <div ref={group} className={`${styles.group}${mobile ? ` ${styles.mobile}` : ""}`}
    onBlur={event => { if (!event.currentTarget.contains(event.relatedTarget)) setOpen(false); }}
    onKeyDown={event => {
      if (open && event.key === "Escape") { event.preventDefault(); event.stopPropagation(); setOpen(false); trigger.current?.focus(); }
    }}>
    <button ref={trigger} type="button" className={`nav-item ${styles.trigger}${pages.some(page => page.view === active) ? " nav-item--active" : ""}`}
      aria-expanded={open} aria-controls={id} onClick={() => setOpen(value => !value)}>
      Coming soon <ChevronDown size={14} aria-hidden="true" />
    </button>
    <div id={id} className={styles.panel} hidden={!open}>
      {pages.map(page => <Link key={page.view} href={page.href} onPointerEnter={() => warmWorkspace(page.view)} onFocus={() => warmWorkspace(page.view)} aria-current={active === page.view ? "page" : undefined}
        onNavigate={() => { setOpen(false); onNavigate?.(); }}>
        {page.label}
      </Link>)}
    </div>
  </div>;
}
