"use client";

import { useEffect, useId, useRef, useState, type ReactNode } from "react";
import { Menu, X } from "lucide-react";
import styles from "@/app/home.module.css";

export function PublicSiteNavigation({ children }: { children: ReactNode }) {
  const [open, setOpen] = useState(false);
  const navigationId = useId();
  const container = useRef<HTMLDivElement>(null);
  const toggle = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    if (!open) return;
    const dismiss = (event: PointerEvent) => {
      if (event.target instanceof Node && !container.current?.contains(event.target)) setOpen(false);
    };
    const escape = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        setOpen(false);
        toggle.current?.focus();
      }
    };
    document.addEventListener("pointerdown", dismiss);
    document.addEventListener("keydown", escape);
    return () => {
      document.removeEventListener("pointerdown", dismiss);
      document.removeEventListener("keydown", escape);
    };
  }, [open]);

  return <div className={styles.navigation} ref={container} onBlur={event => {
    if (!event.currentTarget.contains(event.relatedTarget)) setOpen(false);
  }}>
    <button className={styles.menuToggle} type="button" ref={toggle} aria-expanded={open} aria-controls={navigationId}
      aria-label={open ? "Close navigation" : "Open navigation"} onClick={() => setOpen(value => !value)}>
      {open ? <X size={18} aria-hidden="true" /> : <Menu size={18} aria-hidden="true" />}<span>Menu</span>
    </button>
    <nav id={navigationId} className={styles.nav} data-open={open} aria-label="Main navigation" onClick={event => {
      if (event.target instanceof Element && event.target.closest("a")) setOpen(false);
    }}>{children}</nav>
  </div>;
}
