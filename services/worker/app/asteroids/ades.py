"""ADES XML for a batch of measured asteroids, in the IAU ADES 2022 element order."""
import xml.etree.ElementTree as ET
from datetime import datetime, timezone

from .archive import ArchiveError

ASTCAT = {'Gaia DR2': 'Gaia2', 'Gaia DR3': 'Gaia3', 'Gaia EDR3': 'Gaia3E'}
PHOTCAT = {'Pan-STARRS1': 'PS1_DR1', 'Gaia DR2': 'Gaia2', 'Gaia DR3': 'Gaia3'}
# DECam VR is an MPC band code. Lower-case g r i z are accepted for archival exposures only.
BANDS = {'VR': 'VR', 'g': 'g', 'r': 'r', 'i': 'i', 'z': 'z'}
STATIONS = {
    'W84': {'observatory': {'mpcCode': 'W84', 'name': 'Cerro Tololo-DECam'}, 'telescope': {'name': 'Blanco 4-m + DECam', 'design': 'Reflector', 'aperture': '4.0', 'detector': 'CCD'},
            'software': {'astrometry': 'NOIRLab Community Pipeline WCS; Exoplanet World weighted centroid', 'photometry': 'Exoplanet World aperture photometry on Community Pipeline zero points', 'objectDetection': 'Human blink review with an independent second review'},
            'comment': 'Archival measurements from public NOIRLab DECam Community Pipeline images'},
    'I41': {'observatory': {'mpcCode': 'I41', 'name': 'Palomar Mountain--ZTF'}, 'telescope': {'name': 'Palomar 1.2-m Schmidt + ZTF', 'design': 'Schmidt', 'aperture': '1.2', 'detector': 'CCD'},
            'software': {'astrometry': 'ZTF Science Data System WCS; Exoplanet World weighted centroid', 'photometry': 'Exoplanet World aperture photometry on ZTF zero points', 'objectDetection': 'Predicted position confirmed by a reviewer'},
            'comment': 'Archival measurements from public ZTF science images at JPL-predicted positions'},
    'X05': {'observatory': {'mpcCode': 'X05', 'name': 'Rubin Observatory'}, 'telescope': {'name': 'Simonyi Survey Telescope + LSSTCam', 'design': 'Reflector', 'aperture': '8.4', 'detector': 'CCD'},
            'software': {'astrometry': 'Rubin Data Preview difference-image astrometry', 'photometry': 'Rubin Data Preview PSF photometry', 'objectDetection': 'Rubin difference-image detections linked by Exoplanet World, confirmed by a reviewer'},
            'comment': 'Measurements from Rubin Data Preview catalogs under a data-rights account'},
}


def _stamp(value):
    moment = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
    moment = moment.replace(tzinfo=timezone.utc) if moment.tzinfo is None else moment.astimezone(timezone.utc)  # Saved times are UTC.
    return moment.strftime('%Y-%m-%dT%H:%M:%S.') + f'{moment.microsecond // 1000:03d}Z'


def _leaf(parent, tag, text):
    ET.SubElement(parent, tag).text = str(text)


def _names(parent, tag, names):
    block = ET.SubElement(parent, tag)
    for name in names: _leaf(block, 'name', name)


def document(batch, entries):
    """One obsBlock per station; ADES ties the observatory context to a block."""
    if not batch.get('submitter'): raise ArchiveError('Name the submitter before downloading')
    if not batch.get('observers'): raise ArchiveError('Name the original observers before downloading')
    root = ET.Element('ades', version='2022')
    for code in sorted({e.get('station', 'W84') for e in entries}):
        if code not in STATIONS: raise ArchiveError(f'No observatory context for station {code}')
        _block(root, code, batch, [e for e in entries if e.get('station', 'W84') == code])
    ET.indent(root)
    return ET.tostring(root, encoding='UTF-8', xml_declaration=True)


def _block(root, code, batch, entries):
    station = STATIONS[code]
    block = ET.SubElement(root, 'obsBlock')
    context = ET.SubElement(block, 'obsContext')
    observatory = ET.SubElement(context, 'observatory')
    for tag, text in station['observatory'].items(): _leaf(observatory, tag, text)
    submitter = ET.SubElement(context, 'submitter')
    _leaf(submitter, 'name', batch['submitter']); _leaf(submitter, 'institution', 'Exoplanet World')
    _names(context, 'observers', batch['observers'])
    _names(context, 'measurers', sorted({e['measurer'] for e in entries}))
    telescope = ET.SubElement(context, 'telescope')
    for tag, text in station['telescope'].items(): _leaf(telescope, tag, text)
    software = ET.SubElement(context, 'software')
    for tag, text in station['software'].items(): _leaf(software, tag, text)
    programs = sorted({p for e in entries for p in e['calibration'].get('programs') or []})
    comment = ET.SubElement(context, 'comment')
    _leaf(comment, 'line', station['comment'])
    if programs: _leaf(comment, 'line', 'NOIRLab programs: ' + ', '.join(programs))
    _leaf(comment, 'line', f"Exoplanet World batch {batch['id']}")
    data = ET.SubElement(block, 'obsData')
    for entry in entries:
        calibration = entry['calibration']
        astcat = ASTCAT.get((calibration.get('astrometric_catalog') or [None])[0])
        if not astcat: raise ArchiveError(f"Astrometric catalog not recognised for {entry['key']}")
        photcat = PHOTCAT.get((calibration.get('photometric_catalog') or [None])[0])
        for obs in entry['observations']:
            optical = ET.SubElement(data, 'optical')
            target = entry['designation']
            if target and target.isdigit(): _leaf(optical, 'permID', target)
            elif target: _leaf(optical, 'provID', target)
            else: _leaf(optical, 'trkSub', 'EW' + entry['track_id'][:6])
            _leaf(optical, 'mode', 'CCD'); _leaf(optical, 'stn', code)
            _leaf(optical, 'obsTime', _stamp(obs['date_utc']))
            _leaf(optical, 'ra', f"{obs['ra']:.7f}"); _leaf(optical, 'dec', f"{obs['dec']:.7f}")
            sigma = f"{obs.get('uncertainty_arcsec', .3):.2f}"
            _leaf(optical, 'rmsRA', sigma); _leaf(optical, 'rmsDec', sigma)
            _leaf(optical, 'astCat', astcat)
            band = BANDS.get(obs.get('band'))
            if obs.get('mag') is not None and band and photcat:
                _leaf(optical, 'mag', f"{obs['mag']:.2f}")
                if obs.get('mag_uncertainty') is not None: _leaf(optical, 'rmsMag', f"{max(obs['mag_uncertainty'], .01):.2f}")
                _leaf(optical, 'band', band); _leaf(optical, 'photCat', photcat)
            if obs.get('exptime'): _leaf(optical, 'exp', f"{float(obs['exptime']):.1f}")
