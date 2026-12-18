export type ResearchGuide = {
  slug: string;
  title: string;
  description: string;
  published?: string;
  updated: string;
  sections: { id: string; title: string; paragraphs: string[]; examplePlot?: "wasp39" | "wasp10" }[];
  sources: { title: string; url: string }[];
  action?: { href: string; label: string };
  next: string;
};

export const researchGuides: ResearchGuide[] = [
  {
    slug: "exoplanet-research-without-a-telescope",
    title: "Exoplanet research without a telescope",
    description: "Start an independent astronomy project from home. Choose one night of public telescope images and measure how much the star dims during a transit.",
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
    updated: "2026-11-17",
    action: { href: "/contact#educators", label: "Ask about a school or club project" },
    sections: [
      { id: "read-the-curve", examplePlot: "wasp39", title: "Estimate the transit depth", paragraphs: [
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
  {
    slug: "astronomy-science-fair-project",
    title: "Astronomy science fair project: measure an exoplanet transit",
    description: "A high school astronomy science fair project from home: measure an exoplanet’s transit depth in public telescope images and compare it with the published value.",
    published: "2026-11-26",
    updated: "2026-12-01",
    sections: [
      { id: "question", title: "Question and hypothesis", paragraphs: [
        "During a transit a planet crosses its star and the star dims by a fixed fraction, the transit depth. A hot Jupiter dims its star by about 1%. You measure that depth from one night of public telescope images.",
        "Two questions fit one or two nights of data. Does my measured depth agree with the published depth for this planet? Does the depth change when I swap one comparison star on the same night? Write the hypothesis first: “my depth agrees with the published depth within my uncertainty.”",
      ] },
      { id: "data-and-method", title: "Data and method", paragraphs: [
        "Sign in to Exoplanet World with an AAVSO account. In New reduction, request a dataset from NASA Exoplanet Watch or import a night from the public archive. Choose a night with images before, during and after the predicted transit.",
        "Play the frames and exclude those with clouds or satellite trails, noting the reason for each. Confirm the target star, then pick comparison stars that are unsaturated and stay in the image all night. Run EXOTIC, the NASA Exoplanet Watch analysis software. It measures each star in each frame and fits a transit model.",
        "For the comparison-star question, run the same night twice and change one comparison star. Keep every other setting identical.",
      ] },
      { id: "result", examplePlot: "wasp39", title: "Compare your transit depth with a published value", paragraphs: [
        "The legend gives the fitted planet-to-star area ratio for WASP-39 b. Multiply 0.0249 ± 0.0015 by 100 to get a transit depth of 2.49% with an uncertainty of 0.15 percentage points. Use the fitted value for this comparison. The deepest part of the red curve also depends on how bright the star is near its center.",
        "Table 4 of the discovery paper by Faedi and colleagues gives 2.11% (+0.03/−0.04 percentage points) for the same area ratio. Our night comes out 0.38 percentage points deeper. Combining the independent uncertainties in the direction of the difference gives √(0.15² + 0.03²) ≈ 0.15 percentage points. The gap is about 2.5 times that uncertainty. Would a second observing night give the same result?",
      ] },
      { id: "board", title: "Display board", paragraphs: [
        "Show the question and hypothesis, one telescope image with the target and comparison stars marked, the light curve with residuals, and a table of measured and published values with uncertainties.",
        "List the telescope, observing date, filter and data source, and the frames you excluded with reasons. Credit the observatory and EXOTIC, and state that you analyzed archive images. Check your fair’s rules on existing data before you start.",
      ] },
      { id: "limits", title: "Limits", paragraphs: [
        "The planet is already known; the project measures it. One night gives one depth and one mid-transit time.",
        "Three things bias the depth: clouds during the transit, a neighboring star inside the measurement aperture, and a night that misses the start or end of the transit. Report which applied to your night.",
      ] },
    ],
    sources: [
      { title: "Faedi et al. (2011), WASP-39 b discovery paper, Table 4", url: "https://doi.org/10.1051/0004-6361/201116671" },
      { title: "NASA Exoplanet Watch: how to contribute", url: "https://science.nasa.gov/citizen-science/exoplanet-watch/how-to-contribute/" },
      { title: "NASA: what is a transit?", url: "https://science.nasa.gov/exoplanets/whats-a-transit/" },
      { title: "NASA Exoplanet Archive", url: "https://exoplanetarchive.ipac.caltech.edu/" },
      { title: "EXOTIC: EXOplanet Transit Interpretation Code", url: "https://github.com/rzellem/EXOTIC" },
    ],
    next: "how-to-detect-an-exoplanet-at-home",
  },
  {
    slug: "astronomy-project-ideas",
    title: "Astronomy project ideas you can do from home with real data",
    description: "Five astronomy passion project ideas using free public data: exoplanet transits, transit timing, variable stars, Zooniverse and robotic telescopes.",
    published: "2026-11-26",
    updated: "2026-11-26",
    action: { href: "/gallery", label: "See submitted light curves" },
    sections: [
      { id: "transit", title: "1. Measure an exoplanet transit", paragraphs: [
        "Sign in to Exoplanet World with an AAVSO account, import one night of public telescope images, choose the target and comparison stars, and run EXOTIC in your browser or on our server. You get a light curve with a measured transit depth and mid-transit time, and you submit it to AAVSO, where NASA Exoplanet Watch uses it. No telescope is needed.",
      ] },
      { id: "timing", title: "2. Track a planet’s transit timing", paragraphs: [
        "Measure three or more transits of one planet. Subtract the predicted mid-transit time from each measured one and plot the differences against date. A trend larger than your uncertainties means the published orbital period needs updating. The research paper guide covers this project.",
      ] },
      { id: "variable-stars", title: "3. Follow a variable star with AAVSO", paragraphs: [
        "AAVSO collects brightness measurements of variable stars from observers worldwide and offers them for download. Estimate a bright variable’s magnitude by eye or with binoculars using an AAVSO comparison chart, or download the data for one star and measure its period.",
      ] },
      { id: "zooniverse", title: "4. Classify data in a Zooniverse project", paragraphs: [
        "Zooniverse hosts research projects where volunteers inspect data in a web browser. In Planet Hunters TESS, volunteers mark transit-like dips in light curves from NASA’s TESS mission. Record how many light curves you classified, how the research team uses the classifications, and one case you found ambiguous.",
      ] },
      { id: "microobservatory", title: "5. Request images from MicroObservatory", paragraphs: [
        "MicroObservatory is a network of robotic telescopes run by the Center for Astrophysics | Harvard & Smithsonian. On its Observing With NASA page you request images of the Moon, nebulae and galaxies and process them with its tools. Compare two exposure times or two filters on one object.",
      ] },
      { id: "choosing", title: "Choosing one", paragraphs: [
        "Ideas 1 to 3 produce a number with an uncertainty. Idea 4 teaches a research team’s method. Idea 5 produces images you processed yourself.",
        "Keep a log of the data source, the dates and each decision. Name the observatory or project that supplied the data. For a school or club group project, use the contact page.",
      ] },
    ],
    sources: [
      { title: "NASA Exoplanet Watch", url: "https://science.nasa.gov/citizen-science/exoplanet-watch/" },
      { title: "AAVSO", url: "https://www.aavso.org/" },
      { title: "Zooniverse projects", url: "https://www.zooniverse.org/projects" },
      { title: "Planet Hunters TESS", url: "https://www.zooniverse.org/projects/nora-dot-eisner/planet-hunters-tess" },
      { title: "MicroObservatory: Observing With NASA", url: "https://mo-www.cfa.harvard.edu/OWN/" },
    ],
    next: "astronomy-science-fair-project",
  },
  {
    slug: "how-to-detect-an-exoplanet-at-home",
    title: "How to detect an exoplanet at home with the transit method",
    description: "How the transit method works, and how to detect a known planet’s transit at home by measuring a star’s brightness in public telescope images.",
    published: "2026-11-26",
    updated: "2026-12-03",
    sections: [
      { id: "transit-method", title: "Read the dip in a transit light curve", paragraphs: [
        "A transiting planet passes between its star and us once per orbit and blocks part of the star’s light for a few hours. The fraction blocked equals the planet’s disk area divided by the star’s. A Jupiter-size planet crossing a Sun-size star blocks 1%. An Earth-size planet blocks 0.008%.",
        "Kepler and TESS found most known exoplanets this way: they monitor many stars at once and flag dips that repeat at a fixed period.",
      ] },
      { id: "at-home", title: "What you detect at home", paragraphs: [
        "You detect the transit of a known planet. A 1% dip is within reach of a small telescope, and of the public telescope images you analyze here without owning one.",
        "Confirming a new planet takes repeated dips, tests that exclude eclipsing binary stars, and follow-up by other telescopes.",
      ] },
      { id: "measure", title: "Measure a transit from public images", paragraphs: [
        "Sign in to Exoplanet World with an AAVSO account and open New reduction. Request a dataset from NASA Exoplanet Watch or import a night from the public archive. The data guide lists each source.",
        "A night is a few hundred images of one star field. EXOTIC measures the target star in each image and divides by comparison stars in the same image. That ratio helps correct for changes in transparency shared by the stars.",
        "Review the frames, confirm the target and comparison stars, and run EXOTIC. It fits a transit model and reports the depth and mid-transit time with uncertainties.",
      ] },
      { id: "wasp-10-b", examplePlot: "wasp10", title: "Measure the dip in WASP-10 b’s light curve", paragraphs: [
        "Start at the left of the upper plot. Before the transit, the relative brightness is 1.000. Follow the red fit to the middle of the dip, where it reaches about 0.967. Subtracting 0.967 from 1.000 gives 0.033. At mid-transit the star appeared about 3.3% dimmer.",
        "The lower panel shows how far each measurement falls above or below the fit. The scatter is 0.26%, much smaller than the dip. Look at both panels when you check your own transit.",
      ] },
      { id: "check", title: "Check the dip", paragraphs: [
        "A sound detection has flat brightness before and after the dip, a dip centered near the predicted time, and comparison stars that stay constant.",
        "The residuals, the points minus the model, scatter evenly around zero. A slope or wave in them means something besides the transit changed the brightness. Compare your curve with the submitted light curves in the gallery.",
      ] },
    ],
    sources: [
      { title: "AAVSO record 20134: WASP-10 b", url: "https://apps.aavso.org/exosite/g/20134/" },
      { title: "NASA: what is a transit?", url: "https://science.nasa.gov/exoplanets/whats-a-transit/" },
      { title: "NASA: how we find and characterize exoplanets", url: "https://science.nasa.gov/exoplanets/how-we-find-and-characterize/" },
      { title: "NASA Exoplanet Watch", url: "https://science.nasa.gov/citizen-science/exoplanet-watch/" },
    ],
    next: "exoplanet-transit-data-sources",
  },
  {
    slug: "plate-solving-online",
    title: "Plate solving online: what it is and free ways to solve an image",
    description: "What plate solving does, how to plate solve an image online for free with Astrometry.net, and how Exoplanet World solves each observation’s reference frame.",
    published: "2026-11-26",
    updated: "2026-11-26",
    sections: [
      { id: "what-it-is", title: "What plate solving does", paragraphs: [
        "Plate solving finds which part of the sky an image covers. The solver detects the stars, matches their pattern to a star catalog, and returns the sky coordinates of every pixel plus the image scale and rotation.",
        "The solution is a World Coordinate System (WCS), stored in the FITS header. Software uses it to mark a named star on the image.",
      ] },
      { id: "any-image", title: "Solve a single image", paragraphs: [
        "nova.astrometry.net solves one image for free in the browser. Upload the image and it returns coordinates, an annotated image and a WCS file, with no pointing information needed.",
        "ASTAP is a free desktop solver. Install it with a star database to solve images offline or in bulk.",
      ] },
      { id: "in-exoplanet-world", title: "Plate solving in Exoplanet World", paragraphs: [
        "Exoplanet World plate solves the reference frame of every observation. Sign in with an AAVSO account and open a night of FITS images from the public archive or a ZIP. The solve starts when you open Select stars and the full planet name is entered.",
        "Automatic mode matches the detected stars to Gaia catalog positions first, then runs ASTAP, then Astrometry.net. The Plate solver list selects one solver directly; Stop and Plate solve again control the run. Add an Astrometry.net API key in Settings to use your own account for the online fallback. The solver leaves your FITS files unchanged.",
      ] },
      { id: "what-you-get", title: "What the solution gives you", paragraphs: [
        "The workspace looks up the planet’s host star and marks it on the image, marks catalog comparison stars, and suggests which to use. Coordinates read from the FITS header alone are labeled Target not verified until a solve succeeds.",
        "Compare the marked target with the finder chart before starting EXOTIC. After a failed solve, choose another solver or click the target yourself.",
      ] },
    ],
    sources: [
      { title: "Astrometry.net online solver", url: "https://nova.astrometry.net/" },
      { title: "Astrometry.net project", url: "https://astrometry.net/" },
      { title: "ASTAP", url: "https://www.hnsky.org/astap.htm" },
    ],
    next: "fits-file-viewer-online",
  },
  {
    slug: "fits-file-viewer-online",
    title: "How to view FITS files: online and desktop FITS viewers",
    description: "What a FITS file is, free FITS viewers (SAOImage DS9, JS9, Siril, AstroImageJ), and the frame viewer Exoplanet World uses to review a night of images.",
    published: "2026-11-26",
    updated: "2026-11-26",
    sections: [
      { id: "what-is-fits", title: "What a FITS file is", paragraphs: [
        "FITS (Flexible Image Transport System) is the standard format for astronomical images. A file holds the camera’s pixel values and a header of keywords: exposure time, observing date, filter, telescope.",
        "Pixel values span a far wider range than a photo and most pixels are dark sky, so a FITS viewer lets you set the stretch, the mapping from pixel value to screen brightness.",
      ] },
      { id: "viewers", title: "Viewers for a single FITS file", paragraphs: [
        "SAOImage DS9 is the standard free desktop viewer: it opens FITS images, shows the header and offers several stretches and color maps. JS9 is its browser counterpart.",
        "Siril opens FITS images and sequences for astrophotography processing. AstroImageJ opens sequences and measures star brightness, including exoplanet transits.",
      ] },
      { id: "in-exoplanet-world", title: "The frame viewer in Exoplanet World", paragraphs: [
        "Exoplanet World opens a whole night of FITS frames. Sign in with an AAVSO account, then import a night from the public archive or upload a ZIP of FITS images.",
        "The viewer has Auto, Full range and Manual display levels; linear, square-root, log and asinh scales; and Invert. A histogram shows the pixel values with sliders for the black and white cutoffs. The pointer reads out pixel position and value, and the image zooms to 8×.",
        "A slider steps through the night frame by frame. Play runs the frames as a movie at normal or fast speed, which shows clouds, satellite trails and drifting stars.",
      ] },
      { id: "excluding", title: "Excluding frames", paragraphs: [
        "Automatic checks flag suspect frames. Exclude one frame, exclude all flagged frames, or restore all. EXOTIC skips excluded frames, and you can restore them later.",
        "Note the reason for each exclusion and keep frames before and after the transit. The EXOTIC guide covers the steps after frame review.",
      ] },
    ],
    sources: [
      { title: "NASA FITS Support Office", url: "https://fits.gsfc.nasa.gov/" },
      { title: "SAOImage DS9", url: "https://ds9.si.edu/" },
      { title: "JS9", url: "https://github.com/ericmandel/js9" },
      { title: "Siril", url: "https://siril.org/" },
      { title: "AstroImageJ", url: "https://www.astro.louisville.edu/software/astroimagej/" },
    ],
    next: "plate-solving-online",
  },
  {
    slug: "exoplanet-transit-data-sources",
    title: "Exoplanet Watch data checkout and other public transit data",
    description: "Where to get telescope images of exoplanet transits: NASA Exoplanet Watch data checkout, MicroObservatory, the Liverpool Telescope, Las Cumbres Observatory, ESO's SPECULOOS-South telescopes and NOIRLab's Chilean telescopes.",
    published: "2026-11-26",
    updated: "2026-12-18",
    sections: [
      { id: "exoplanet-watch", title: "NASA Exoplanet Watch data checkout", paragraphs: [
        "NASA Exoplanet Watch gives telescope images to participants without a telescope. Request a dataset on its data checkout page; NASA assigns the dataset and sends a ZIP.",
        "In Exoplanet World, New reduction → Request from NASA opens the checkout page in a new tab. Upload the ZIP with I have a ZIP or report.",
      ] },
      { id: "microobservatory", title: "MicroObservatory image directory", paragraphs: [
        "MicroObservatory is a network of robotic telescopes run by the Center for Astrophysics | Harvard & Smithsonian. Its public image directory lists recent exoplanet images as FITS files and keeps them for about four weeks.",
        "Browse public archive lists that directory by observing night. Each row is one target, telescope, night, exposure and filter, with its count of matching dark frames. Search by target or telescope and filter by night.",
      ] },
      { id: "liverpool", title: "Liverpool Telescope archive", paragraphs: [
        "The Liverpool Telescope is a 2-metre robotic telescope on La Palma, operated by Liverpool John Moores University, with a public archive search.",
        "The Liverpool Telescope tab lists public calibrated images from the IO:O and RISE cameras. Browse the saved list, or use Search by night with a planet or host-star name and a date. Sequences need at least five frames to appear.",
      ] },
      { id: "lco", title: "Las Cumbres Observatory archive", paragraphs: [
        "Las Cumbres Observatory (LCO) runs a global network of robotic telescopes and publishes observations in its science archive after a proprietary period.",
        "The Las Cumbres Observatory tab searches public, pipeline-calibrated images by planet or host-star name, with optional first and last nights. For a result marked incomplete, choose Load full sequence, then Import.",
      ] },
      { id: "eso", title: "ESO SPECULOOS-South archive", paragraphs: [
        "SPECULOOS-South is four robotic 1-metre telescopes at ESO's Paranal Observatory in Chile. The ESO Science Archive publishes their images, including transits of known planets observed in ESO programmes.",
        "The ESO SPECULOOS tab lists public sequences of known planet hosts and TESS candidates, best predicted transit coverage first. The archive serves raw images, so each import also brings bias, dark and flat frames from the same telescope and night, applied before EXOTIC. A night without them, or taken through the I+z filter, cannot be imported yet; its row says why.",
      ] },
      { id: "noirlab", title: "NOIRLab Astro Data Archive", paragraphs: [
        "NSF NOIRLab's archive holds public images from the CTIO 0.9-metre and 1.0-metre telescopes at Cerro Tololo and the 4.1-metre SOAR telescope at Cerro Pachón in Chile, including many transits of southern planets.",
        "The NOIRLab tab lists sequences of known planet hosts and TESS candidates south of +40° declination, best predicted transit coverage first. Each import brings the same night's bias and flat frames, applied before EXOTIC. A few archived files are damaged in NOIRLab's own copy; those frames are left out and listed in the observing notes, and a night with more than one in ten damaged is refused.",
      ] },
      { id: "choose-a-night", title: "Choose a night", paragraphs: [
        "Sign in with an AAVSO account to use the archive tabs. Each row shows the frame count, the exposure time and whether the frames cover the predicted transit. Import copies the original FITS files into your workspace.",
        "The list reports timing, not weather. Frame review shows whether the sky was clear; if it was cloudy, import another night. Credit the observatory that took the images. The EXOTIC guide continues from the imported night.",
      ] },
    ],
    sources: [
      { title: "NASA Exoplanet Watch data checkout", url: "https://epw.ipac.caltech.edu/checkout/" },
      { title: "NASA Exoplanet Watch: how to contribute", url: "https://science.nasa.gov/citizen-science/exoplanet-watch/how-to-contribute/" },
      { title: "MicroObservatory image directory", url: "https://waps.cfa.harvard.edu/microobservatory/MOImageDirectory/ImageDirectory.php" },
      { title: "Liverpool Telescope archive search", url: "https://telescope.ljmu.ac.uk/cgi-bin/lt_search" },
      { title: "Las Cumbres Observatory science archive", url: "https://archive.lco.global/" },
      { title: "ESO Science Archive", url: "https://archive.eso.org/" },
      { title: "NSF NOIRLab Astro Data Archive", url: "https://astroarchive.noirlab.edu/" },
    ],
    next: "exotic-in-your-browser",
  },
];

export function researchGuide(slug: string) {
  return researchGuides.find(guide => guide.slug === slug);
}
