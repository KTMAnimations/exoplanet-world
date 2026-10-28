"use client";

import { createContext, useContext } from "react";
import { ArrowUpRight } from "lucide-react";

/** Desktop workspaces open the authenticated website rather than a local API. */
export const InvestigationSiteContext = createContext<string | null>(null);

export function CandidateInvestigationLink({ name, observationId }: { name: string; observationId?: string }) {
  const site = useContext(InvestigationSiteContext);
  const query = new URLSearchParams({ candidate: name });
  if (!site && observationId && /^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/.test(observationId)) query.set("observation", observationId);
  const href = `${site?.replace(/\/$/, "") ?? ""}/discover/investigations?${query}`;
  return <a className="text-button" href={href} target={site ? "_blank" : undefined} rel={site ? "noreferrer" : undefined}>Investigate candidate <ArrowUpRight size={14} /></a>;
}
