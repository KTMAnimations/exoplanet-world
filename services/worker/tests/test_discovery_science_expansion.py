"""Scientific regression boundaries: identity, coverage, masking and localization."""
import unittest
from unittest.mock import patch
import numpy as np
from app.discovery.catalog_policy import evaluate_ephemeris_match, catalog_class, catalog_match
from app.discovery.science import candidate_mask, search_grid, same_signal, enhanced_search
from app.discovery.source_attribution import localize, evaluate_source_attribution
from app.discovery.novelty import parse_raven, parse_manifest_csv


class EphemerisIdentityTests(unittest.TestCase):
    def setUp(self):
        self.candidate = dict(period_days=5., epoch_bjd_tdb=2458000., duration_hours=3., period_error_days=.00001, epoch_error_days=.0001)
        self.signal = dict(source='Confirmed', period=5., epoch=2458000., duration_hours=3., period_error_days=.00001, epoch_error_days=.0001, time_reference='BJD_TDB')
        self.times = np.arange(2458000., 2458027., .02)

    def test_disjoint_harmonic_events_never_exclude_companion(self):
        match = evaluate_ephemeris_match(dict(self.candidate, period_days=10., epoch_bjd_tdb=2458002.), self.signal, self.times)
        self.assertFalse(match['identity_confirmed'])
        self.assertEqual(match['match_confidence'], 'inconsistent_ephemeris')
        self.assertEqual(catalog_class([match]), 'unresolved')

    def test_equal_ephemeris_requires_bounded_uncertainty_and_common_time_reference(self):
        match = evaluate_ephemeris_match(self.candidate, self.signal, self.times)
        self.assertTrue(match['identity_confirmed'])
        self.assertEqual(catalog_class([match]), 'confirmed')
        for changes in ({'period_error_days': .3}, {'epoch_error_days': None}, {'time_reference': 'BJD_unknown'}):
            self.assertFalse(evaluate_ephemeris_match(self.candidate, dict(self.signal, **changes), self.times)['identity_confirmed'])
        self.assertFalse(evaluate_ephemeris_match(dict(self.candidate, period_days=10.), self.signal, self.times)['identity_confirmed'])

    def test_a_catalogued_binary_is_categorized_unless_a_planet_or_candidate_catalog_names_the_signal(self):
        from app.discovery.catalog_policy import consensus, followup_eligible
        binary = {'catalog': 'TESS EB catalog', 'period_days': 1.5772, 'period_ratio': 2}
        pipeline = {'source': 'TCE', 'name': 'TCE 1.1', 'disposition': 'Automated signal', 'match_policy': 'ephemeris-identity-2',
                    'match_confidence': 'ephemeris_candidate', 'identity_confirmed': False}
        self.assertEqual(consensus({'matches': []}, binary)[0], 'binary')
        self.assertEqual(consensus({'matches': [pipeline]}, binary)[0], 'binary', 'A pipeline signal is not a classification')
        self.assertEqual(consensus({'matches': [dict(pipeline, source='TOI', name='TOI 1.01', disposition='PC')]}, binary)[0], 'unresolved',
                         'A TESS candidate keeps its say')
        self.assertEqual(consensus({'matches': [dict(pipeline, source='TOI', name='TOI 1.01', disposition='CP')]}, binary)[0], 'confirmed')
        self.assertEqual(consensus({'matches': []}, dict(binary, period_ratio=None))[0], 'unmatched', 'Another period may be a planet around the binary')
        self.assertFalse(followup_eligible({'matches': [], 'vetting': {'status': 'clear'}}, binary))

    def test_coinciding_transits_identify_a_catalogued_object_without_a_bjd_tdb_label(self):
        catalog = dict(self.signal, source='TOI', name='TOI 261.01', disposition='CP', time_reference='BJD', period_error_days=None)
        match = evaluate_ephemeris_match(self.candidate, catalog, self.times)
        self.assertEqual(match['match_confidence'], 'ephemeris_candidate')
        self.assertFalse(match['identity_confirmed'])
        self.assertEqual(catalog_class([match]), 'confirmed')
        planet = evaluate_ephemeris_match(self.candidate, dict(catalog, source='Confirmed', name='TOI-261 b', disposition='Confirmed'), self.times)
        self.assertEqual(catalog_match([match, planet]), {'name': 'TOI-261 b', 'source': 'Confirmed', 'disposition': 'CP'})
        for disposition, expected in (('FP', 'rejected'), ('PC', 'unresolved')):
            other = evaluate_ephemeris_match(self.candidate, dict(catalog, disposition=disposition), self.times)
            self.assertEqual(catalog_class([other]), expected)
            self.assertEqual(catalog_match([other])['name'], 'TOI 261.01')
        elsewhere = evaluate_ephemeris_match(self.candidate, dict(catalog, epoch=2458001.), self.times)
        self.assertEqual(elsewhere['match_confidence'], 'inconsistent_ephemeris')
        self.assertEqual(catalog_class([elsewhere]), 'unresolved', 'Same period, other transit times: not that planet')
        self.assertIsNone(catalog_match([elsewhere]))
        pipeline = evaluate_ephemeris_match(self.candidate, dict(catalog, source='TCE', name='TCE 1.1', disposition='Automated signal'), self.times)
        self.assertEqual((catalog_class([pipeline]), catalog_match([pipeline])['source']), ('unresolved', 'TCE'))


class SearchCoverageTests(unittest.TestCase):
    def test_duration_coverage_and_linear_baseline_cost(self):
        short = search_grid(.5, 15., 27., 2/1440)
        long = search_grid(.5, 15., 270., 2/1440)
        self.assertTrue(any(np.min(b['durations']) < 1/24 for b in short))
        self.assertTrue(any(np.max(b['durations']) >= 8/24 for b in short))
        self.assertLess(sum(len(b['periods']) for b in long) / sum(len(b['periods']) for b in short), 11)

    def test_companions_cannot_erase_target_and_weak_peaks_do_not_mask(self):
        t = np.arange(0., 20., .01)
        own = dict(rank=1, period_days=3., epoch_btjd=1., duration_hours=3., snr=20., transits=6)
        alias = dict(rank=2, period_days=6., epoch_btjd=1., duration_hours=6., snr=20., transits=3)
        weak = dict(rank=3, period_days=1.25, epoch_btjd=0., duration_hours=6., snr=2., transits=10)
        mask = candidate_mask(t, [own, alias, weak], exclude_rank=1)
        self.assertFalse(np.any(mask & candidate_mask(t, [own])))
        self.assertFalse(np.any(candidate_mask(t, [own, weak], exclude_rank=1)))
        self.assertFalse(same_signal(own, alias, t))

    def test_two_covered_events_beyond_half_baseline_are_searchable(self):
        t = np.arange(0., 27., 10/1440)
        rng = np.random.default_rng(123)
        p, epoch = 14.47, 3.
        f = 1 + rng.normal(0, .0005, len(t))
        ph = ((t - epoch + p/2) % p) - p/2
        f[abs(ph) < .09] -= .015
        curve = dict(time=t, flux=f, raw=f.copy(), error=np.full(len(t), .0005), sector=np.ones(len(t), int),
                     metadata={'input_cadences': len(t), 'retained_cadences': len(t)})
        answer = enhanced_search([curve], {'signals': [], 'checks': []}, {'period_min': .5, 'period_max': 15., 'trend_days': 2.}, lambda *_: None)
        self.assertTrue(any(abs(c['period_days']/p - 1) < .003 and c['transits'] == 2 for c in answer['candidates']))


class SourceEvidenceTests(unittest.TestCase):
    def test_repeated_pixel_source_is_localized_with_controls_but_never_validated(self):
        rng = np.random.default_rng(881)
        t = np.arange(0., 15., .01)
        yy, xx = np.indices((9, 9))
        psf = np.exp(-((xx - 6.1)**2 + (yy - 4.2)**2) / (2 * .65**2))
        candidate = dict(rank=1, period_days=2., epoch_btjd=.7, duration_hours=4.8, snr=30., transits=7)
        inside = abs((t-.7+1) % 2-1) < .08
        cube = 1000 + rng.normal(0, 3., (len(t), 9, 9)) - inside[:, None, None] * psf * 100
        summary = localize(t, cube, np.ones(len(t), bool), candidate)
        np.testing.assert_allclose(summary['centroid'], [6.1, 4.2], atol=.2)
        self.assertEqual(summary['event_count'], 8)
        self.assertEqual(summary['bootstrap_valid'], 256)
        self.assertLess(summary['phase_control_tail_fraction'], .1)
        result = evaluate_source_attribution(summary, [4.,4.], [{'source_id':'123','pixel':[6.1,4.2]}])
        self.assertEqual(result['status'], 'unresolved')
        self.assertIsNone(result['calibrated_planet_probability'])

    def test_missing_or_singular_localization_never_passes(self):
        self.assertEqual(evaluate_source_attribution({}, [4,4], [])['status'], 'unresolved')
        result = evaluate_source_attribution({'centroid':[4,4],'centroid_covariance':[[0,0],[0,0]]},[4,4],[])
        self.assertEqual(result['status'], 'unresolved')


class PublicationTests(unittest.TestCase):
    def test_author_table_units_and_disposition_are_explicit(self):
        raw = b'ticid,candidate,bls_per,bls_t0,bls_tdur\n123,1,3.2,1450.1,2.3\n'
        row = parse_raven(raw, 'nsfp09_table.csv')[0]
        self.assertEqual(row['epoch'], 2458450.1)
        self.assertEqual(row['duration_hours'], 2.3)
        self.assertEqual(row['disposition'], 'Published candidate')

    def test_registered_csv_does_not_guess_time_system(self):
        spec = dict(columns={'tic':'ID','period':'P','epoch':'T'}, source='T16', reference='https://doi.org/example', epoch_offset_bjd=2457000, time_system='BJD_TDB')
        row = parse_manifest_csv(b'ID,P,T\n123,3,1444\n',spec)[0]
        self.assertEqual(row['epoch'],2458444)
        with self.assertRaises(ValueError):
            parse_manifest_csv(b'ID,P,T\n123,3,1444\n',dict(spec,time_system='UTC'))

if __name__ == '__main__':
    unittest.main()

class RetainedPixelEvidenceTests(unittest.TestCase):
    def test_pixel_fits_is_retained_and_reused_without_network(self):
        from astropy.io import fits
        from astropy.wcs import WCS
        import io, zipfile, tempfile, hashlib
        from pathlib import Path
        from app.discovery.pixels import pixel_review
        t = np.arange(0., 15., .01)
        yy, xx = np.indices((9, 9))
        shape = np.exp(-((xx-4.)**2+(yy-4.)**2)/.8)
        rng = np.random.default_rng(8)
        inside = abs((t-.7+1) % 2-1) < .08
        cube = 1000 + rng.normal(0,3.,(len(t),9,9))-100*inside[:,None,None]*shape
        hdu = fits.BinTableHDU.from_columns([fits.Column(name='TIME',format='D',array=t),
              fits.Column(name='FLUX',format='81D',dim='(9,9)',array=cube), fits.Column(name='QUALITY',format='J',array=np.zeros(len(t),int))])
        hdu.header.update(TIMESYS='TDB', BJDREFI=2457000, SECTOR=1)
        wcs=WCS(naxis=2);wcs.wcs.crpix=[5,5];wcs.wcs.crval=[100,20];wcs.wcs.cdelt=[-.0058,.0058];wcs.wcs.ctype=['RA---TAN','DEC--TAN']
        stream=io.BytesIO();fits.HDUList([fits.PrimaryHDU(),hdu,fits.ImageHDU(np.zeros((9,9)),header=wcs.to_header())]).writeto(stream)
        content=stream.getvalue();archive=io.BytesIO()
        with zipfile.ZipFile(archive,'w') as z:z.writestr('cutout.fits',content)
        candidate=dict(rank=1,period_days=2.,epoch_btjd=.7,duration_hours=4.8,snr=30.,transits=8)
        result={'tic':'123','star':{'ra':100.,'dec':20.,'gaia_id':'123','gaia_release':'Gaia DR2'},'candidates':[candidate],'products':[{'sector':1}]}
        with tempfile.TemporaryDirectory() as tmp, patch('app.discovery.pixels.request_bytes',return_value=archive.getvalue()) as network:
            first=pixel_review(result,1,1,directory=Path(tmp),neighbors=[{'source_id':'123','ra':100.,'dec':20.}])
            second=pixel_review(result,1,1,directory=Path(tmp))
            self.assertEqual(network.call_count,1)
            self.assertEqual(first['sha256'],hashlib.sha256(content).hexdigest())
            self.assertEqual(first['sha256'],second['sha256'])
            self.assertTrue((Path(tmp)/first['pixel_file']).exists())
            self.assertEqual(first['source_attribution']['status'],'unresolved')
            self.assertFalse(first['source_attribution']['neighbors'][0]['is_target'])


class PhysicalModelTests(unittest.TestCase):
    def test_missing_stellar_inputs_remain_unresolved(self):
        from app.discovery.validation import fit_physical_transit
        answer=fit_physical_transit(None,{}, {})
        self.assertEqual(answer['status'],'unresolved')
        self.assertFalse(answer['validated'])

    def test_exposure_integrated_model_recovers_injected_radius_without_validation(self):
        from app.discovery.validation import fit_physical_transit
        from app.discovery.reports import stellar_inputs
        from astropy.constants import G, M_sun, R_sun
        import batman
        star=dict(teff=5500.,logg=4.5,mass=1.,radius=1.)
        stellar=stellar_inputs(star)
        t=np.arange(0,10,10/1440);period=2.3;epoch=.7
        p=batman.TransitParams();p.t0=epoch;p.per=period;p.rp=.05
        p.a=(G.value*M_sun.value*(period*86400)**2/(4*np.pi**2))**(1/3)/R_sun.value
        p.inc=89.;p.ecc=0.;p.w=90.;p.u=[stellar['u1'],stellar['u2']];p.limb_dark='quadratic'
        flux=batman.TransitModel(p,t,supersample_factor=7,exp_time=10/1440).light_curve(p)
        data=np.zeros(len(t),dtype=[(name,'f8') for name in ('time_btjd','detrended_normalized','flux_error','sector')])
        data['time_btjd']=t;data['detrended_normalized']=flux;data['flux_error']=.0001;data['sector']=1
        candidate=dict(rank=1,period_days=period,epoch_btjd=epoch,duration_hours=3.,depth_ppm=2500.)
        answer=fit_physical_transit(data,candidate,star)
        self.assertEqual(answer['status'],'fitted_for_review')
        self.assertAlmostEqual(answer['radius_ratio'],.05,places=3)
        self.assertFalse(answer['validated'])

class PublishedIndexTests(unittest.TestCase):
    def test_explicit_retry_recovers_failed_publication_index_with_shared_cooldown(self):
        from app.discovery import archive, novelty
        import tempfile
        from pathlib import Path
        from contextlib import nullcontext
        with tempfile.TemporaryDirectory() as temp, patch.object(archive, 'root', return_value=Path(temp)), patch('app.discovery.network.file_lock', return_value=nullcontext()):
            with patch.object(novelty.time, 'time', return_value=100000), patch.object(novelty, '_download_published_catalogs', return_value=([], [{'source': 'RAVEN', 'status': 'unavailable'}])):
                novelty.published_signals('123')
            with patch.object(novelty.time, 'time', return_value=100030), archive.retry_failed_catalogs(), patch.object(novelty, '_download_published_catalogs') as fetch:
                novelty.published_signals('123')
                fetch.assert_not_called()
            with patch.object(novelty.time, 'time', return_value=100061), archive.retry_failed_catalogs(), patch.object(novelty, '_download_published_catalogs', return_value=([], [{'source': 'RAVEN', 'status': 'checked'}])) as fetch:
                _, checks = novelty.published_signals('123')
                novelty.published_signals('123')
                self.assertEqual(checks[0]['status'], 'checked')
                fetch.assert_called_once()

    def test_target_lookup_uses_atomic_index_and_preserves_outage_status(self):
        import tempfile
        from pathlib import Path
        from contextlib import nullcontext
        from app.discovery.novelty import published_signals, published_catalogs
        rows=[{'tic':str(i),'source':'T16','name':f'T16 {i}','period':float(i+1)} for i in range(500)]
        checks=[{'source':'T16','status':'stale','snapshot_sha256':'a'*64}]
        with tempfile.TemporaryDirectory() as temp, patch('app.discovery.archive.root',return_value=Path(temp)), patch('app.discovery.network.file_lock',return_value=nullcontext()), patch('app.discovery.novelty._download_published_catalogs',return_value=(rows,checks)) as load:
            first,check=published_signals('123')
            second,_=published_signals('499')
            all_rows,_=published_catalogs()
            self.assertEqual(load.call_count,1)
            self.assertEqual(len(first),1)
            self.assertEqual(second[0]['tic'],'499')
            self.assertEqual(check[0]['status'],'stale')
            self.assertEqual(len(all_rows),500)

class SourceAwareAdapterTests(unittest.TestCase):
    def test_missing_evidence_produces_requirements_not_probability(self):
        from app.discovery.validation import source_aware_validation
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            result=source_aware_validation(tmp,{'tic':'123','products':[]}, {'rank':1,'period_days':3.,'epoch_btjd':1.}, None, {})
            self.assertEqual(result['status'],'unresolved')
            self.assertTrue(result['requirements'])
            self.assertNotIn('FPP_mean',result)

    def test_published_api_depth_units_repeats_and_provenance(self):
        from app.discovery.validation import source_aware_validation
        import tempfile, hashlib, pandas as pd
        from pathlib import Path
        class Engine:
            def __init__(self,**kwargs):
                self.stars=pd.DataFrame({'ID':[123]});self.depth=None;self.calls=[]
            def calc_depths(self,**kwargs):self.depth=kwargs['tdepth']
            def calc_probs(self,**kwargs):
                self.calls.append(kwargs);self.FPP=.01+np.random.uniform(0,.001);self.NFPP=.001
                self.probs=pd.DataFrame({'scenario':['TP','BEB'],'prob':[.99,.01]})
        engine=Engine()
        t=np.arange(0,12,.001);data=np.zeros(len(t),dtype=[(n,'f8') for n in ['time_btjd','detrended_normalized','flux_error','sector']])
        data['time_btjd']=t;data['detrended_normalized']=1.;data['flux_error']=.001;data['sector']=1
        candidate={'rank':1,'period_days':3.,'epoch_btjd':1.,'duration_hours':3.,'depth_ppm':5000.,'source_attribution':{'gaia_status':'checked'}}
        result={'tic':'123','star':{'ra':100.,'dec':20.},'products':[{'sector':1,'cadence_seconds':120.,'aperture_pixels':[[1,2],[2,2]]},{'sector':2,'cadence_seconds':1800.}],'candidates':[candidate]}
        with tempfile.TemporaryDirectory() as tmp:
            background=Path(tmp)/'background.csv';background.write_text('retained test background')
            config={'target_tic':'123','trilegal_sky_region':{'ra_degrees':100.,'dec_degrees':20.,'radius_degrees':.1,'coordinate_frame':'ICRS'},'enabled':True,'prior_mode':'published','trilegal_file':str(background),'trilegal_sha256':hashlib.sha256(background.read_bytes()).hexdigest(),'source_completeness_reviewed':True,'repeats':3,'draws':10000}
            with patch('app.discovery.network.global_slot'):
                answer=source_aware_validation(tmp,result,candidate,data,config,target_factory=lambda **kwargs:engine)
            self.assertEqual(answer['status'],'computed_for_review')
            self.assertAlmostEqual(engine.depth,.005)
            self.assertEqual(len(engine.calls),3)
            self.assertTrue(all(c['drop_scenario']==[] and c['parallel'] is False for c in engine.calls))
            self.assertEqual(len(answer['replicates']),3)
            self.assertGreater(answer['FPP_std'],0)
            self.assertFalse(answer['validated'])
            self.assertTrue((Path(tmp)/'validation-123-1-replicates.json').exists())


class ReferenceGuardTests(unittest.TestCase):
    def setUp(self):
        self.curves = [{'sector': np.full(300, s), 'time': np.arange(300)/100 + offset} for s, offset in [(1, 0), (20, 700)]]
        self.options = {'period_min':.5, 'period_max':15., 'trend_days':2., 'reference_sectors':[1]}

    def lane(self, curves, *args, **kwargs):
        time = np.concatenate([c['time'] for c in curves])
        sectors = np.concatenate([c['sector'] for c in curves])
        return {'algorithm':'reference-test', 'columns':['time_btjd','sector'], 'csv_data':zip(time,sectors),
                'candidates':[{'rank':1,'period_days':3.,'epoch_btjd':1.,'duration_hours':2.,'snr':12.,'flags':['original evidence']}],
                'searched_period_days':[.5,15.], 'trial_periods':100, 'search_policy':{}, 'cadences':len(time)}

    def test_enhanced_failure_retains_completed_seed_reference(self):
        from app.discovery.science import search
        from app.discovery.archive import ArchiveError
        with patch('app.discovery.legacy_search.search',side_effect=self.lane) as reference, patch('app.discovery.search_cache.cached_enhanced_search',side_effect=ArchiveError('grid budget')):
            answer = search(self.curves,{},self.options,lambda *_:None)
        self.assertEqual(len(reference.call_args.args[0]),1)
        self.assertEqual(answer['candidates'][0]['flags'],['original evidence'])
        self.assertEqual(answer['analysis_lanes']['enhanced']['status'],'failed')
        self.assertEqual(answer['reference_covered_sectors'],[1])
        self.assertEqual(answer['enhanced_covered_sectors'],[])
        self.assertEqual(set(answer['lane_data']['baseline']['rows'][:,1]),{1})

    def test_expanded_baseline_span_preserves_seed_photons_and_all_enhanced_data(self):
        from app.discovery.science import search
        with patch('app.discovery.legacy_search.search',side_effect=self.lane), patch('app.discovery.search_cache.cached_enhanced_search',side_effect=self.lane):
            answer = search(self.curves,{},self.options,lambda *_:None)
        self.assertEqual(set(answer['lane_data']['baseline']['rows'][:,1]),{1})
        self.assertEqual(set(answer['lane_data']['enhanced']['rows'][:,1]),{1,20})
        self.assertEqual(answer['reference_covered_sectors'],[1])
        self.assertEqual(answer['enhanced_covered_sectors'],[1,20])
        self.assertEqual(len(answer['candidates']),1)
        self.assertEqual(len(answer['candidates'][0]['alternative_search_evidence']),1)

class GaiaIdentityTests(unittest.TestCase):
    def setUp(self):
        self.star={'gaia_release':'Gaia DR2','gaia_id':'111'}
        self.header=b'dr2_source_id,dr3_source_id,angular_distance,magnitude_difference,proper_motion_propagation\n'

    def test_only_bidirectionally_unique_official_association_is_used(self):
        from app.discovery.pixels import gaia_identity
        row=self.header+b'111,222,12,.01,true\n'
        with patch('app.discovery.pixels.cached_json',side_effect=lambda key,ttl,loader:loader()), patch('app.discovery.pixels.request_bytes',side_effect=[row,row]) as request:
            identity=gaia_identity(self.star)
        self.assertEqual(identity['gaia_dr3_id'],'222')
        self.assertEqual(identity['status'],'matched')
        self.assertEqual(len(identity['evidence']),2)
        self.assertEqual(len(identity['evidence'][0]['sha256']),64)
        self.assertIn('dr3_source_id=222',request.call_args.kwargs['data']['QUERY'])

    def test_one_to_many_many_to_one_and_outage_remain_unresolved(self):
        from app.discovery.pixels import gaia_identity
        from app.discovery.archive import ArchiveError
        one=self.header+b'111,222,12,.01,true\n'
        split=self.header+b'111,222,12,.01,true\n111,333,20,.02,true\n'
        merged=self.header+b'111,222,12,.01,true\n333,222,20,.02,true\n'
        # An outage means both the ESA archive and the ARI mirror fail.
        for responses in ([split],[one,merged],[ArchiveError('unavailable')]*2):
            with patch('app.discovery.pixels.cached_json',side_effect=lambda key,ttl,loader:loader()), patch('app.discovery.pixels.request_bytes',side_effect=responses):
                identity=gaia_identity(self.star)
            self.assertEqual(identity['status'],'unresolved')
            self.assertNotIn('gaia_dr3_id',identity)


class BoundedCombinedCoverageTests(unittest.TestCase):
    def test_multi_year_request_searches_richest_feasible_window_without_coarsening(self):
        from app.discovery.science import bounded_combined_curves, search
        curves=[{'time':np.arange(0,27,2/1440)+start,'sector':np.full(len(np.arange(0,27,2/1440)),sector)} for sector,start in [(1,0),(70,2000),(71,2027),(72,2054)]]
        options={'period_min':.5,'period_max':15.,'trend_days':2.,'reference_sectors':[1]}
        selected,coverage=bounded_combined_curves(curves,options)
        self.assertEqual(coverage['selected_sectors'],[70,71,72])
        self.assertEqual(coverage['omitted_sectors'],[1])
        with patch('app.discovery.legacy_search.search',side_effect=ReferenceGuardTests().lane), patch('app.discovery.search_cache.cached_enhanced_search',side_effect=ReferenceGuardTests().lane):
            answer=search(curves,{},options,lambda *_:None)
        self.assertEqual(answer['reference_covered_sectors'],[1])
        self.assertEqual(answer['enhanced_covered_sectors'],[70,71,72])
        self.assertEqual(set(answer['lane_data']['baseline']['rows'][:,1]),{1})
        self.assertEqual(set(answer['lane_data']['enhanced']['rows'][:,1]),{70,71,72})

class ConditionalSourceTemplateTests(unittest.TestCase):
    def test_inverse_variance_templates_separate_target_and_neighbor_without_validation(self):
        from app.discovery.source_models import fit_source_templates
        yy,xx=np.indices((9,9));target=[3.2,4.1];neighbor=[5.2,4.1]
        def shape(position):
            value=np.exp(-((xx-position[0])**2+(yy-position[1])**2)/(2*.75**2));return value/value.sum()
        a,b=shape(target),shape(neighbor);rng=np.random.default_rng(190)
        for position,template,expected in [(target,a,'target'),(neighbor,b,'neighbor')]:
            images=20*template+rng.normal(0,.05,(8,9,9))
            summary={'mean':100+1000*a+500*b+xx,'difference':images.mean(axis=0),'uncertainty':np.full((9,9),.05/np.sqrt(8)),'event_differences':images}
            result=fit_source_templates(summary,target,[{'source_id':'neighbor','pixel':neighbor}])
            self.assertEqual(result['status'],'diagnostic_only')
            self.assertEqual(result['preferred_source'],expected)
            self.assertFalse(result['validated'])
            self.assertEqual(result['source_validation'],'unresolved')
            self.assertGreater(next(s for s in result['sources'] if s['source_id']==expected)['bootstrap_dominant_fraction'],.95)
            self.assertEqual(np.shape(result['conditional_amplitude_covariance']),(2,2))

    def test_overlapping_catalog_identity_is_unresolved(self):
        from app.discovery.source_models import fit_source_templates
        summary={'mean':np.ones((9,9)),'difference':np.ones((9,9)),'uncertainty':np.ones((9,9))}
        result=fit_source_templates(summary,[4,4],[{'source_id':'unknown-target','pixel':[4,4]}])
        self.assertEqual(result['status'],'unresolved')

class JointCoverageProtectionTests(unittest.TestCase):
    def test_older_reference_sector_is_loaded_once_and_error_scale_is_recovered(self):
        import tempfile
        from pathlib import Path
        from app.discovery.cadence import write_table
        from app.discovery.joint import load_saved
        columns=['time_btjd','corrected_normalized','detrended_normalized','flux_error','sector']
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)
            write_table(path/'curve-123.npz',columns,[[2000,1.2,1,.001,70],[2001,1.2,1,.001,70]],{})
            write_table(path/'curve-123-baseline.npz',columns,[[1,1.1,1,.001,1],[2,1.1,1,.001,1],[2000,1.2,1,.001,70]],{})
            curves,inputs=load_saved(path,{'tic':'123'})
        self.assertEqual(sorted(c['sector'] for c in curves),[1,70])
        self.assertEqual(len(next(c for c in curves if c['sector']==70)['time']),2)
        np.testing.assert_allclose(next(c for c in curves if c['sector']==1)['error'],.0011)
        self.assertEqual(len(inputs),2)

    def test_joint_alias_mask_cannot_erase_all_target_transits(self):
        from app.discovery.joint import prepare
        from app.discovery.science import phase
        t=np.arange(0,15,.01);p=3.;epoch=1.;duration=.15
        f=1-.01*(abs(phase(t,p,epoch))<duration/2)
        candidate={'period_days':p,'epoch_btjd':epoch,'duration_hours':duration*24}
        alias={'period_days':p*2,'epoch_btjd':epoch,'duration_hours':duration*48}
        tx,fy,*_=prepare([{'time':t,'flux':f,'error':np.full(len(t),.001),'sector':1}],candidate,excluded=[alias])
        self.assertTrue(np.any((abs(phase(tx,p*2,epoch))<duration/2)&(fy<.995)))
