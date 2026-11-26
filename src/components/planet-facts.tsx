import { Fragment } from "react";
import { planetFactLinks, planetFactRows, type PlanetFacts } from "@/lib/planet-fact-text";

/** Archive values for a planet page, with their source. `name` is the name the page shows for the planet. */
export function PlanetFactsBlock({ facts, name }: { facts: PlanetFacts; name?: string }) {
  const rows = planetFactRows(facts, name), links = planetFactLinks(facts);
  return <section className="planet-facts" aria-label={`About ${name ?? facts.name}`}>
    {rows.length > 0 && <dl>{rows.map(([label, value]) => <div key={label}><dt>{label}</dt><dd>{value}</dd></div>)}</dl>}
    <p>Planet data: {links.map((link, index) => <Fragment key={link.href}>{index > 0 && " · "}<a href={link.href} target="_blank" rel="noreferrer">{link.label}</a></Fragment>)}</p>
  </section>;
}
