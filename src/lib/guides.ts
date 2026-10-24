export type ResearchGuide = {
  slug: string;
  title: string;
  description: string;
  category: string;
  updated: string;
  sections: { id: string; title: string; paragraphs: string[] }[];
  sources: { title: string; url: string }[];
  next: string;
};

export const researchGuides: ResearchGuide[] = [
  {
    slug: "exoplanet-research-without-a-telescope",
    title: "Exoplanet research without a telescope",
    description: "A starting point for students and astronomy clubs: use public telescope observations, measure a transit light curve, and document what the data show.",
    category: "Start here",
    updated: "2026-10-24",
    sections: [
      { id: "what-you-measure", title: "What you can measure", paragraphs: [
        "During a transit, a planet passes in front of its host star and blocks a small fraction of its light. A series of images lets you measure the star’s brightness over time. Plotting those measurements produces a light curve.",
        "You can work with observations from public telescope archives without collecting images yourself. Exoplanet World provides a workspace for reviewing those images, running EXOTIC, and preparing a report for AAVSO. A useful first project is to analyze a known transiting planet and explain the quality and limitations of your measurement.",
      ] },
      { id: "choose-data", title: "Choose your first observing sequence", paragraphs: [
        "Open the research workspace and sign in with your AAVSO account. From New reduction, open the public archive or choose a ZIP of original observations you already have. MicroObservatory provides recent observing nights; LCO data can also be used where that archive is available in your workspace.",
        "Choose one sequence for a known target. When possible, use a night that includes measurements before, during, and after the predicted transit. Those surrounding measurements help distinguish the transit from changes in observing conditions. A short or incomplete sequence can still be informative, but it needs a more cautious interpretation.",
      ] },
      { id: "make-a-measurement", title: "Turn the images into a measurement", paragraphs: [
        "Review the frames, confirm the planet and observing settings, and locate the target star. Select suitable comparison stars so the analysis can account for changes shared across the field. The EXOTIC guide explains this workflow in more detail.",
        "The fitted curve is a model of the measurements. Review the individual points, their uncertainties, and the residuals rather than judging the result only by how smooth the model looks. Clouds, saturation, tracking problems, and neighboring stars can affect the measured brightness.",
      ] },
      { id: "document-your-work", title: "Make the project reproducible", paragraphs: [
        "Record the data source, observing date, telescope, filter, target, and choices you made while reviewing frames and stars. Keep the downloaded result package with your project notes. Explain why you excluded a frame or changed a comparison star.",
        "For a class or club, compare the choices made by different students on the same observing sequence. Differences between reductions are an opportunity to examine uncertainty and method; they are not independent observations of additional transits.",
        "When the reduction is ready, review the AAVSO submission guide. A submitted observation can support follow-up research, but a submission alone is not a new-planet discovery or a peer-reviewed publication.",
      ] },
    ],
    sources: [{ title: "NASA Exoplanet Watch", url: "https://science.nasa.gov/citizen-science/exoplanet-watch/" }],
    next: "exotic-in-your-browser",
  },
  {
    slug: "exotic-in-your-browser",
    title: "Run EXOTIC in your browser",
    description: "Work through your first exoplanet transit reduction in Exoplanet World: review frames, choose the target and comparison stars, run EXOTIC, and inspect the fit.",
    category: "Data analysis",
    updated: "2026-10-24",
    sections: [
      { id: "prepare-observations", title: "1. Open the original observations", paragraphs: [
        "Choose an observing sequence from the public archive, or select a ZIP containing your original observations. The workspace inspects the FITS files and identifies the observing settings and available calibration frames. Keep the original file so you can reconnect it if you need it again.",
        "Local execution runs the reduction on your computer. Keep its browser tab open and your computer awake during the calculation. Large sequences use browser storage as well as memory, so available disk space still matters. Server execution runs the reduction remotely. Online services are also used for AAVSO submission and may assist with plate solving.",
      ] },
      { id: "review-frames", title: "2. Review the frames and calibration", paragraphs: [
        "Look through the sequence for frames affected by clouds, poor tracking, trails, or a target that leaves the image. Review automatic warnings in context and record the reason for any exclusions. Keep enough useful data to describe the observing baseline and the transit.",
        "Use the calibrated preview when compatible calibration is available. A sequence without compatible bias, dark, or flat frames can still have a usable raw preview; that does not mean calibration was applied. LCO BANZAI images already include their archive calibration, which the reduction preserves rather than repeating those corrections.",
      ] },
      { id: "select-stars", title: "3. Confirm the target and comparison stars", paragraphs: [
        "Check that the selected reference frame, planet name, filter, and observing location match the original data. Plate solving relates image pixels to sky coordinates, helping the workspace locate the target. Verify the marked star against the reference image rather than relying on a plausible-looking light curve later.",
        "Choose comparison stars that are distinct, unsaturated, and usable throughout the sequence. Suggested stars are starting points for that review. A bright star that is saturated or blended with a neighbor may be a poor comparison, and a star near the edge may move out of the field as the telescope tracks.",
      ] },
      { id: "run-and-review", title: "4. Run EXOTIC and inspect the result", paragraphs: [
        "Start the reduction after reviewing the settings and star positions. EXOTIC measures the stars and fits the transit model. The workspace reports progress through preparation, registration, photometry, and fitting; these stages can take different amounts of time.",
        "Compare the model with the measurements and uncertainties. Look at the residuals for structure and at the corner plot for parameter uncertainty. A fitted transit-shaped line is not sufficient evidence that every input choice was correct. Review unexpected scatter, implausible parameters, or missing baseline before submitting.",
        "Download the result package and keep it with your review notes. Results calculated locally must be saved to your account before the online submission service can use them. Continue with the AAVSO guide when you are ready to share the report.",
      ] },
    ],
    sources: [{ title: "EXOTIC: EXOplanet Transit Interpretation Code", url: "https://github.com/rzellem/EXOTIC" },
      { title: "NASA Exoplanet Watch: how to contribute", url: "https://science.nasa.gov/citizen-science/exoplanet-watch/how-to-contribute/" }],
    next: "submit-an-exoplanet-light-curve-to-aavso",
  },
  {
    slug: "submit-an-exoplanet-light-curve-to-aavso",
    title: "Submit an exoplanet light curve to AAVSO",
    description: "Review an EXOTIC reduction, check the observing information, submit through Exoplanet World, and confirm the matching AAVSO record.",
    category: "Share a result",
    updated: "2026-10-24",
    sections: [
      { id: "review-the-result", title: "1. Review the completed reduction", paragraphs: [
        "Before submitting, inspect the light curve, its uncertainties, and the fit residuals. Check the observing coverage and any frame exclusions. Investigate an unexpected fit or a questionable target selection before treating the output as a finished observation.",
        "Confirm the target, observing date, original telescope and location, and filter. Public archive images should retain the original instrument information. Your AAVSO observer code identifies your submission; it does not replace the telescope or archive provenance.",
      ] },
      { id: "connect-and-submit", title: "2. Connect AAVSO and submit the report", paragraphs: [
        "Connect your AAVSO account in the workspace. From the completed reduction, choose Submit with AAVSO. Review the linked data-sharing terms before choosing to submit. Exoplanet World uses its online submission service for results from both Local and Server reductions.",
        "The service checks the connection and observing setup, uploads the report and supporting images, and looks for a matching AAVSO receipt. If the observing setup needs correction, use the original data metadata to resolve the mismatch before retrying. Follow any verification prompt shown in the submission dialog.",
      ] },
      { id: "follow-progress", title: "3. Follow the same submission attempt", paragraphs: [
        "Closing the progress popup leaves an active submission running. Use View submission progress on the result page to reopen the same attempt. If the workspace is checking a previous outcome, the button is labeled View AAVSO check.",
        "An unconfirmed outcome means the workspace does not yet have a matching receipt. Use Check AAVSO and inspect the existing record before authorizing another upload. A lost browser response is not, by itself, evidence that the report was rejected.",
      ] },
      { id: "confirm-the-record", title: "4. Confirm the record and keep your files", paragraphs: [
        "When the submission is confirmed, open View AAVSO record and check the planet, observer code, and observation date. Exoplanet World confirms the receipt by matching the downloaded AAVSO report to the report from the reduction.",
        "Search AAVSO by the observation date as well as your observer code. An archive sequence observed years ago is still listed under that observing date, even when you submit its reduction today.",
        "Keep the downloaded package and your analysis notes. The public gallery links submitted results to their AAVSO records. Submission makes the observation available through AAVSO; it is distinct from having the result reviewed or included in a research paper.",
      ] },
    ],
    sources: [{ title: "AAVSO Exoplanet Section", url: "https://www.aavso.org/exoplanet-section" },
      { title: "NASA Exoplanet Watch", url: "https://science.nasa.gov/citizen-science/exoplanet-watch/" }],
    next: "exoplanet-research-without-a-telescope",
  },
];

export function researchGuide(slug: string) {
  return researchGuides.find(guide => guide.slug === slug);
}
