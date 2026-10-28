import gzip
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

import numpy as np

from app.discovery import archive_checks as ac
from app.discovery.archive import ArchiveError

P, T0, D = 3., 2459000.5, .125  # days
EPH = {'period': P, 'epoch': T0, 'duration': D, 'covariance': [[1e-8, 0.], [0., 1e-12]], 'source': 'test'}
GAIA = [
    {'source_id': '1', 'ra': 100., 'dec': 20., 'pmra': 0., 'pmdec': 0., 'ref_epoch': 2016., 'phot_g_mean_mag': 10.5, 'phot_bp_mean_mag': 11., 'phot_rp_mean_mag': 10.},
    {'source_id': '2', 'ra': 100., 'dec': 20. + 30 / 3600, 'pmra': 0., 'pmdec': 0., 'ref_epoch': 2016., 'phot_g_mean_mag': 15.5, 'phot_bp_mean_mag': 16., 'phot_rp_mean_mag': 15.},
    {'source_id': '3', 'ra': 100., 'dec': 20. + 60 / 3600, 'pmra': 0., 'pmdec': 0., 'ref_epoch': 2016., 'phot_g_mean_mag': 21., 'phot_bp_mean_mag': None, 'phot_rp_mean_mag': None},
    {'source_id': '4', 'ra': 100., 'dec': 20. + 200 / 3600, 'pmra': 0., 'pmdec': 0., 'ref_epoch': 2016., 'phot_g_mean_mag': 12., 'phot_bp_mean_mag': 12.5, 'phot_rp_mean_mag': 11.5},
]
STAR = {'ra': 100., 'dec': 20., 'tmag': 10., 'gaia_id': '1', 'gaia_release': 'Gaia DR2', 'pmra': 0., 'pmdec': 0.}


def gaia(rows=GAIA):
    return {'rows': rows, 'status': 'checked', 'query': 'q', 'url': 'https://gaia.test', 'sha256': 'a', 'raw_csv': 'source_id\n1\n', 'release': 'Gaia DR3', 'radius_arcsec': 180}


def light_curve(times, depth=0., noise=.002, seed=1):
    rng = np.random.default_rng(seed)
    _, offset, _ = ac.timing(EPH, times)
    flux = 1 + rng.normal(0, noise, len(times))
    flux[np.abs(offset) < D / 2] -= depth
    return flux


def ztf_csv(objects):
    lines = ['oid,expid,hjd,mjd,mag,magerr,catflags,filtercode,ra,dec']
    times = T0 + np.sort(np.random.default_rng(4).uniform(-400, 400, 1500))
    times = np.concatenate([times, (T0 + P * np.arange(-100, 100, 7)[:, None] + np.linspace(-.04, .04, 5)).ravel()])
    for oid, ra, dec, mag, depth in objects:
        flux = light_curve(times, depth, seed=int(oid))
        for t, f in zip(times, flux):
            lines.append(f'{oid},1,{t - 69.184 / 86400:.6f},0,{mag - 2.5 * np.log10(f):.5f},0.01,0,zr,{ra},{dec}')
    return '\n'.join(lines).encode()


class Fixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = patch.dict('os.environ', {'EXORELAY_WORK_ROOT': self.tmp.name}, clear=False)
        self.env.start()
        self.directory = Path(self.tmp.name) / 'job'
        self.directory.mkdir()
        self.evidence = ac.Evidence(self.directory)

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()


class GaiaTests(unittest.TestCase):
    def test_gaia_queries_fall_back_to_the_ari_mirror(self):
        from app.discovery import pixels
        calls = []
        def fetch(url, **kwargs):
            calls.append(url)
            if 'esac' in url:
                raise ArchiveError('gea.esac.esa.int request failed (HTTP 401).')
            return b'source_id\n1\n'
        with patch.object(pixels, 'request_bytes', side_effect=fetch):
            self.assertEqual(pixels.gaia_query('SELECT 1'), ('https://gaia.ari.uni-heidelberg.de/tap/sync', b'source_id\n1\n'))
        self.assertEqual(len(calls), 2)
        with patch.object(pixels, 'request_bytes', side_effect=ArchiveError('down')), self.assertRaisesRegex(ArchiveError, 'down'):
            pixels.gaia_query('SELECT 1')


class TimingTests(unittest.TestCase):
    def test_reported_noise_cannot_be_replaced_by_a_flat_realization(self):
        times = T0 + np.sort(np.random.default_rng(2).uniform(-300, 300, 3000))
        # A constant stored curve with large reported errors contains no precise
        # exclusion, even though its empirical scatter happens to be zero.
        result = ac.fold(times, np.ones(len(times)), EPH, .01, flux_error=np.full(len(times), .2))
        self.assertEqual(result['verdict'], 'inconclusive')
        self.assertTrue(result['measurement_errors_accounted'])
        self.assertGreater(result['error'], .01)
        self.assertEqual(ac.fold(times, np.ones(len(times)), EPH, .1)['verdict'], 'inconclusive')
        invalid = ac.fold(times, np.ones(len(times)), EPH, .1, flux_error=np.full(len(times), np.nan))
        self.assertEqual(invalid['verdict'], 'insufficient')

    def test_errors_follow_equal_night_weights_and_photometric_scale(self):
        times = T0 + np.sort(np.random.default_rng(2).uniform(-300, 300, 3000))
        flux = light_curve(times, .05)
        errors = np.full(len(times), .003)
        one = ac.fold(times, flux, EPH, .1, flux_error=errors)
        scaled = ac.fold(times, flux * 123., EPH, .1, flux_error=errors * 123.)
        self.assertEqual(one['verdict'], 'eclipse')
        self.assertAlmostEqual(one['error'], scaled['error'])
        self.assertAlmostEqual(one['depth'], scaled['depth'])
        with self.assertRaises(ValueError):
            ac.fold(times, flux, EPH, flux_error=errors[:-1])

    def test_ephemeris_prefers_a_joint_fit_then_published_errors(self):
        joint = {'followup': {'joint': {'signals': [{'rank': 1, 'status': 'refined', 'best': {
            'period_days': 3.0001, 'epoch_btjd': 2000., 'duration_hours': 3., 'epoch_period_covariance': [[1e-6, 1e-9], [1e-9, 1e-10]]}}]}}}
        candidate = {'rank': 1, 'period_days': 3., 'epoch_btjd': 2000., 'duration_hours': 3.}
        self.assertEqual(ac.ephemeris(joint, candidate)['period'], 3.0001)
        seeded = ac.ephemeris({'candidate_source': {'source': 'TCE', 'period_error_days': 1e-4, 'epoch_error_days': 1e-3}}, candidate)
        self.assertEqual(seeded['covariance'], [[1e-6, 0.], [0., 1e-8]])
        self.assertIn('SPOC TCE', seeded['source'])
        self.assertIsNone(ac.ephemeris({}, candidate)['covariance'])
        measured = {'candidate_source': {'source': 'TCE', 'period_error_days': None, 'epoch_error_days': None},
                    'ephemeris_fit': {'status': 'refined', 'best': {'period_days': 2.9999, 'epoch_btjd': 2000., 'duration_hours': 3.,
                                                                       'epoch_period_covariance': [[1e-6, 0.], [0., 1e-10]]}}}
        self.assertEqual(ac.ephemeris(measured, candidate)['period'], 2.9999)
        self.assertEqual('TESS joint fit (no catalog errors)', ac.ephemeris(measured, candidate)['source'])
        measured['ephemeris_fit']['status'] = 'ambiguous'
        self.assertIsNone(ac.ephemeris(measured, candidate)['covariance'], 'An alias-ambiguous fit is not a timing measurement')
        measured['ephemeris_fit']['status'] = 'refined'
        measured['ephemeris_fit']['best']['period_days'] = 1.5
        self.assertEqual(ac.ephemeris(measured, candidate)['period'], 3.)
        self.assertIsNone(ac.ephemeris(measured, candidate)['covariance'], 'A half-period alias must not replace the selected event sequence')
        measured['ephemeris_fit']['best']['period_days'] = 3.
        measured['catalog_timing'] = {'status': 'concern'}
        self.assertIsNone(ac.ephemeris(measured, candidate)['covariance'], 'A disagreeing fit cannot donate a favorable archive ephemeris')

    def test_timing_uncertainty_grows_with_cycles(self):
        cycles, offset, sigma = ac.timing({**EPH, 'covariance': [[1e-6, 0.], [0., 1e-8]]}, [T0, T0 + 100 * P + .01])
        self.assertEqual(list(cycles), [0., 100.])
        self.assertAlmostEqual(offset[1], .01, places=6)
        self.assertAlmostEqual(sigma[1], (1e-6 + 1e4 * 1e-8) ** .5)
        self.assertTrue(np.isinf(ac.timing({**EPH, 'covariance': None}, [T0])[2][0]))
        self.assertTrue(np.isinf(ac.timing({**EPH, 'covariance': [[-1., 0.], [0., 1e-8]]}, [T0])[2][0]),
                        'Invalid covariance must not be clamped to perfect timing')

    def test_exposures_crossing_contact_are_not_clean_baselines(self):
        times = T0 + np.array([-.1, .1, P - .1, P + .1])
        short = ac.fold(times, np.ones(4), EPH, exposure_days=np.full(4, .01))
        crossing = ac.fold(times, np.ones(4), EPH, exposure_days=np.full(4, .15))
        self.assertEqual(short['out_of_transit'], 4)
        self.assertEqual(crossing['out_of_transit'], 0)
        self.assertEqual(crossing['verdict'], 'insufficient')

    def test_fold_detects_clears_and_refuses_to_guess(self):
        times = T0 + np.sort(np.random.default_rng(2).uniform(-300, 300, 3000))
        eclipse = ac.fold(times, light_curve(times, .05), EPH, required=.1)
        self.assertEqual(eclipse['verdict'], 'eclipse')
        self.assertAlmostEqual(eclipse['depth'], .05, delta=.005)
        self.assertEqual(ac.fold(times, light_curve(times), EPH, required=.1)['verdict'], 'cleared')
        sparse = T0 + np.sort(np.random.default_rng(3).uniform(0, 30, 400))
        self.assertEqual(ac.fold(sparse, light_curve(sparse, noise=.02), EPH, required=.01)['verdict'], 'inconclusive',
                         'Too few events to rule out the depth the star would need')
        loose = {**EPH, 'covariance': [[1e-8, 0.], [0., 1e-4]]}
        self.assertEqual(ac.fold(times, light_curve(times, .05), loose, required=.1)['verdict'], 'insufficient',
                         'Points whose transit time is uncertain are never placed in or out of transit')


class NearbyTests(Fixture):
    def nearby(self, rows=GAIA, identity=None, depth=1e-3):
        identity = identity if identity is not None else {'status': 'matched', 'gaia_dr3_id': '1', 'method': 'official'}
        quality = b'source_id,ruwe,non_single_star,ipd_frac_multi_peak,phot_variable_flag\n1,2.1,0,0,NOT_AVAILABLE\n'
        with patch('app.discovery.pixels.gaia_neighbors', return_value=gaia(rows)), patch('app.discovery.pixels.gaia_identity', return_value=identity), \
                patch('app.discovery.pixels.gaia_query', return_value=('https://gaia.test', quality)):
            return ac.nearby_stars(STAR, depth, self.evidence)

    def test_stars_bright_enough_to_cause_the_depth(self):
        found = self.nearby()
        self.assertEqual(found['target']['source_id'], '1')
        self.assertEqual(found['target']['ruwe'], 2.1)
        stars = {s['source_id']: s for s in found['stars']}
        self.assertEqual(set(stars), {'2', '3'}, 'The target and stars beyond 2.5 arcmin are excluded')
        self.assertAlmostEqual(stars['2']['required_depth'], 1e-3 * 100)
        self.assertTrue(stars['2']['could_cause'])
        self.assertEqual(stars['3']['band'], 'G − 1')
        self.assertFalse(stars['3']['could_cause'], 'A total eclipse of a 20-mag star cannot make 1000 ppm on a 10-mag star')
        self.assertTrue((self.directory / 'archive-evidence' / 'gaia-neighbors.csv.gz').exists())

    def test_an_unresolved_counterpart_reports_the_blend(self):
        twin = {**GAIA[0], 'source_id': '9', 'ra': 100. + 1 / 3600}
        found = self.nearby([*GAIA, twin], identity={'status': 'unresolved', 'reason': 'Ambiguous DR2-to-DR3 association'})
        self.assertIsNone(found['target'])
        self.assertEqual({b['source_id'] for b in found['blended']}, {'1', '9'})
        self.assertNotIn('9', {s['source_id'] for s in found['stars']}, 'Blend members are reported once, as the blend')
        row = ac.rows({'nearby': found})[0]
        self.assertTrue(row['finding'].startswith('Blend of 2 Gaia stars within 2″.'))
        self.assertEqual(row['status'], 'not_evaluated')

    def test_the_measured_source_position_rules_out_distant_neighbours(self):
        found = self.nearby()  # star 2 lies 30″ north and could cause the dip
        now = ac.GAIA_EPOCH_BTJD
        on_target = {'east_arcsec': 1., 'north_arcsec': -1., 'sigma_arcsec': 5., 'epoch_btjd': now}
        row = ac.rows({'nearby': found}, [on_target])[0]
        self.assertEqual((row['status'], row['finding']), ('clear', '1 possible source, all cleared. RUWE 2.1.'))
        report = {'version': ac.VERSION, 'nearby': found, 'ephemeris': EPH, 'rows': [row]}
        self.assertEqual(ac.compact(report)['stars'][0]['centroid'], 'excluded')
        for offsets, reason in (([{**on_target, 'sigma_arcsec': 11.}], 'Within 3σ'),
                                ([on_target, {**on_target, 'north_arcsec': 25.}], 'Every measured sector must exclude it'),
                                ([{**on_target, 'epoch_btjd': None}], 'Positions cannot be compared without an epoch'),
                                ([], 'No measured position')):
            row = ac.rows({'nearby': found}, offsets)[0]
            self.assertEqual((row['status'], row['finding']), ('not_evaluated', '1 possible source, 0 cleared. RUWE 2.1.'), reason)
        # A target moving 1″/yr north closes on star 2 to 10″ after 20 years.
        found['center']['pmdec'] = 1000.
        later = {**on_target, 'epoch_btjd': now + 20 * 365.25}
        self.assertEqual(ac.rows({'nearby': found}, [later])[0]['status'], 'not_evaluated')
        self.assertEqual(ac.rows({'nearby': found}, [on_target])[0]['status'], 'clear')


class VariableTests(Fixture):
    def test_period_matches_types_and_known_planets(self):
        responses = {
            'variables-vsx': [{'Name': 'ASASSN-V J1', 'RAJ2000': '100.0', 'DEJ2000': '20.01', 'Type': 'EA', 'Period': '6.0006'},
                              {'Name': 'Rotator', 'RAJ2000': '100.0', 'DEJ2000': '20.0', 'Type': 'ROT', 'Period': '11.2'}],
            'variables-asas-sn': [], 'variables-ztf': [],
        }
        def tap(evidence, name, url, query, **kwargs):
            if name == 'variables-gaia-dr3':
                raise ArchiveError('Gaia unavailable', failure_kind='service')
            self.assertIn("CIRCLE('ICRS',100.00000000,20.00000000,0.04166667)", query)
            return responses[name]
        with patch.object(ac, 'tap', side_effect=tap):
            found = ac.known_variables({'ra': 100., 'dec': 20.}, P, self.evidence)
        self.assertEqual(found['status'], 'partial')
        self.assertEqual(found['variables'][0]['period_ratio'], 2)
        self.assertTrue(found['variables'][0]['binary'])
        self.assertIsNone(found['variables'][1]['period_ratio'])
        row = ac.rows({'variables': found})[0]
        self.assertEqual(row['status'], 'concern')
        self.assertIn('VSX eclipsing binary ASASSN-V J1 at 36″, 2× period.', row['finding'])
        self.assertIn('Gaia DR3 unavailable', row['finding'])
        planet = {'status': 'checked', 'failures': [], 'variables': [{'catalog': 'VSX', 'name': 'WASP-180A', 'type': 'EP', 'period_days': P,
                  'separation_arcsec': 6., 'period_ratio': 1, 'binary': False, 'exoplanet': True, 'url': ''}]}
        self.assertEqual(ac.rows({'variables': planet})[0]['status'], 'known')


class PhotometryTests(Fixture):
    def test_rubin_missing_coadd_probes_source_coverage_without_claiming_absence(self):
        calls = []
        class Archive:
            def __init__(self, cache): pass
            def query(self, query, maxrec):
                calls.append(query)
                return ([{'sourceId': 1}] if 'dp2.Source' in query else [], {'query': query})
        with patch.dict('os.environ', {'RSP_TOKEN': 'test'}), patch('app.rubin.adapter.RubinArchive', Archive):
            value = ac.rubin_photometry({'ra': 100., 'dec': 20.}, EPH, None, self.directory)
        self.assertEqual(value['status'], 'not_evaluated')
        self.assertEqual(value['source_only_coverage']['status'], 'detections_found')
        self.assertEqual(value['source_only_coverage']['transit_test'], 'not_evaluated')
        self.assertEqual(len(calls), 2)

    def neighbors(self):
        with patch('app.discovery.pixels.gaia_neighbors', return_value=gaia()), patch('app.discovery.pixels.gaia_identity', return_value={'gaia_dr3_id': '1'}), \
                patch('app.discovery.pixels.gaia_query', side_effect=ArchiveError('Gaia unavailable')):
            return ac.nearby_stars(STAR, 1e-3, self.evidence)

    def test_ztf_finds_the_eclipsing_neighbor(self):
        nearby = self.neighbors()
        content = ztf_csv([('11', 100., 20. + 30 / 3600, 15., .1), ('12', 100., 20., 9.5, 0.), ('13', 100.5, 20.5, 14., 0.)])
        with patch.object(ac, 'request_bytes', return_value=content) as fetch:
            ztf = ac.ztf_photometry(STAR, nearby['center'], EPH, nearby, self.evidence)
        self.assertEqual(fetch.call_args.kwargs['params']['POS'], 'CIRCLE 100.0000000 20.0000000 0.041667')
        objects = {o['oid']: o for o in ztf['objects']}
        self.assertEqual(objects['11']['verdict'], 'eclipse')
        self.assertAlmostEqual(objects['11']['depth'], .1, delta=.01)
        self.assertEqual(objects['12']['verdict'], 'saturated')
        record = next(f for f in self.evidence.files if f['file'].endswith('ztf-lightcurves.csv.gz'))
        saved = gzip.decompress((self.directory / record['file']).read_bytes()).decode()
        self.assertEqual(record['response_sha256'], __import__('hashlib').sha256(content).hexdigest())
        self.assertNotIn('\n13,', saved, 'Unrelated light curves are identified by the response hash, not stored')
        self.assertIn('\n11,', saved)
        row = ac.rows({'nearby': nearby, 'ztf': ztf})[0]
        self.assertEqual(row['status'], 'concern')
        self.assertEqual(row['finding'], 'Gaia DR3 2 (30″) dims in transit (ZTF).')

    def test_ztf_clears_a_quiet_neighbor_and_skips_what_it_cannot_use(self):
        nearby = self.neighbors()
        with patch.object(ac, 'request_bytes', return_value=ztf_csv([('11', 100., 20. + 30 / 3600, 15., 0.)])):
            ztf = ac.ztf_photometry(STAR, nearby['center'], EPH, nearby, self.evidence)
        row = ac.rows({'nearby': nearby, 'ztf': ztf})[0]
        self.assertEqual((row['status'], row['finding']), ('clear', '1 possible source, all cleared.'))
        with patch.object(ac, 'request_bytes', side_effect=AssertionError('No download')):
            south = ac.ztf_photometry(STAR, {'ra': 100., 'dec': -40.}, EPH, nearby, self.evidence)
            loose = ac.ztf_photometry(STAR, nearby['center'], {**EPH, 'covariance': [[1., 0.], [0., 1.]]}, nearby, self.evidence)
        self.assertEqual(south['status'], 'not_evaluated')
        self.assertEqual(loose['finding'], 'Timing too uncertain for ZTF.')

    def test_rubin_needs_access_and_folds_matched_neighbors(self):
        nearby = self.neighbors()
        with patch.dict('os.environ', {'RSP_TOKEN': ''}):
            self.assertEqual('Not configured.', ac.rubin_photometry(nearby['center'], EPH, nearby, self.directory)['finding'])
        mjd = np.sort(np.random.default_rng(5).uniform(59000, 59600, 2000))
        bjd = mjd + 2400000.5 + (37 + 32.184) / 86400
        flux = 1000 * light_curve(bjd, .2)
        class Archive:
            def __init__(self, cache): pass
            def query(self, query, maxrec):
                return ([{'objectId': 7, 'coord_ra': 100., 'coord_dec': 20. + 30 / 3600}], {'query': query})
            def schema(self): return {}
            def lightcurve(self, source, schema):
                return ({'band': np.array(['r'] * len(mjd)), 'psfFlux': flux, 'psfFluxErr': np.full(len(mjd), 2.),
                         'visit': np.arange(len(mjd)), 'expTime': np.full(len(mjd), 30.),
                         'expMidptMJD': mjd, 'pixelFlags_saturated': np.zeros(len(mjd), bool)},
                        {'quality_columns': ['pixelFlags_saturated']})
        with patch.dict('os.environ', {'RSP_TOKEN': 'test'}), patch('app.rubin.adapter.RubinArchive', Archive):
            rubin = ac.rubin_photometry(nearby['center'], EPH, nearby, self.directory)
        self.assertEqual(rubin['objects'][0]['verdict'], 'eclipse',
                         'TAI visit midpoints are converted to BJD_TDB before folding')


class LcoTests(Fixture):
    def test_frames_during_predicted_transits_are_grouped_by_night(self):
        def frame(i, when, day, public='2020-01-01T00:00:00Z', **changes):
            return {'id': i, 'basename': f'f{i}', 'observation_date': when, 'observation_day': day, 'exposure_time': 60., 'site_id': 'lsc',
                    'telescope_id': '1m0a', 'instrument_id': 'fa15', 'primary_optical_element': 'ip', 'target_name': 'TOI-1',
                    'proposal_id': 'p', 'request_id': 1, 'public_date': public, 'reduction_level': 91, 'configuration_type': 'EXPOSE', **changes}
        from astropy.time import Time
        mid = Time(T0 + 300 * P, format='jd', scale='tdb').utc.isot  # light-time is minutes; transit lasts three hours
        before = Time(T0 + 300 * P - .3, format='jd', scale='tdb').utc.isot
        far = Time(T0 + 301.5 * P, format='jd', scale='tdb').utc.isot
        pages = [[frame(i, before if i < 3 else mid, '2023-05-01') for i in range(5)] + [frame(9, far, '2023-05-06'), frame(10, mid, '2023-05-01', public='2999-01-01T00:00:00Z')]]
        with patch('app.lco.api_json', side_effect=lambda **kw: {'results': pages[kw['params']['offset'] // 100] if kw['params']['offset'] < 100 else []}), \
                patch('app.lco_credentials.page_size', return_value=100):
            lco = ac.lco_frames({'ra': 100., 'dec': 20.}, EPH, self.evidence)
        self.assertEqual(lco['frames'], 6, 'Frames not yet public are excluded')
        self.assertEqual(len(lco['nights']), 1)
        night = lco['nights'][0]
        self.assertEqual((night['in_transit'], night['before'], night['after'], night['frames']), (2, 3, 0, 5))
        self.assertTrue(night['timing_reliable'])
        row = ac.rows({'lco': json.loads(json.dumps(lco))})[0]
        self.assertEqual(row['finding'], '2 frames in transit on 1 night.')
        saved = json.loads(gzip.decompress((self.directory / 'archive-evidence' / 'lco-frames.json.gz').read_bytes()))
        self.assertNotIn('version_set', saved['frames'][0], 'Signed download links are not saved')


class RunTests(Fixture):
    def test_shared_evidence_never_reads_restricted_rubin_photometry(self):
        result = {'tic': '5', 'star': STAR, 'archive_access': {'rubin_allowed': False}}
        candidate = {'rank': 1, 'period_days': P, 'epoch_btjd': T0 - 2457000, 'duration_hours': D * 24, 'depth_ppm': 1000.}
        with patch.dict('os.environ', {'RSP_TOKEN': 'private-test-token'}), \
                patch.object(ac, 'nearby_stars', return_value={'status': 'checked', 'stars': [], 'center': {'ra': 100., 'dec': 20.}, 'target': None, 'blended': [], 'depth': 1e-3, 'target_mag': 10.}), \
                patch.object(ac, 'known_variables', return_value={'status': 'checked', 'variables': [], 'failures': []}), \
                patch.object(ac, 'ztf_photometry', return_value={'status': 'checked', 'objects': []}), \
                patch.object(ac, 'lco_frames', return_value={'status': 'checked', 'frames': 0, 'truncated': False, 'nights': []}), \
                patch.object(ac, 'rubin_photometry', side_effect=AssertionError('Restricted data cannot enter a shared report')):
            report = ac.run(self.directory, result, candidate, lambda *a: None)
        self.assertEqual(report['rubin']['status'], 'not_evaluated')
        self.assertNotIn('private-test-token', json.dumps(report))

    def test_failures_stay_local_and_completed_parts_are_reused(self):
        result = {'tic': '5', 'star': STAR, 'candidate_source': {'period_error_days': 1e-6, 'epoch_error_days': 1e-4}}
        candidate = {'rank': 1, 'period_days': P, 'epoch_btjd': T0 - 2457000, 'duration_hours': D * 24, 'depth_ppm': 1000.}
        calls = []
        def nearby(*args):
            calls.append('nearby')
            return {'status': 'checked', 'stars': [], 'center': {'ra': 100., 'dec': 20.}, 'target': None, 'blended': [], 'depth': 1e-3, 'target_mag': 10.}
        with patch.object(ac, 'nearby_stars', side_effect=nearby), patch.object(ac, 'known_variables', side_effect=ArchiveError('VizieR down')), \
                patch.object(ac, 'ztf_photometry', return_value={'status': 'checked', 'objects': []}), \
                patch.object(ac, 'rubin_photometry', return_value={'status': 'not_evaluated', 'objects': []}), \
                patch.object(ac, 'lco_frames', return_value={'status': 'checked', 'frames': 0, 'truncated': False, 'nights': []}):
            first = ac.run(self.directory, result, candidate, lambda *a: None)
        rows = {r['key']: r for r in first['rows']}
        self.assertEqual(rows['nearby']['status'], 'clear')
        self.assertEqual(rows['variables'], {'key': 'variables', 'label': 'Variable stars', 'status': 'unavailable', 'finding': 'Catalogs unavailable.'})
        self.assertEqual(rows['lco']['finding'], 'None cover the star.')
        with patch.object(ac, 'nearby_stars', side_effect=AssertionError('Completed checks are reused')), \
                patch.object(ac, 'known_variables', return_value={'status': 'checked', 'variables': [], 'failures': []}):
            second = ac.run(self.directory, result, candidate, lambda *a: None, json.loads(json.dumps(first)))
        self.assertEqual({r['key']: r['status'] for r in second['rows']}, {'nearby': 'clear', 'variables': 'clear', 'lco': 'none'})
        self.assertEqual(calls, ['nearby'])
        compact = ac.compact(second)
        self.assertNotIn('ephemeris', compact)
        self.assertEqual(compact['lco']['nights'], [])

    def test_new_ephemeris_invalidates_photometry_and_partial_catalog_is_retried(self):
        result = {'tic': '5', 'star': STAR, 'candidate_source': {'period_error_days': 1e-6, 'epoch_error_days': 1e-4}}
        candidate = {'rank': 1, 'period_days': P, 'epoch_btjd': T0 - 2457000, 'duration_hours': D * 24, 'depth_ppm': 1000.}
        nearby = {'status': 'checked', 'stars': [], 'center': {'ra': 100., 'dec': 20.}, 'target': None, 'blended': [], 'depth': 1e-3, 'target_mag': 10.}
        with patch.object(ac, 'nearby_stars', return_value=nearby) as gaia, \
                patch.object(ac, 'known_variables', return_value={'status': 'checked', 'variables': [], 'failures': [{'catalog': 'VSX'}]}) as variables, \
                patch.object(ac, 'ztf_photometry', return_value={'status': 'checked', 'objects': []}) as ztf, \
                patch.object(ac, 'rubin_photometry', return_value={'status': 'not_evaluated', 'objects': []}) as rubin, \
                patch.object(ac, 'lco_frames', return_value={'status': 'checked', 'frames': 0, 'truncated': False, 'nights': []}) as lco:
            first = ac.run(self.directory, result, candidate, lambda *a: None)
            # A checkpoint survives interruption and resumes independent stages.
            self.assertTrue((self.directory / 'archive-checkpoint.json').exists())
            ac.run(self.directory, result, candidate, lambda *a: None, first)
            self.assertEqual((gaia.call_count, ztf.call_count, variables.call_count), (1, 1, 2))
            ac.run(self.directory, result, {**candidate, 'epoch_btjd': candidate['epoch_btjd'] + .03}, lambda *a: None, first)
            self.assertEqual((gaia.call_count, ztf.call_count, rubin.call_count, lco.call_count), (1, 2, 2, 2))


class InvestigationStepTests(Fixture):
    def test_the_investigation_step_reuses_earlier_evidence_and_contains_failures(self):
        from app.discovery import investigation_science as science
        earlier = Path(self.tmp.name) / 'earlier'
        (earlier / 'archive-evidence').mkdir(parents=True)
        (earlier / 'archive-evidence' / 'gaia-neighbors.csv.gz').write_bytes(b'saved')
        (earlier / 'archive-checks.json').write_text(json.dumps({'version': ac.VERSION, 'rows': [], 'nearby': {'status': 'checked'}}))
        result, candidate = {'tic': '5'}, {'rank': 1}
        with patch.object(ac, 'run', return_value={'rows': [{'key': 'lco'}]}) as checks:
            self.assertEqual(science.archive_checks(self.directory, earlier, result, candidate, None), {'rows': [{'key': 'lco'}]})
        self.assertEqual(checks.call_args.args[4]['nearby'], {'status': 'checked'})
        self.assertEqual((self.directory / 'archive-evidence' / 'gaia-neighbors.csv.gz').read_bytes(), b'saved')
        with patch.object(ac, 'run', side_effect=AssertionError('A saved result is final')):
            self.assertEqual(science.archive_checks(self.directory, None, result, candidate, None)['rows'], [{'key': 'lco'}])
        other = Path(self.tmp.name) / 'other'
        other.mkdir()
        self.assertIn('skipped', science.archive_checks(other, None, {'candidate_input_issue': 'No light curves'}, candidate, None))
        failed = Path(self.tmp.name) / 'failed'
        failed.mkdir()
        with patch.object(ac, 'run', side_effect=RuntimeError('bug')):
            self.assertEqual(science.archive_checks(failed, None, result, candidate, None)['rows'][0]['status'], 'unavailable')


class SummaryTests(unittest.TestCase):
    def test_archive_concerns_block_ready_and_unavailable_checks_retry(self):
        from app.discovery.investigation_science import summarize
        result = {'known': {'checks': [{'source': 'TOI', 'status': 'checked'}]}, 'products': []}
        candidate = {'rank': 1, 'matches': [], 'vetting': {'status': 'clear', 'checks': []}}
        pixels = {'status': 'clear', 'finding': 'Centroid test passed'}
        validation = {'status': 'not_evaluated', 'reason': 'Not run'}
        self.assertEqual(summarize(result, candidate, pixels, validation)['state'], 'ready')
        concern = {'rows': [{'key': 'nearby', 'label': 'Nearby stars', 'status': 'concern', 'finding': 'A neighbor dims.'}]}
        report = summarize(result, candidate, pixels, validation, concern)
        self.assertEqual((report['state'], report['issue']), ('needs_followup', 'A neighbor dims.'))
        self.assertEqual([c['key'] for c in report['checks']][:4], ['catalog', 'flux', 'pixels', 'nearby'])
        self.assertNotIn('validation', [c['key'] for c in report['checks']], 'An unrun validation is not a check row')
        concern = {**candidate, 'vetting': {'status': 'concern', 'checks': [{'status': 'concern', 'description': 'inconsistent transit SNRs'},
                                                                         {'status': 'concern', 'description': 'significant secondary'}]}}
        self.assertEqual(next(c for c in summarize(result, concern, pixels, validation)['checks'] if c['key'] == 'flux')['finding'],
                         'Inconsistent transit SNRs; significant secondary')
        unavailable = {'rows': [{'key': 'lco', 'label': 'LCO archive', 'status': 'unavailable', 'finding': 'LCO archive unavailable.'}]}
        report = summarize(result, candidate, pixels, validation, unavailable)
        self.assertEqual(report['retry_reason'], 'LCO archive unavailable.', 'A retry names what it waits for')
        self.assertEqual((report['state'], report['retryable'], report['retry_kind']), ('ready', True, 'checks'),
                         'An archive outage is retried a bounded number of times and never hides other evidence')


if __name__ == '__main__':
    unittest.main()
