# LCO public imports

Open **New reduction → Access public archive directly → Las Cumbres Observatory**.
Search by planet/host-star name and optionally by the first/last observing night.
Only anonymous, publicly released BANZAI level-91 imaging data are offered. LCO
accounts, proprietary observations, telescope booking, spectra and raw calibration
reduction are outside this importer.

Metadata comes from the [LCO archive API](https://archive-api.lco.global/frames/).
The worker searches bounded pages, matches the exact normalized target, and groups
frames by observing night, site, telescope, camera, filter, request and nominal
exposure. Measured shutter-time jitter is kept together; original per-frame exposure
values remain unchanged. Date filters use LCO's DAY_OBS, with a wider UTC API window
so a night is not cut at UTC midnight. Estimated API counts are not trusted for
pagination. An incomplete oldest night is not importable. **Load full sequence**
on an incomplete result searches its observing night, LCO request, camera, filter,
site and telescope directly. Multi-camera requests are loaded one camera at a time.
Import becomes available once all matching frames are listed. This loads metadata;
FITS downloads still begin only after Import. Scoped searches stay pinned through
personal flags, duplicate confirmation and the import's completeness check.
Listings are cached for five minutes with a bounded cache of twelve searches.

An import refreshes the request's public metadata in pages, verifies the complete
selected frame set, and downloads only server-selected LCO S3 URLs without redirects.
FITS headers must agree with the requested target, site, telescope, instrument,
filter, timestamp and exposure. Missing bias/flat provenance is rejected. No frames
are silently skipped. The original compressed multi-extension files, including
science, mask, uncertainties and source tables, remain in the private ZIP; a
provenance manifest records frame/request/proposal identifiers and checksums without
expiring signed download URLs. Cancellation/failure never publishes a partial ZIP.

Shared FITS inspection now includes .fits.fz. The image limit is 4096² pixels
(16.8 million), allowing full-frame Sinistro images; larger camera modes must be
prepared externally. BANZAI's L1IDBIAS/L1IDDARK/L1IDFLAT records are reported as
existing calibration. CCDProc does not repeat those corrections. Nonzero BPM pixels
become NaN only in derived review/reduction images; all other science values and
the original file remain intact. Time, WCS, binning and site coordinates come from
the science header. Documented LCO Sloan/PanSTARRS filter codes are mapped to EXOTIC
band names; unknown filters still require a reviewed standard band or measured
wavelength bounds.

Normal archive file-count/download/expansion limits remain enforced. A first-image
preflight estimates space for the original archive, extracted inputs and derived
review/reduction copies, leaving 1 GiB free. Larger LCO sequences may therefore
require additional server storage or external preparation. The importer never
changes production limits or removes other users' observations to make space.

The normal manual review and explicit **Start EXOTIC** action remain required.
Personal red-flag toggles, undo, deletion-time flagging and live AAVSO duplicate
confirmation work for these imports. Flag identities include the LCO request scope
and are independent of other accounts and MicroObservatory identities.

Automatic AAVSO hardware setup currently has verified profiles only for the NASA
instruments. LCO results provide the normal downloadable submission package and a
**Submit on AAVSO** link, where the user selects the appropriate LCO site/equipment.
No LCO aperture, focal length or detector specifications are invented. Manual
submissions are checked through current AAVSO records on subsequent archive searches.

References: [archive and public-access policy](https://lco.global/documentation/archive-documentation/),
[BANZAI processing](https://lco.global/documentation/data/BANZAIpipeline/),
[instruments and filters](https://lco.global/observatory/instruments/).
