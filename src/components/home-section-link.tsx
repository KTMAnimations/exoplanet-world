"use client";

import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { useEffect, type ReactNode } from "react";

const pendingSection = "exoplanet-world:home-section";

function visitSection(id: string) {
  const section = document.getElementById(id);
  if (!section) return false;
  section.scrollIntoView({ behavior: window.matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth" });
  if (!section.hasAttribute("tabindex")) section.setAttribute("tabindex", "-1");
  section.focus({ preventScroll: true });
  return true;
}

export function HomeSectionLink({ section, className, children }: { section: string; className?: string; children: ReactNode }) {
  const pathname = usePathname();
  const router = useRouter();
  useEffect(() => {
    if (pathname !== "/") return;
    try {
      if (sessionStorage.getItem(pendingSection) === section && visitSection(section)) sessionStorage.removeItem(pendingSection);
    } catch { /* Section links still work on the homepage without storage. */ }
  }, [pathname, section]);
  return <Link href="/" className={className} onClick={event => {
    if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    if ((pathname === "/" || section === "main") && visitSection(section)) return;
    try { sessionStorage.setItem(pendingSection, section); } catch { /* Open the homepage if storage is unavailable. */ }
    router.push("/", { scroll: false });
  }}>{children}</Link>;
}
