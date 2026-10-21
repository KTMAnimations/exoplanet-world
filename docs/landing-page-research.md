# Public landing page

Reviewed 20 October 2026. The audience and mission wording come from Jane: interested
high-school students without access to astronomy equipment and resources.

## References

| Organization | Homepage structure | Applied to Exoplanet World |
| --- | --- | --- |
| [Celestial Reach](https://celestialreach.org/) | Students and mission first; specific programs; separate donation, volunteer, and partner paths. | Name the student audience in the introduction; explain the work before asking visitors to use the workspace. |
| [Astronomy for Equity](https://astro4equity.org/) | Named access programs, mission and vision, support, program updates, and testimony. | Explain how access to telescope data and analysis addresses the equipment barrier. Keep participation and support visible. |
| [AAVSO](https://aavso.org/) | Invitation to contribute, community activity, published impact, and observing guidance. Tools have their own destination. | Treat the workspace as one part of the organization; use a real archived light curve to explain the work. |
| [The Planetary Society](https://www.planetary.org/) | Mission areas, stories and results, membership, and support. | Organize around purpose, work, and involvement rather than software features. |
| [Astronomers Without Borders](https://astronomerswithoutborders.org/) | Shared purpose, programs, impact stories, community, and support. | Use astronomy photography and clear routes for students, educators, and contributors. |
| [Climate Cardinals](https://www.climatecardinals.org/) | Bold sans-serif headings, full-width color sections, mission, program examples, and direct calls to participate. | Use consistent bold headings and full-width photography and mission sections. Remove decorative indicators, mixed display fonts, and ornamental image crops. |

The live Celestial Reach site presented a browser challenge during review; its
indexed homepage and Get Involved page supplied the structural reference.

## Content and implementation

- `/` is a public, static organization homepage. `/observations` remains the workspace.
- Preserve Jane's mission language. Explain light curves and shared research without
  inventing programs, participation totals, partnerships, or published papers.
- Present coauthorship as an opportunity, using Jane's mission language.
- Feature the original WASP-39 b light curve requested by Jane, observed 7 June 2024
  by RVBA and submitted to AAVSO as record 18957. Retain the complete scientific plot.
- Use the existing Manrope identity and shared site color tokens, with white
  backgrounds and full-width astronomy photography. No separate cream/sage palette,
  decorative italic emphasis or indicator dots. Jane subsequently requested a slight
  tilt on the featured light curve; apply this with CSS without altering the source image.
  Scope the styles to the homepage.
- Include the official NASA/JPL/Caltech lockup, standalone Caltech wordmark,
  AAVSO logo, and UC Santa Barbara wordmark in a banner without a visible heading.
  Keep logo colors and proportions.
- Remove repeated slogans, independence disclaimers, and redundant status text.
- Omit coauthorship caveats, the featured graph's observation/observer caption,
  and public HCB application status. Remove the duplicate outer planet heading
  and homepage AAVSO record link; retain the original plot and gallery link.
- Send public inquiries to `/contact`. Keep the private
  project repository out of public calls to contribute.
- Replace contributor recruitment with school/club setup. Use a balanced contact
  layout, link to royvaid.com, and offer meeting requests through the contact email.
- Route research calls to action to `/observations`, including the student entry.
- Use one compact footer with a horizontal navigation row and © 2026 alongside
  it on desktop. Let links wrap on small screens, without a separate copyright
  divider or duplicate logo.
- Include Purdue and Las Cumbres Observatory logos in the homepage banner.
- HCB fiscal sponsorship is pending; retain the README follow-up.
  After acceptance, use the public donation URL and
  [HCB's sponsorship wording](https://hcb.hackclub.com/branding).
