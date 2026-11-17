export type ResearchGuide = {
  slug: string;
  title: string;
  description: string;
  category: string;
  published?: string;
  updated: string;
  sections: { id: string; title: string; paragraphs: string[] }[];
  sources: { title: string; url: string }[];
  examplePlot?: boolean;
  action?: { href: string; label: string };
  next: string;
};

export const researchGuides: ResearchGuide[] = [
  {
    slug: "exoplanet-research-without-a-telescope",
    title: "Exoplanet research without a telescope",
    description: "Start an independent astronomy project from home. Choose one night of public telescope images and measure how much the star dims during a transit.",
    category: "Independent students",
    published: "2026-10-24",
    updated: "2026-11-17",
    sections: [
      { id: "what-you-measure", title: "What you can measure", paragraphs: [
        "During a transit, a planet passes in front of its host star and blocks a small fraction of its light. A series of images lets you measure the star’s brightness over time. Plotting those measurements produces a light curve.",
        "You can work with observations from public telescope archives without collecting images yourself. Exoplanet World provides a workspace for reviewing those images, running EXOTIC, and preparing a report for AAVSO. A useful first project is to analyze a known transiting planet and explain the quality and limitations of your measurement.",
      ] },
      { id: "choose-data", title: "Choose your first observing sequence", paragraphs: [
        "Open the research workspace and sign in with your AAVSO account. From New reduction, open the public archive or choose a ZIP of original observations you already have. MicroObservatory provides recent observing nights; LCO data can also be used where that archive is available in your workspace.",
        "Choose one sequence for a known target. When possible, use a night that includes measurements before, during, and after the predicted transit. Those surrounding measurements help distinguish the transit from changes in observing conditions.",
      ] },
      { id: "make-a-measurement", title: "Turn the images into a measurement", paragraphs: [
        "Review the frames, confirm the planet and observing settings, and locate the target star. Select suitable comparison stars so the analysis can account for changes shared across the field. The EXOTIC guide explains this workflow in more detail.",
        "The fitted curve is a model of the measurements. Review the individual points, their uncertainties, and the residuals rather than judging the result only by how smooth the model looks. Clouds, saturation, tracking problems, and neighboring stars can affect the measured brightness.",
      ] },
      { id: "document-your-work", title: "Make the project reproducible", paragraphs: [
        "Record the data source, observing date, telescope, filter, target, and choices you made while reviewing frames and stars. Keep the downloaded result package with your project notes. Explain why you excluded a frame or changed a comparison star.",
        "For a class or club, compare the choices made by different students on the same observing sequence. Compare how the choice of stars changes the measured depth.",
        "Submit your reviewed light curve to the AAVSO Exoplanet Database so other astronomers can use it.",
      ] },
    ],
    sources: [{ title: "NASA Exoplanet Watch", url: "https://science.nasa.gov/citizen-science/exoplanet-watch/" }],
    next: "exotic-in-your-browser",
  },
  {
    slug: "exoplanet-research-paper",
    title: "How to contribute to an exoplanet research paper",
    description: "High school students can contribute transit measurements to NASA Exoplanet Watch or use public observations to write their own astronomy paper.",
    category: "Student researchers",
    updated: "2026-11-17",
    sections: [
      { id: "contribute", title: "Contribute a light curve other astronomers can use", paragraphs: [
        "Astronomers planning a telescope visit need to know when a planet will cross its star. A transit measured tonight helps them check a prediction based on older observations.",
        "Choose a night from a telescope archive, fit the transit and review the uncertainties. Submit the light curve to AAVSO with your observer code. Keep the link to your public record. NASA Exoplanet Watch asks authors who use its data in a paper to include the observers and the people who processed those data as coauthors.",
      ] },
      { id: "own-paper", title: "Write a paper around your own question", paragraphs: [
        "For a timing project, choose one known planet and ask how closely its transits follow a published prediction. Use nights with measurements on both sides of the transit. Record the predicted midpoint, your fitted midpoint and its uncertainty for each night. Use the same time standard for every comparison.",
        "Plot the difference between the measured and predicted times against the date. Does the difference stay within the measurement uncertainties? Describe which nights give the clearest answer. Cite the source of the prediction and credit the original observers.",
      ] },
      { id: "example", title: "Read a published example", paragraphs: [
        "For WASP-77 A b, researchers combined observations from citizen scientists and professional astronomers to refine the planet’s orbit. Read NASA’s account of the study, then look at which data the authors combined. Use that comparison to decide what one more observing night could add to your project.",
      ] },
    ],
    sources: [
      { title: "WASP-77 A b research using citizen science data", url: "https://science.nasa.gov/get-involved/citizen-science/when-will-that-star-dim-amateur-planet-chasers-got-you/" },
      { title: "NASA Exoplanet Watch publications and authorship", url: "https://science.nasa.gov/citizen-science/exoplanet-watch/publications/" },
    ],
    next: "submit-an-exoplanet-light-curve-to-aavso",
  },
  {
    slug: "exotic-in-your-browser",
    title: "Run EXOTIC in your browser",
    description: "Work through your first exoplanet transit reduction in Exoplanet World: review frames, choose the target and comparison stars, run EXOTIC, and inspect the fit.",
    category: "Data analysis",
    published: "2026-10-24",
    updated: "2026-11-17",
    sections: [
      { id: "prepare-observations", title: "1. Open the original observations", paragraphs: [
        "Choose an observing sequence from the public archive, or select a ZIP containing your original observations. The workspace inspects the FITS files and identifies the observing settings and available calibration frames. Keep the original file so you can reconnect it if you need it again.",
        "Local execution runs the reduction on your computer. Keep its browser tab open and your computer awake during the calculation. Large sequences use browser storage as well as memory, so available disk space still matters. Server execution runs the reduction remotely. Online services are also used for AAVSO submission and may assist with plate solving.",
      ] },
      { id: "review-frames", title: "2. Review the frames and calibration", paragraphs: [
        "Look through the sequence for frames affected by clouds, poor tracking, trails, or a target that leaves the image. Review automatic warnings in context and record the reason for any exclusions. Keep enough useful data to describe the observing baseline and the transit.",
        "Use the calibrated preview when compatible calibration is available. Check the preview label to see whether you’re looking at raw or calibrated frames. LCO BANZAI images already include their archive calibration, which the reduction preserves rather than repeating those corrections.",
      ] },
      { id: "select-stars", title: "3. Confirm the target and comparison stars", paragraphs: [
        "Check that the selected reference frame, planet name, filter, and observing location match the original data. Plate solving relates image pixels to sky coordinates, helping the workspace locate the target. Verify the marked star against the reference image rather than relying on a plausible-looking light curve later.",
        "Choose comparison stars that are distinct, unsaturated, and usable throughout the sequence. Suggested stars are starting points for that review. A bright star that is saturated or blended with a neighbor may be a poor comparison, and a star near the edge may move out of the field as the telescope tracks.",
      ] },
      { id: "run-and-review", title: "4. Run EXOTIC and inspect the result", paragraphs: [
        "Start the reduction after reviewing the settings and star positions. EXOTIC measures the stars and fits the transit model. The workspace reports progress through preparation, registration, photometry, and fitting; these stages can take different amounts of time.",
        "Compare the model with the measurements and uncertainties. Look at the residuals for structure and at the corner plot for parameter uncertainty. Review unexpected scatter, implausible parameters, or missing baseline before submitting.",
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
    published: "2026-10-24",
    updated: "2026-11-17",
    sections: [
      { id: "review-the-result", title: "1. Review the completed reduction", paragraphs: [
        "Before submitting, inspect the light curve, its uncertainties, and the fit residuals. Check the observing coverage and any frame exclusions. Investigate an unexpected fit or a questionable target selection before treating the output as a finished observation.",
        "Confirm the target, observing date, original telescope and location, and filter. Public archive images should retain the original instrument information. Include your AAVSO observer code so researchers can credit your contribution.",
      ] },
      { id: "connect-and-submit", title: "2. Connect AAVSO and submit the report", paragraphs: [
        "Connect your AAVSO account in the workspace. From the completed reduction, choose Submit with AAVSO. Review the linked data-sharing terms before choosing to submit. Exoplanet World uses its online submission service for results from both Local and Server reductions.",
        "The service checks the connection and observing setup, uploads the report and supporting images, and looks for a matching AAVSO receipt. If the observing setup needs correction, use the original data metadata to resolve the mismatch before retrying. Follow any verification prompt shown in the submission dialog.",
      ] },
      { id: "follow-progress", title: "3. Follow the same submission attempt", paragraphs: [
        "Closing the progress popup leaves an active submission running. Use View submission progress on the result page to reopen the same attempt. If the workspace is checking a previous outcome, the button is labeled View AAVSO check.",
        "An unconfirmed outcome means the workspace does not yet have a matching receipt. Use Check AAVSO and inspect the existing record before authorizing another upload.",
      ] },
      { id: "confirm-the-record", title: "4. Confirm the record and keep your files", paragraphs: [
        "When the submission is confirmed, open View AAVSO record and check the planet, observer code, and observation date. Exoplanet World confirms the receipt by matching the downloaded AAVSO report to the report from the reduction.",
        "Search AAVSO by the observation date as well as your observer code. An archive sequence observed years ago is still listed under that observing date, even when you submit its reduction today.",
        "Keep the downloaded package and your analysis notes. The public gallery links submitted results to their AAVSO records. Use the public record as a reference in your project.",
      ] },
    ],
    sources: [{ title: "AAVSO Exoplanet Section", url: "https://www.aavso.org/exoplanet-section" },
      { title: "NASA Exoplanet Watch", url: "https://science.nasa.gov/citizen-science/exoplanet-watch/" }],
    next: "exoplanet-research-without-a-telescope",
  },
  {
    slug: "exoplanet-light-curve-classroom-activity",
    title: "Exoplanet light curve activity for high school astronomy",
    description: "Read a transit of WASP-39 b with your class or astronomy club. Use 558 measurements from one night to estimate how much starlight the planet blocked.",
    category: "Teachers and club leaders",
    updated: "2026-11-17",
    examplePlot: true,
    action: { href: "/contact#educators", label: "Ask about a school or club project" },
    sections: [
      { id: "read-the-curve", title: "Estimate the transit depth", paragraphs: [
        "Start with the upper panel of the plot. Each point is a brightness measurement. Find a stretch before or after the dip and estimate the usual brightness there. Then estimate the brightness near the bottom of the dip. Use several points for each estimate.",
        "Subtract the in-transit brightness from the out-of-transit brightness. Divide the difference by the out-of-transit brightness and multiply by 100. Report the percentage of starlight blocked during this observation.",
      ] },
      { id: "check-your-estimate", title: "Check your reading of the graph", paragraphs: [
        "Near phase zero, the red curve reaches about 0.97. Outside the transit it sits at 1.00. By eye, the dip is about 3%. The legend gives a different quantity: the fitted planet-to-star area ratio, 0.0249. The stellar disk varies in brightness from center to edge, so the deepest point need not equal that area ratio.",
      ] },
      { id: "check-the-fit", title: "Compare your estimate with a classmate’s", paragraphs: [
        "Mark the intervals you each used. How much does your answer change if you move one interval? Explain which points you would keep and why.",
        "The lower panel shows the residuals, the differences between the measurements and the fitted model. Find a stretch where several points fall on the same side of zero. Describe how that pattern affects your confidence in the depth estimate.",
      ] },
      { id: "research-question", title: "Extend the activity into a research project", paragraphs: [
        "How much does the choice of comparison star affect your result? Choose one observing sequence from the public archive. Reduce it twice with the same frames and settings, changing one comparison star. Record the depth and uncertainty for each fit.",
        "Turn in the two curves, your comparison-star choices and a paragraph explaining the difference. Both reductions use the same night of data. Identify one other observing night you could use to check your conclusion.",
      ] },
    ],
    sources: [{ title: "WASP-39 b observation 18957 at AAVSO", url: "https://apps.aavso.org/exosite/g/18957/" }],
    next: "exoplanet-research-without-a-telescope",
  },
  {
    slug: "high-school-astronomy-research-programs",
    title: "Astronomy research programs for high school students",
    description: "Compare two summer astrophysics programs with year-round options for students who want to analyze telescope observations from home.",
    category: "Student opportunities",
    updated: "2026-11-17",
    sections: [
      { id: "from-home", title: "Research you can start from home", paragraphs: [
        "NASA Exoplanet Watch accepts participants who want to analyze existing observations, including people without a telescope. Its participation guide explains how to get data and contribute a light curve.",
        "In Exoplanet World, you can choose public telescope images, select comparison stars and fit a transit in your browser. Start with one night for a known planet. Keep the plot, the source of the images and a short account of how you checked the fit.",
      ] },
      { id: "summer-programs", title: "Summer research with a cohort", paragraphs: [
        "At the Yale Summer Program in Astrophysics, rising high school seniors work in teams, write a research report and present it to Yale astronomy faculty. Check Yale’s application page for the current dates and eligibility rules.",
        "In the Summer Science Program’s astrophysics track, students observe near-Earth asteroids and use mathematics and programming to study their orbits. Check SSP’s physics and math prerequisites when planning your junior-year courses.",
      ] },
      { id: "choosing", title: "Before you apply", paragraphs: [
        "For a summer program, check the required grade at the time of application, the dates you must attend, travel costs and financial aid. If you need a project for a school deadline, ask your teacher what you need to submit. A plot with your methods and uncertainties can be a manageable first assignment.",
      ] },
    ],
    sources: [
      { title: "Yale Summer Program in Astrophysics application process", url: "https://yspa.yale.edu/application-process" },
      { title: "Yale student research projects", url: "https://yspa.yale.edu/post/research-projects" },
      { title: "Summer Science Program in Astrophysics", url: "https://ssp.org/astrophysics/" },
      { title: "NASA Exoplanet Watch participation guide", url: "https://science.nasa.gov/citizen-science/exoplanet-watch/how-to-contribute/" },
    ],
    next: "exoplanet-research-without-a-telescope",
  },
];

export function researchGuide(slug: string) {
  return researchGuides.find(guide => guide.slug === slug);
}
