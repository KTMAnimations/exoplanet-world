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
  {
    slug: "astronomy-science-fair-project",
    title: "Astronomy science fair project: measure an exoplanet transit",
    description: "A high school astronomy science fair project you can do from home: measure a known exoplanet’s transit in public telescope images and test a hypothesis.",
    category: "Science fair",
    published: "2026-11-26",
    updated: "2026-11-26",
    sections: [
      { id: "question", title: "Choose a question and a hypothesis", paragraphs: [
        "A science fair project needs a question you can answer with a measurement. During a transit, a known planet crosses its star and the star dims by a small, predictable amount. Public telescope images let you measure that dimming yourself.",
        "Two questions work with one or two nights of data. First: does the transit depth I measure agree with the published value for this planet? Second: does the measured depth change when I use different comparison stars on the same night? Write your hypothesis before you start, for example “my depth will agree with the published depth within my uncertainty.”",
      ] },
      { id: "data-and-method", title: "Data and method", paragraphs: [
        "Sign in to Exoplanet World with an AAVSO account. From New reduction, request a dataset from NASA Exoplanet Watch or browse the public archive, and choose one night for a known transiting planet. Prefer a night with images before, during and after the predicted transit.",
        "Review the frames and exclude ones spoiled by clouds or trails, writing down why. Confirm the target star and pick comparison stars that are not saturated and stay in the image all night. Run EXOTIC, the NASA Exoplanet Watch analysis software, to measure the stars and fit a transit model. The EXOTIC guide covers each step.",
        "For the comparison-star question, run the same night twice and change only one comparison star. Keep every other setting the same so the comparison is fair.",
      ] },
      { id: "result", title: "What the result looks like", paragraphs: [
        "The main result is a light curve: the star’s brightness plotted against time, with a dip during the transit and a fitted model drawn through the points. EXOTIC reports the transit depth, the mid-transit time and an uncertainty for each. A lower panel shows the residuals, the differences between the points and the model.",
        "Compare your depth with the published value from the NASA Exoplanet Archive. Say whether the two agree within your uncertainty, not whether they match exactly.",
      ] },
      { id: "board", title: "What to put on the board", paragraphs: [
        "Show the question and hypothesis, one telescope image with the target and comparison stars marked, the light curve with residuals, and a small table of measured and published values with uncertainties. List the telescope, observing date, filter and data source. Note which frames you excluded and why.",
        "Credit the observatory that took the images and the software you used. Say plainly that you analyzed archive images and did not take them yourself. Check your fair’s rules on using existing data before you begin.",
      ] },
      { id: "limits", title: "Limits to state", paragraphs: [
        "This project measures a planet that astronomers already know. It does not discover a new one. One night gives one measurement, so a single result cannot show that the planet has changed.",
        "Clouds, a nearby star blended with the target, or a night that misses the start or end of the transit can all shift the depth. Describe which of these affected your night. Judges can follow a result more easily when its weak points are named.",
      ] },
    ],
    sources: [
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
    description: "Five astronomy passion project ideas for students, using free public data: exoplanet transits, variable stars, Zooniverse and robotic telescopes.",
    category: "Project ideas",
    published: "2026-11-26",
    updated: "2026-11-26",
    action: { href: "/gallery", label: "See submitted light curves" },
    sections: [
      { id: "transit", title: "1. Measure an exoplanet transit", paragraphs: [
        "A transit is the small dip in a star’s brightness when a known planet crosses in front of it. NASA Exoplanet Watch gives participants telescope images to analyze, including people without a telescope, and explains how to contribute a light curve.",
        "Exoplanet World is one way to do that analysis. You sign in with an AAVSO account, choose a night of public images, pick comparison stars and run EXOTIC in your browser or on the server. The product is a light curve with a measured depth and mid-transit time that you can submit to AAVSO.",
      ] },
      { id: "timing", title: "2. Check a planet’s transit timing", paragraphs: [
        "Take the first idea further. Measure several transits of the same planet and compare each measured mid-transit time with the published prediction. Plot the difference against date and ask whether it stays within your uncertainties. The research paper guide describes this project in more detail.",
      ] },
      { id: "variable-stars", title: "3. Follow a variable star with AAVSO", paragraphs: [
        "Some stars change brightness over days or months. AAVSO collects brightness estimates of these stars from observers around the world and makes the measurements available to download. You can estimate a bright variable star’s brightness by eye or with binoculars using AAVSO comparison charts, or plot existing AAVSO data for one star and measure its period.",
      ] },
      { id: "zooniverse", title: "4. Classify data in a Zooniverse project", paragraphs: [
        "Zooniverse hosts research projects where volunteers inspect real data in a web browser. Planet Hunters TESS, for example, asks volunteers to look for transit-like dips in light curves from NASA’s TESS mission. Each project has a tutorial and a discussion board. For a passion project, record what you classified, what the research team does with the classifications and one case you found hard to decide.",
      ] },
      { id: "microobservatory", title: "5. Take your own images with MicroObservatory", paragraphs: [
        "MicroObservatory is a network of robotic telescopes run by the Center for Astrophysics | Harvard & Smithsonian. Its Observing With NASA page lets you request images of selected targets such as the Moon, nebulae and galaxies, and offers tools for processing them. A project could compare how exposure time or filter changes what you can see in one object.",
      ] },
      { id: "choosing", title: "Choosing between them", paragraphs: [
        "Pick the idea whose result you can explain to someone else. A transit or variable-star project gives you a number with an uncertainty. A Zooniverse project gives you experience with a research team’s method. An imaging project gives you pictures you processed yourself.",
        "Whichever you choose, keep a log of the data source, dates and each decision you made. Name the observatory or project that supplied the data. If you want a project for a school or club group, use the contact page to ask about one.",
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
    description: "How the transit method finds exoplanets, and how to detect a known planet’s transit at home by measuring a star’s brightness in public telescope images.",
    category: "Transit method",
    published: "2026-11-26",
    updated: "2026-11-26",
    sections: [
      { id: "transit-method", title: "How the transit method works", paragraphs: [
        "Some planets orbit so that they pass between their star and us once per orbit. Each pass is called a transit. The planet blocks a small part of the star’s light, so the star looks slightly dimmer for a few hours and then returns to normal.",
        "The fraction of light blocked is roughly the planet’s area divided by the star’s area. A planet the size of Jupiter crossing a star the size of the Sun blocks about 1% of the light. An Earth-size planet blocks about a hundredth of that, which is why small planets are found mostly from space.",
        "Most known exoplanets were found this way. Space telescopes such as Kepler and TESS watch many stars at once and look for dips that repeat on a regular schedule.",
      ] },
      { id: "at-home", title: "What you can do at home", paragraphs: [
        "Finding a new planet takes repeated dips, checks that rule out other causes such as a pair of eclipsing stars, and follow-up observations by other telescopes. That is not what this guide covers.",
        "What you can do is detect the transit of a planet that is already known. Small telescopes can record the dip of a large planet around a bright star. If you have no telescope, you can use images that a public telescope already took on a night when a transit was predicted.",
      ] },
      { id: "measure", title: "Measure a known transit from public images", paragraphs: [
        "Sign in to Exoplanet World with an AAVSO account and open New reduction. Request a dataset from NASA Exoplanet Watch or browse the public archive, then choose one night for one planet. The data guide lists the sources and their limits.",
        "The night is a series of images of the same star field. The software measures the brightness of the target star in each image and divides it by the brightness of comparison stars in the same image. Clouds and haze dim every star together, so the ratio removes most of that change and leaves the transit.",
        "You review the frames, confirm the target and comparison stars, and run EXOTIC. It fits a transit model to the measurements and reports the depth and the mid-transit time with uncertainties.",
      ] },
      { id: "check", title: "Check that the dip is real", paragraphs: [
        "Look for flat brightness before and after the dip. Without that baseline it is hard to say how deep the transit is. Check that the dip falls near the predicted time and that the comparison stars stay steady.",
        "Look at the residuals, the differences between the points and the model. A pattern in the residuals means something other than the transit changed the brightness. The gallery shows submitted light curves you can compare with your own.",
      ] },
    ],
    sources: [
      { title: "NASA: what is a transit?", url: "https://science.nasa.gov/exoplanets/whats-a-transit/" },
      { title: "NASA: how we find and characterize exoplanets", url: "https://science.nasa.gov/exoplanets/how-we-find-and-characterize/" },
      { title: "NASA Exoplanet Watch", url: "https://science.nasa.gov/citizen-science/exoplanet-watch/" },
    ],
    next: "exoplanet-transit-data-sources",
  },
  {
    slug: "plate-solving-online",
    title: "Plate solving online: what it is and free ways to solve an image",
    description: "What plate solving does, where to plate solve an image online for free with Astrometry.net, and how Exoplanet World solves an observation’s reference frame.",
    category: "Image tools",
    published: "2026-11-26",
    updated: "2026-11-26",
    sections: [
      { id: "what-it-is", title: "What plate solving does", paragraphs: [
        "A telescope image is a grid of pixels. Plate solving works out which part of the sky that grid covers. A solver finds the stars in the image, matches their pattern against a star catalog, and returns the sky coordinates of every pixel, along with the image scale and rotation.",
        "The result is stored as a World Coordinate System, or WCS, usually in the FITS header. With it, software can mark a named star on the image or point a telescope more accurately.",
      ] },
      { id: "any-image", title: "Solve any image online", paragraphs: [
        "To plate solve one image of your own, use nova.astrometry.net. It is a free web service from the Astrometry.net project. You upload an image, wait for the solve, and get back the coordinates, an annotated image and a WCS file. It needs no pointing information, though a hint can speed it up.",
        "ASTAP is a free desktop program that plate solves on your own computer after you download a star database. It suits people who solve many images or work offline.",
        "Exoplanet World is not a general plate-solving tool. You cannot upload a single image here to have it solved.",
      ] },
      { id: "in-exoplanet-world", title: "Plate solving inside an observation", paragraphs: [
        "In Exoplanet World, plate solving is one step of a transit reduction. It is available after you sign in with an AAVSO account and open an observation, which is a night of FITS images from the public archive or from a ZIP.",
        "The workspace solves one image, the reference frame. It starts automatically when you open Select stars, once the full planet name is entered. Automatic mode first tries to match the detected stars against Gaia catalog positions, then ASTAP, then Astrometry.net. You can also choose a solver from the Plate solver list, stop a solve, or choose Plate solve again.",
        "The online Astrometry.net service is used only as a fallback, and you can add your own Astrometry.net API key in Settings for it. Your original FITS files are not changed by the solver.",
      ] },
      { id: "what-you-get", title: "What the solution is used for", paragraphs: [
        "Once the frame is solved, the workspace looks up the planet’s host star and marks it on the image. It also marks catalog comparison stars and can suggest which to use. Pointing coordinates from the FITS header alone are labeled as unverified until a solve succeeds.",
        "Check the marked target against the finder chart yourself. If the solve fails, try another solver or select the target by hand. A wrong target gives a light curve with no transit in it, however good the fit looks.",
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
    description: "What a FITS file is, free FITS viewers such as SAOImage DS9, JS9, Siril and AstroImageJ, and how frames are reviewed in Exoplanet World.",
    category: "Image tools",
    published: "2026-11-26",
    updated: "2026-11-26",
    sections: [
      { id: "what-is-fits", title: "What a FITS file is", paragraphs: [
        "FITS stands for Flexible Image Transport System. It is the standard file format for astronomical images. A FITS file holds the pixel values recorded by the camera and a header, a list of keywords giving details such as the exposure time, observing date, filter and telescope.",
        "The pixel values cover a much wider range than a phone photo, and most of the image is dark sky. Ordinary image programs usually cannot open FITS files. A FITS viewer lets you choose how pixel values map to screen brightness, which is called the stretch.",
      ] },
      { id: "viewers", title: "Free viewers for any FITS file", paragraphs: [
        "SAOImage DS9 is a free desktop viewer used widely in astronomy. It opens FITS images, shows the header and offers several stretches and color maps. JS9 is a related viewer that runs in a web browser.",
        "Siril is free software for processing astrophotography and opens FITS images and sequences. AstroImageJ is free software for viewing image sequences and measuring star brightness, and is often used for exoplanet transits.",
        "Use one of these to open a single FITS file from your computer. Exoplanet World does not open one-off FITS files.",
      ] },
      { id: "in-exoplanet-world", title: "Reviewing frames in Exoplanet World", paragraphs: [
        "Exoplanet World shows FITS frames as part of a transit reduction. After signing in with an AAVSO account, you import a night from the public archive or open a ZIP containing a night of FITS images. The upload step accepts a ZIP or an EXOTIC report, not a single FITS file.",
        "The frame viewer has Auto, Full range and Manual display levels, a choice of linear, square-root, log or asinh scale, and an Invert button. A histogram shows the pixel values, with sliders for the black and white cutoffs. Moving the pointer over the image shows the pixel position and value, and you can zoom in.",
        "A slider steps through the night one frame at a time. Play runs the frames as a movie at normal or fast speed, which makes clouds, trails and drifting stars easy to spot.",
      ] },
      { id: "excluding", title: "Excluding frames", paragraphs: [
        "Automatic checks flag frames that may have problems. You decide what to do with them. You can exclude a single frame, exclude all flagged frames at once, or restore everything. Excluded frames are left out of the measurement and can be restored.",
        "Record why you excluded each group of frames. Keep enough frames before and after the transit to show the star’s normal brightness. The EXOTIC guide covers the steps that follow frame review.",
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
    description: "Where to get telescope images of exoplanet transits: NASA Exoplanet Watch data checkout, MicroObservatory, Las Cumbres Observatory and Liverpool Telescope.",
    category: "Find data",
    published: "2026-11-26",
    updated: "2026-11-26",
    sections: [
      { id: "exoplanet-watch", title: "NASA Exoplanet Watch data checkout", paragraphs: [
        "NASA Exoplanet Watch provides telescope images to participants who do not have a telescope. You request a dataset on its data checkout page and follow the instructions there. NASA chooses which dataset you receive.",
        "In Exoplanet World, New reduction starts with Request from NASA, which opens that checkout page in a new tab. When you have the ZIP, return and choose I have a ZIP or report to open it.",
      ] },
      { id: "microobservatory", title: "MicroObservatory image directory", paragraphs: [
        "MicroObservatory is a network of robotic telescopes run by the Center for Astrophysics | Harvard & Smithsonian. Its public image directory lists recent exoplanet images as FITS files. Images stay in the directory for a limited time, so it covers recent nights only.",
        "In Exoplanet World, Browse public archive opens this directory as a list of observing nights. Each row groups the frames of one target from one telescope and night with the same exposure and filter, and shows how many matching dark frames exist. You can search by target or telescope and filter by night.",
      ] },
      { id: "lco", title: "Las Cumbres Observatory archive", paragraphs: [
        "Las Cumbres Observatory, or LCO, runs a global network of robotic telescopes. Its science archive makes observations public after a proprietary period. Anyone can search and download public data from the archive website.",
        "The Las Cumbres Observatory tab in the archive browser searches by planet or host-star name, with optional first and last nights. It offers only public images already calibrated by LCO’s pipeline. If a result is marked incomplete, choose Load full sequence before importing.",
      ] },
      { id: "liverpool", title: "Liverpool Telescope archive", paragraphs: [
        "The Liverpool Telescope is a 2-metre robotic telescope on La Palma, operated by Liverpool John Moores University. Its data archive has a public search page.",
        "The Liverpool Telescope tab lists public calibrated images from two of its cameras, IO:O and RISE. You can browse the saved list or use Search by night with a planet or host-star name and a date. Sequences shorter than five frames are hidden. A night with too many frames to check cannot be imported here; open the source archive for it.",
      ] },
      { id: "choose-a-night", title: "Choose a night", paragraphs: [
        "All three archive tabs need you to be signed in with an AAVSO account. Rows show the frame count and exposure time, and a note about transit timing when it can be worked out. Import copies the original FITS files into your workspace.",
        "A listed night is not a checked night. The list does not tell you whether the sky was clear or whether the whole transit was recorded. Every import still goes through frame review and star selection. If the first night is cloudy, try another one.",
        "Credit the observatory that took the images in anything you write. The EXOTIC guide continues from the imported night.",
      ] },
    ],
    sources: [
      { title: "NASA Exoplanet Watch data checkout", url: "https://epw.ipac.caltech.edu/checkout/" },
      { title: "NASA Exoplanet Watch: how to contribute", url: "https://science.nasa.gov/citizen-science/exoplanet-watch/how-to-contribute/" },
      { title: "MicroObservatory image directory", url: "https://waps.cfa.harvard.edu/microobservatory/MOImageDirectory/ImageDirectory.php" },
      { title: "Las Cumbres Observatory science archive", url: "https://archive.lco.global/" },
      { title: "Liverpool Telescope archive search", url: "https://telescope.ljmu.ac.uk/cgi-bin/lt_search" },
    ],
    next: "exotic-in-your-browser",
  },
];

export function researchGuide(slug: string) {
  return researchGuides.find(guide => guide.slug === slug);
}
