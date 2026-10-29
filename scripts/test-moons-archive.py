"""Metadata coverage and real FITS decoding without network-dependent unit tests."""
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
from astropy.io import fits

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'services/worker'))
from app.moons.store import Store, identity
from app.moons.cache import Cache
from app.moons import archive, kepler


def product(sector=1, pipeline='SPOC', exposure=120, obsid='1', version=1):
    if pipeline=='QLP':
        uri=f'mast:HLSP/qlp/s{sector:04d}/0000/0000/0000/0001/hlsp_qlp_tess_ffi_s{sector:04d}-0000000000000001_tess_v{version:02d}_llc.fits'
    elif pipeline=='TESS-SPOC':
        uri=f'mast:HLSP/tess-spoc/s{sector:04d}/target/0000/0000/0000/0001/hlsp_tess-spoc_tess_phot_0000000000000001-s{sector:04d}_tess_v{version}_lc.fits'
    else:
        suffix='a_fast-lc' if exposure==20 else 's_lc'
        uri=f'mast:TESS/product/tess2026001000000-s{sector:04d}-0000000000000001-0001-{suffix}.fits'
    return {'target_name':'1','sequence_number':sector,'provenance_name':pipeline,'t_exptime':exposure,'obsid':obsid,'dataURL':uri}


def fixture(pipeline='SPOC', tic=1, timesys='TDB'):
    t=np.arange(600)/720+2000
    raw=1000*(1+.002*np.sin(t*10))
    corrected=raw*(1-.01*(abs(t-2000.4)<.05))
    quality=np.zeros(len(t),dtype=np.int32)
    quality[1:11]=1
    flux='KSPSAP_FLUX' if pipeline=='QLP' else 'PDCSAP_FLUX'
    columns=[fits.Column(name='TIME',format='D',array=t),
             fits.Column(name=flux,format='D',array=corrected),
             fits.Column(name='QUALITY',format='J',array=quality)]
    if pipeline!='QLP':
        columns += [fits.Column(name='SAP_FLUX',format='D',array=raw),
                    fits.Column(name=flux+'_ERR',format='D',array=np.ones(len(t))*.1)]
    primary=fits.PrimaryHDU()
    primary.header['TICID']=tic
    primary.header['SECTOR']=1
    table=fits.BinTableHDU.from_columns(columns)
    table.header['TIMESYS']=timesys
    table.header['BJDREFI']=2457000
    table.header['TIMEUNIT']='d'
    output=io.BytesIO()
    fits.HDUList([primary,table]).writeto(output)
    return output.getvalue()


class MoonsArchive(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(prefix='moons-archive-')
        self.addCleanup(self.temp.cleanup)
        self.store=Store(Path(self.temp.name)/'moons')
        self.cache=Cache(self.store,budget_bytes=64*1024**2,free_bytes=0)

    def test_unusable_photometry_is_remembered_without_repeated_downloads(self):
        with fits.open(io.BytesIO(fixture())) as hdus:
            hdus[1].data['QUALITY'][:]=1
            output=io.BytesIO();hdus.writeto(output)
        item=archive.select_products([product()],'1')[0]
        self.cache.install(self.cache.reserve(item['product_key'],len(output.getvalue())),[output.getvalue()])
        from app.discovery.science import load_curve
        with patch('app.discovery.science.load_curve',wraps=load_curve) as decode:
            for _ in range(2):
                with self.assertRaises(archive.ArchiveError) as rejected:archive.prepare_product(self.cache,item)
                self.assertEqual(rejected.exception.failure_kind,'data_quality')
            self.assertEqual(decode.call_count,1)
        recorded=self.store.get_meta('input-rejection:'+archive.normalised_key(item))
        self.assertEqual(len(recorded['raw_sha256']),64)
        self.assertEqual(recorded['product_key'],item['product_key'])
        self.assertEqual(self.cache.summary()['reserved_bytes'],0)

    def test_complete_sector_inventory_prefers_pipeline_version_and_short_cadence(self):
        rows=[product(sector=i) for i in range(1,31)]
        rows += [product(exposure=20),product(pipeline='QLP'),product(pipeline='TESS-SPOC')]
        rows += [product(sector=31,pipeline='QLP',version=1),product(sector=31,pipeline='QLP',version=2)]
        chosen=archive.select_products(rows,'TIC 1')
        self.assertEqual(len(chosen),31)
        self.assertEqual(chosen[0]['t_exptime'],20)
        self.assertEqual(chosen[0]['provenance_name'],'SPOC')
        self.assertEqual(len(chosen[0]['alternatives']),3)
        self.assertIn('_v02_',chosen[-1]['dataURL'])
        self.assertEqual(len({p['product_key'] for p in chosen}),31)

    def test_rejects_unrelated_targets_and_untrusted_locations(self):
        rows=[{**product(),'target_name':'2'}, {**product(),'dataURL':'https://example.com/file_lc.fits'},
              {**product(),'dataURL':'mast:TESS/product/../private_lc.fits'}, {**product(),'sequence_number':1.2}]
        self.assertFalse(archive.select_products(rows,'1'))
        for row in rows:
            self.assertFalse(archive.valid_product(row,'1'))

    def test_paginated_metadata_is_complete_and_download_free(self):
        responses=[{'status':'COMPLETE','data':[product(sector=1)],'paging':{'pagesFiltered':2}},
                   {'status':'COMPLETE','data':[product(sector=99)],'paging':{'pagesFiltered':2}}]
        with patch.object(archive,'request_bytes',side_effect=[json.dumps(r).encode() for r in responses]) as request:
            result=archive.coverage(self.store,'1')
            self.assertEqual([p['sequence_number'] for p in result['products']],[1,99])
            self.assertEqual(request.call_count,2)
            self.assertEqual(archive.coverage(self.store,'1'),result)
            self.assertEqual(request.call_count,2)
        self.assertEqual(self.cache.summary()['stored_bytes'],0)

    def test_metadata_failure_does_not_publish_partial_coverage(self):
        responses=[{'status':'COMPLETE','data':[product()],'paging':{'pagesFiltered':2}},
                   {'status':'ERROR','data':[]}]
        with patch.object(archive,'request_bytes',side_effect=[json.dumps(r).encode() for r in responses]):
            with self.assertRaises(archive.ArchiveError):
                archive.coverage(self.store,'1')
        self.assertIsNone(self.store.get_meta('coverage:1'))

    def test_catalogue_keeps_missing_identity_and_preserves_results(self):
        rows=[{'pl_name':'Example b','hostname':'Example','tic_id':'TIC 1','pl_orbper':3},
              {'pl_name':'Unknown b','hostname':'Unknown','tic_id':None,'pl_orbper':None}]
        with patch.object(archive,'request_bytes',return_value=json.dumps(rows).encode()), patch.object(kepler,'names',return_value=({'Example b':'123'}, {'sha256':'test'})):
            archive.refresh_catalogue(self.store)
        target=self.store.targets(search='Example')['targets'][0]
        target['assessment']={'state':'insensitive','result_id':'retained'}
        self.store.upsert_targets([target])
        rows[0]['pl_orbper']=3.01
        with patch.object(archive,'request_bytes',return_value=json.dumps(rows).encode()), patch.object(kepler,'names',return_value=({'Example b':'123'}, {'sha256':'test'})):
            archive.refresh_catalogue(self.store,force=True)
        current=self.store.target(target['id'])
        self.assertEqual(current['assessment']['result_id'],'retained')
        self.assertTrue(current['assessment']['parameters_changed'])
        self.assertEqual(current['kepid'],'123')
        self.assertEqual(self.store.targets()['total'],2)
        self.assertEqual(archive.coverage(self.store,None)['state'],'identity-needed')

    def test_actual_fits_decoding_for_all_pipelines(self):
        for pipeline in archive.PIPELINES:
            with self.subTest(pipeline=pipeline):
                selected=archive.select_products([product(pipeline=pipeline)],'1')[0]
                data=fixture(pipeline)
                reservation=self.cache.reserve(selected['product_key'],len(data))
                self.cache.install(reservation,[data])
                result=archive.prepare_product(self.cache,selected)
                with self.cache.open(result['key']) as (stream,_,_):
                    with np.load(stream,allow_pickle=False) as saved:
                        metadata=json.loads(str(saved['metadata']))
                        self.assertEqual(len(saved['time']),590)
                        self.assertTrue(np.all(np.diff(saved['time'])>0))
                        self.assertTrue(np.all(np.isfinite(saved['error'])))
                        self.assertTrue(np.all(saved['error']>0))
                        self.assertEqual(metadata['exposure_seconds'],120)
                        self.assertEqual(metadata['raw_flux_available'],pipeline!='QLP')
                        self.assertEqual(metadata['estimated_errors'],590 if pipeline=='QLP' else 0)
                # The same star-sector input is reused for another planet.
                self.assertEqual(archive.prepare_product(self.cache,selected)['sha256'],result['sha256'])

    def test_wrong_fits_identity_does_not_become_a_science_input(self):
        for bad in [fixture(tic=2),fixture(timesys='UTC')]:
            with self.subTest(digest=identity(list(bad[:10]))):
                chosen=archive.select_products([product(obsid=str(len(bad))+str(bad[-1]))],'1')[0]
                # A fresh cache isolates the two corrupt archive scenarios.
                with tempfile.TemporaryDirectory(dir=self.temp.name) as directory:
                    cache=Cache(Store(directory),budget_bytes=64*1024**2,free_bytes=0)
                    reserved=cache.reserve(chosen['product_key'],len(bad))
                    cache.install(reserved,[bad])
                    with self.assertRaises(archive.ArchiveError):
                        archive.prepare_product(cache,chosen)
                    self.assertEqual(cache.summary()['reserved_bytes'],0)
                    self.assertFalse(cache.path(archive.normalised_key(chosen)).exists())

    def test_network_queue_wait_does_not_expire_input_reservations(self):
        now=[1000.]
        self.store.clock=lambda:now[0]
        selected=archive.select_products([product()],'1')[0]
        data=fixture()
        @contextmanager
        def queued_slot():
            self.assertEqual(self.cache.summary()['reserved_bytes'],0)
            now[0]+=240  # Longer than the cache reservation lifetime.
            yield
        @contextmanager
        def get(*args,**kwargs):
            yield SimpleNamespace(status_code=200,headers={'Content-Length':str(len(data))},iter_content=lambda _:iter([data]))
        with patch.object(archive,'network_slot',queued_slot),patch.object(archive,'session',return_value=SimpleNamespace(get=get)):
            prepared=archive.prepare_product(self.cache,selected)
        self.assertEqual(prepared['state'],'ready')
        self.assertEqual(self.cache.summary()['reserved_bytes'],0)
        self.assertGreater(prepared['bytes'],0)


if __name__=='__main__':
    unittest.main(verbosity=2)
