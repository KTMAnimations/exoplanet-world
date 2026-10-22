from pathlib import Path
import json
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

from app.discovery.archive import ArchiveError, atomic_json
from app.discovery.manager import DiscoveryManager
from app.discovery import survey
from app.discovery.reports import threshold_audit


class SurveyTests(unittest.TestCase):
    def setUp(self):
        stellar = patch('app.discovery.survey.star_details',return_value={})
        stellar.start(); self.addCleanup(stellar.stop)
        self.tmp = tempfile.TemporaryDirectory()
        self.env = patch.dict('os.environ', {'EXORELAY_WORK_ROOT': self.tmp.name})
        self.env.start()
        self.inventory = patch('app.discovery.survey.released_sectors', return_value={'sectors': [1]})
        self.sources = patch('app.discovery.survey.SURVEY_SOURCES', ('SPOC',))
        self.inventory.start(); self.sources.start()
        self.owner = uuid4()
        self.manager = DiscoveryManager()
        self.row = {'target_name': '123', 'sequence_number': 1, 'provenance_name': 'SPOC', 'dataURL': 'mast:TESS/product/example_lc.fits'}

    def tearDown(self):
        self.inventory.stop(); self.sources.stop()
        self.env.stop()
        self.tmp.cleanup()

    def complete(self, job):
        p = self.manager.directory(self.owner, job['id'])
        atomic_json(p / 'result-123.json', {'tic': '123', 'candidates': [{'rank': 1, 'period_days': 3, 'depth_ppm': 1000, 'transits': 4, 'matches': [], 'vetting': {'status': 'clear', 'reason': 'Flux only'}}]})
        raw = self.manager.read(self.owner, job['id']);raw.update(state='complete', message='Screened')
        atomic_json(p / 'job.json', raw)

    def test_enumerates_without_a_target_and_deduplicates_extractors(self):
        survey.control(self.manager, self.owner, 'start', uuid4())
        with patch('app.discovery.survey.observations', return_value={'data': [self.row, self.row], 'paging': {'pagesFiltered': 2}}) as fetch:
            survey.advance(self.manager)
        self.assertEqual(fetch.call_args.kwargs['source'], 'SPOC')
        self.assertEqual(fetch.call_args.kwargs['sector'], 1)
        self.assertNotIn('tic', fetch.call_args.kwargs)
        self.assertEqual(len(survey.read(self.owner)['pending']), 1)
        survey.advance(self.manager)
        jobs = self.manager.list(self.owner)
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0]['targets'], ['123'])
        self.complete(jobs[0])
        with patch('app.discovery.survey.observations', return_value={'data': [], 'paging': {'pagesFiltered': 2}}):
            survey.advance(self.manager)
        survey.advance(self.manager)
        state = survey.status(self.owner)
        self.assertEqual(state['screened'], 1)
        self.assertEqual(state['entries'][0]['signals'][0]['status'], 'review')
        self.assertEqual(state['state'], 'waiting')

    def test_fresh_manifest_prefetches_one_stellar_batch_reused_by_next_search(self):
        from app.discovery import archive
        survey.control(self.manager,self.owner,'start')
        rows=[{**self.row,'target_name':str(i),'dataURL':f'mast:TESS/product/{i}_lc.fits'} for i in range(1000,1150)]
        def lookup(service,params,**kwargs):
            self.assertEqual(service,'Mast.Catalogs.Filtered.Tic')
            ids=params['filters'][0]['values']
            self.assertEqual(len(ids),100)
            return {'data':[{'ID':tic,'rad':.5 if tic=='1001' else 1.2} for tic in ids]}
        with patch('app.discovery.survey.released_sectors',return_value={'sectors':[1]}), patch('app.discovery.survey.observations',return_value={'data':rows}), patch('app.discovery.survey.star_details',wraps=archive.star_details) as batch, patch('app.discovery.archive.mast',side_effect=lookup) as fetch:
            survey.advance(self.manager)
            self.assertEqual(batch.call_count,1)
            self.assertEqual(fetch.call_count,1)
            self.assertEqual(survey.read(self.owner)['pending'][0]['tic'],'1001')
            survey.advance(self.manager)
            job=self.manager.list(self.owner)[0]
            self.assertEqual(job['targets'],['1001'])
            self.assertEqual(archive.star_details(job['targets'])['1001']['radius'],.5)
            self.assertEqual(fetch.call_count,1)
            self.assertEqual(batch.call_count,1)

    def test_stellar_outage_is_bounded_and_stopping_skips_prefetch(self):
        targets=[{'tic':'123'}]
        with patch('app.discovery.survey.star_details',side_effect=ArchiveError('offline')) as fetch:
            state=survey.prefetch_stellar_batch(self.manager,targets,{})
            self.assertEqual(state['stellar_prefetch']['status'],'unavailable')
            retry=survey.prefetch_stellar_batch(self.manager,targets,state)
            self.assertEqual(retry['stellar_prefetch']['status'],'backoff')
            self.assertEqual(fetch.call_count,1)
            self.manager.stopping.set()
            self.assertEqual(survey.prefetch_stellar_batch(self.manager,targets,{}),{})
            self.assertEqual(fetch.call_count,1)

    def test_last_page_finishes_then_waits_and_does_not_repeat_successes(self):
        survey.control(self.manager, self.owner, 'start', uuid4())
        with patch('app.discovery.survey.observations', return_value={'data': [self.row], 'paging': {'pagesFiltered': 1}}):
            survey.advance(self.manager)
        survey.advance(self.manager)
        self.complete(self.manager.list(self.owner)[0])
        survey.advance(self.manager)
        self.assertEqual(survey.read(self.owner)['state'], 'waiting')
        self.assertFalse(survey.read(self.owner).get('wait_after_page'))
        survey.control(self.manager, self.owner, 'start', uuid4())
        with patch('app.discovery.survey.observations', return_value={'data': [self.row], 'paging': {'pagesFiltered': 1}}):
            survey.advance(self.manager)
        survey.advance(self.manager)
        self.assertEqual(len(self.manager.list(self.owner)), 1)
        survey.advance(self.manager)
        self.assertEqual(survey.read(self.owner)['state'], 'waiting')

    def test_pause_survives_restart_and_does_not_launch_work(self):
        survey.control(self.manager, self.owner, 'start', uuid4())
        survey.control(self.manager, self.owner, 'pause')
        with patch('app.discovery.survey.observations') as fetch:
            survey.advance(DiscoveryManager())
        fetch.assert_not_called()
        self.assertEqual(survey.status(self.owner)['state'], 'paused')
        self.assertFalse(survey.status(uuid4())['enabled'])

    def test_pause_during_network_enumeration_is_honored(self):
        survey.control(self.manager, self.owner, 'start', uuid4())
        def fetch(**kwargs):
            survey.control(self.manager, self.owner, 'pause')
            return {'data': [self.row]}
        with patch('app.discovery.survey.observations', side_effect=fetch):
            survey.advance(self.manager)
        self.assertEqual(survey.read(self.owner)['state'], 'paused')
        self.assertEqual(self.manager.list(self.owner), [])

    def test_current_star_reaches_results_while_survey_is_paused(self):
        survey.control(self.manager, self.owner, 'start', uuid4())
        with patch('app.discovery.survey.observations', return_value={'data': [self.row]}):
            survey.advance(self.manager)
        survey.advance(self.manager)
        job = self.manager.list(self.owner)[0]
        survey.control(self.manager, self.owner, 'pause')
        self.complete(job)
        with patch('app.discovery.survey.observations') as fetch:
            survey.advance(self.manager)
            survey.advance(self.manager)
        fetch.assert_not_called()
        state = survey.status(self.owner)
        self.assertEqual((state['state'], state['screened'], state['total']), ('paused', 1, 1))
        self.assertIsNone(state['active_job'])
        self.assertEqual(len(self.manager.list(self.owner)), 1)

    def test_saved_review_changes_queue_without_erasing_automated_evidence(self):
        survey.control(self.manager, self.owner, 'start', uuid4())
        with patch('app.discovery.survey.observations', return_value={'data': [self.row]}):
            survey.advance(self.manager)
        survey.advance(self.manager)
        job = self.manager.list(self.owner)[0]
        self.complete(job)
        survey.control(self.manager, self.owner, 'pause')
        survey.advance(self.manager)
        for disposition, count in [('rejected', 0), ('known', 0), ('follow-up', 1), ('unreviewed', 1)]:
            self.manager.save(self.owner, job['id'], '123', 1, disposition, 'Audit test')
            self.assertEqual(survey.status(self.owner, view='review')['matching'], count)
            signal = survey.status(self.owner)['entries'][0]['signals'][0]
            self.assertEqual(signal['status'], 'review')
            self.assertEqual(signal['review']['disposition'], disposition)
        self.assertEqual(survey.status(uuid4())['total'], 1)
        self.assertEqual(survey.status(uuid4())['entries'][0]['signals'][0]['review'], {})

    def test_archive_outage_preserves_cursor_and_retries_later(self):
        survey.control(self.manager, self.owner, 'start', uuid4())
        with patch('app.discovery.survey.observations', side_effect=ArchiveError('offline')):
            survey.advance(self.manager)
        state = survey.read(self.owner)
        self.assertEqual(state['page'], 1)
        self.assertEqual(state['state'], 'waiting')
        self.assertGreater(state['next_check'], 0)

    def test_storage_pause_is_recoverable_without_discarding_target(self):
        survey.control(self.manager, self.owner, 'start', uuid4())
        with patch('app.discovery.survey.observations', return_value={'data': [self.row]}):
            survey.advance(self.manager)
        with patch.object(self.manager, 'create', side_effect=ValueError('storage full')):
            survey.advance(self.manager)
        self.assertEqual(survey.read(self.owner)['state'], 'waiting')
        self.assertEqual(survey.read(self.owner)['pending'][0]['tic'], '123')

    def test_missing_vetting_metrics_never_silently_pass(self):
        checks, thresholds = threshold_audit({})
        self.assertTrue(all(check['status'] != 'clear' for check in checks))
        self.assertTrue(all(check['missing_metrics'] for check in checks))
        self.assertEqual(thresholds['MES'], 6.2)

    def test_failed_checks_and_known_signals_are_retained_in_audit(self):
        job = {'results': [{'tic': '123', 'candidates': [{'rank': 1, 'period_days': 3, 'depth_ppm': 1000, 'transits': 4, 'matches': [], 'vetting': {'status': 'concern', 'checks': [{'status': 'concern', 'description': 'secondary eclipse'}]}}]}]}
        self.assertEqual(survey.summarize(job)[0]['status'], 'concern')
        job['results'][0]['candidates'][0]['matches'] = [{'name': 'known'}]
        self.assertEqual(survey.summarize(job)[0]['status'], 'known')

    def test_shortlist_requires_complete_catalog_checks_and_preserves_overrides(self):
        signal = {'status': 'review', 'flux_status': 'clear', 'catalog_status': 'incomplete'}
        self.assertEqual(survey.signal_group(signal), 'incomplete')
        signal['catalog_status'] = 'checked'
        self.assertEqual(survey.signal_group(signal), 'shortlist')
        signal['status'] = 'concern'
        self.assertEqual(survey.signal_group(signal), 'screened')
        signal['review'] = {'disposition': 'follow-up'}
        self.assertEqual(survey.signal_group(signal), 'shortlist')
        self.assertEqual(signal['status'], 'concern')
        signal['review'] = {'disposition': 'known'}
        self.assertEqual(survey.signal_group(signal), 'reported')
        signal['review'] = {'disposition': 'rejected'}
        self.assertEqual(survey.signal_group(signal), 'screened')

    def test_group_counts_cover_all_pages_and_only_the_current_account(self):
        for number in range(35):
            signals = [
                {'status': 'review', 'flux_status': 'clear', 'catalog_status': 'checked'},
                {'status': 'review', 'flux_status': 'not_evaluated', 'catalog_status': 'checked'},
                {'status': 'concern', 'catalog_status': 'checked'},
                {'status': 'known', 'catalog_status': 'checked'},
            ]
            atomic_json(survey.directory(self.owner) / 'entries' / f'{number}.json', {'state': 'complete', 'signals': signals})
        first = survey.status(self.owner, view='shortlist')
        second = survey.status(self.owner, page=2, view='shortlist')
        self.assertEqual(first['counts'], dict.fromkeys(survey.RESULT_GROUPS, 35))
        self.assertEqual(first['counts'], second['counts'])
        self.assertEqual((len(first['entries']), len(second['entries'])), (30, 5))
        self.assertEqual(survey.status(uuid4())['counts'], dict.fromkeys(survey.RESULT_GROUPS, 0))

    def test_legacy_groups_read_original_catalog_evidence_without_rewriting_it(self):
        job = self.manager.create(self.owner, {'targets': ['123'], 'sectors': [1], 'source': 'auto'})
        self.complete(job)
        result_path = self.manager.directory(self.owner, job['id']) / 'result-123.json'
        result = json.loads(result_path.read_text())
        result['known'] = {'checks': [{'status': 'checked'}]}
        atomic_json(result_path, result)
        signals = survey.summarize(self.manager.status(self.owner, job['id']))
        signals[0].pop('catalog_status')
        entry_path = survey.directory(self.owner) / 'entries' / 'legacy.json'
        atomic_json(entry_path, {'tic': '123', 'job_id': job['id'], 'state': 'complete', 'signals': signals})
        original_entry, original_result = entry_path.read_bytes(), result_path.read_bytes()
        self.assertEqual(survey.status(self.owner, view='shortlist')['counts']['shortlist'], 1)
        self.assertEqual(entry_path.read_bytes(), original_entry)
        self.assertEqual(result_path.read_bytes(), original_result)

    def test_activity_distinguishes_user_pause_resource_wait_and_running_work(self):
        state = {'state': 'running', 'active_search': {'state': 'running'}}
        self.assertEqual(survey.activity(self.manager, state)['state'], 'processing')
        state['state'] = 'paused'
        self.assertTrue(survey.activity(self.manager, state)['pause_after_current'])
        self.assertEqual(survey.activity(self.manager, state)['state'], 'processing')
        self.manager.blocked_by_observations = True
        self.assertEqual(survey.activity(self.manager, state)['state'], 'waiting_for_observations')
        state.pop('active_search')
        self.assertEqual(survey.activity(self.manager, state)['state'], 'paused')
        self.manager.blocked_by_observations = False
        self.manager.current = (str(uuid4()), str(uuid4()))
        state['state'] = 'running'
        self.assertEqual(survey.activity(self.manager, state), {'state': 'queued', 'pause_after_current': False})

    def test_accounts_share_one_public_star_job_and_one_pause_stops_everyone(self):
        other = uuid4()
        survey.control(self.manager, self.owner, 'start', uuid4())
        survey.control(self.manager, other, 'start', uuid4())
        with patch('app.discovery.survey.observations', return_value={'data': [self.row]}):
            for _ in range(4):
                survey.advance(self.manager)
        mine, theirs = self.manager.list(self.owner)[0], self.manager.list(other)[0]
        self.assertEqual(mine['targets'], theirs['targets'])
        self.assertEqual(mine['id'], theirs['id'])
        self.assertEqual(len(self.manager.all_jobs()), 1)
        survey.control(self.manager, self.owner, 'pause')
        self.assertEqual(survey.status(other)['state'], 'paused')
        self.assertFalse(survey.status(other)['enabled'])

    def test_fixed_ephemeris_measurement_recovers_an_unused_sector_without_refitting(self):
        import numpy as np
        from app.discovery.followup import measure
        time = np.arange(300, 320, .02)
        flux = np.ones(len(time))
        flux[np.abs((time - .6 + 1.6) % 3.2 - 1.6) < .06] -= .006
        curve = {'time': time, 'flux': flux, 'error': np.full(len(time), .0005), 'sector': np.full(len(time), 12)}
        candidate = {'period_days': 3.2, 'epoch_btjd': .6, 'duration_hours': 2.88}
        result = measure(curve, candidate)
        self.assertFalse(result['refit'])
        self.assertEqual(result['period_days'], 3.2)
        self.assertAlmostEqual(result['stats']['depth'][0], .006, delta=.0002)

    def test_new_data_watch_runs_without_waiting_for_archive_sweep(self):
        import time
        survey.control(self.manager, self.owner, 'start', uuid4())
        job = self.manager.create(self.owner, {'targets': ['123'], 'sectors': [1], 'source': 'auto'})
        self.complete(job)
        entry = {'tic': '123', 'sector': 1, 'job_id': job['id'], 'completed_at': time.time() - 90000,
                 'signals': [{'status': 'review'}]}
        key = survey.entry_key('123', 1)
        atomic_json(survey.directory(self.owner) / 'entries' / f'{key}.json', entry)
        row = {**self.row, 'sequence_number': 2}
        with patch('app.discovery.survey.observations', return_value={'data': [self.row, row]}):
            survey.watch_new_data(self.manager)
        updated = survey.status(self.owner)['entries'][0]
        self.assertEqual(updated['new_sectors'], [2])
        self.assertEqual(updated['watch_status'], 'checked')

    def test_new_data_watch_does_not_overwrite_concurrent_review(self):
        import time
        survey.control(self.manager, self.owner, 'start', uuid4())
        job = self.manager.create(self.owner, {'targets': ['123'], 'sectors': [1], 'source': 'auto', 'survey': True})
        self.complete(job)
        entry_path = survey.directory(self.owner) / 'entries' / f"{survey.entry_key('123', 1)}.json"
        atomic_json(entry_path, {'tic': '123', 'sector': 1, 'job_id': job['id'], 'completed_at': time.time()-90000,
                                'signals': survey.summarize(self.manager.status(self.owner, job['id']))})
        def fetch(*args, **kwargs):
            self.manager.save(self.owner, job['id'], '123', 1, 'rejected', 'Reviewed while checking data')
            return {'data': [self.row]}
        with patch('app.discovery.survey.observations', side_effect=fetch):
            survey.watch_new_data(self.manager)
        self.assertEqual(survey.status(self.owner, view='review')['matching'], 0)
        self.assertEqual(json.loads(entry_path.read_text())['signals'][0]['review']['disposition'], 'rejected')

    def test_figure_and_survey_routes_are_private_and_owner_scoped(self):
        from fastapi import FastAPI, Header, HTTPException
        from fastapi.testclient import TestClient
        from app.discovery.api import router
        def authorize(authorization: str = Header(default='')):
            if authorization != 'Bearer test': raise HTTPException(401)
        app = FastAPI(); app.include_router(router(self.manager, authorize))
        client = TestClient(app)
        prefix = f'/discovery/{self.owner}'
        self.assertEqual(client.get(prefix+'/survey').status_code, 401)
        self.assertEqual(client.post(prefix+'/survey',json={'action':'start', 'client_id':str(uuid4())}).status_code, 401)
        client.headers['Authorization'] = 'Bearer test'
        self.assertEqual(client.post(prefix+'/survey',json={'action':'start', 'client_id':str(uuid4())}).status_code, 200)
        self.assertTrue(client.get(f'/discovery/{uuid4()}/survey').json()['enabled'])
        job = self.manager.create(self.owner, {'targets':['123'],'sectors':[1],'source':'auto'})
        (self.manager.directory(self.owner,job['id'])/'figure-123-lightcurve.png').write_bytes(b'png')
        route = f"/jobs/{job['id']}/figures/figure-123-lightcurve.png"
        self.assertEqual(client.get(prefix+route).status_code, 200)
        self.assertEqual(client.get(f'/discovery/{uuid4()}'+route).status_code, 404)
        self.assertEqual(client.get(prefix+route.replace('figure-123-lightcurve.png','job.json')).status_code, 404)


    def test_native_reports_render_and_preserve_reproduction_source(self):
        import numpy as np
        from app.discovery.reports import build_reports
        output = Path(self.tmp.name)
        t = np.arange(0, 12, .02)
        f = 1 + np.random.default_rng(42).normal(0, .001, len(t)); f[np.abs((t - .6 + 1.6) % 3.2 - 1.6) < .06] -= .006
        np.savetxt(output/'curve-123.csv', np.column_stack([t,f,f,f,np.full(len(t),.001),np.ones(len(t)),np.ones(len(t))]),
                   delimiter=',', header='time_btjd,raw_normalized,corrected_normalized,detrended_normalized,flux_error,sector,included_in_search',comments='')
        result = {'tic':'123','star':{},'periodogram':[[2.,1.],[3.2,5.],[4.,2.]],
                  'candidates':[{'rank':1,'period_days':3.2,'epoch_bjd_tdb':2457000.6,'epoch_btjd':.6,'duration_hours':2.88}]}
        build_reports(output,result)
        figures = result['figures'] + result['candidates'][0]['figures']
        self.assertEqual(len(figures),3)
        for figure in figures:
            self.assertTrue((output/figure['file']).read_bytes().startswith(b'\x89PNG'))
        self.assertEqual(result['candidates'][0]['vetting']['status'],'not_evaluated')
        from app.discovery.evidence import bundle_files
        self.assertIn('source/app/discovery/reports.py', [name for _, name in bundle_files(output)])
        self.assertTrue(result['source_bundle']['sha256'])
        json.dumps(result,allow_nan=False)

    def test_native_transit_model_evaluates_a_physical_dip(self):
        import batman
        import numpy as np
        params = batman.TransitParams()
        params.t0 = 0.; params.per = 3.; params.rp = .1; params.a = 10.
        params.inc = 90.; params.ecc = 0.; params.w = 90.
        params.u = [.3, .2]; params.limb_dark = 'quadratic'
        times = np.array([-.2, 0., .2])
        flux = batman.TransitModel(params, times).light_curve(params)
        self.assertTrue(np.isfinite(flux).all())
        self.assertAlmostEqual(flux[0], 1.)
        self.assertAlmostEqual(flux[2], 1.)
        self.assertGreater(flux[1], .98)
        self.assertLess(flux[1], .995)

    def test_missing_stellar_properties_do_not_bypass_weak_signal_vetting(self):
        import numpy as np
        from app.discovery.reports import build_reports
        output = Path(self.tmp.name)
        t = np.arange(0, 12, .02)
        flux = 1 + np.random.default_rng(42).normal(0, .002, len(t))
        flux[np.abs((t - .6 + 1.6) % 3.2 - 1.6) < .06] -= .0001
        np.savetxt(output/'curve-123.csv', np.column_stack([t,flux,flux,flux,np.full(len(t),.002),np.ones(len(t)),np.ones(len(t))]),
                   delimiter=',', header='time_btjd,raw_normalized,corrected_normalized,detrended_normalized,flux_error,sector,included_in_search',comments='')
        result = {'tic':'123','star':{},'periodogram':[],
                  'candidates':[{'rank':1,'period_days':3.2,'epoch_bjd_tdb':2457000.6,'epoch_btjd':.6,'duration_hours':2.88}]}
        build_reports(output,result)
        vetting = result['candidates'][0]['vetting']
        self.assertEqual(vetting['status'],'concern')
        self.assertEqual(next(check['status'] for check in vetting['checks'] if check['test']=='weak'),'concern')
        self.assertEqual(next(check['status'] for check in vetting['checks'] if check['test']=='bad_fit'),'not_evaluated')
        self.assertTrue(any(check['status']=='not_evaluated' for check in vetting['checks']))
        self.assertEqual(vetting['validation_status'],'not_evaluated')
        self.assertNotIn('stellar_inputs',vetting)
        json.dumps(result,allow_nan=False)


if __name__ == '__main__':
    unittest.main()
