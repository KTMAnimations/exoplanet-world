"""Kepler identity, time conversion, sampling and bounded archive regression."""
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
from astropy.io import fits

spec=importlib.util.spec_from_file_location('archive_fixture',Path(__file__).with_name('test-moons-archive.py'))
fixture=importlib.util.module_from_spec(spec);spec.loader.exec_module(fixture)
from app.moons import kepler, archive
from app.moons.store import Store, identity
from app.moons.cache import Cache
from app.moons.coverage import sampling
from app.moons.measurements import load_curve,measure_curve


def product():
    result={'mission':'Kepler','quarter':1,'sequence_number':-2,'target_name':'11446443',
        'provenance_name':'Kepler','obsid':544538,'t_exptime':1765.5,
        'dataURL':'mast:KEPLER/url/missions/kepler/lightcurves/0114/011446443/kplr011446443-2009166043257_llc.fits'}
    result['product_key']=identity({k:result.get(k) for k in ('dataURL','obsid','sequence_number','provenance_name','t_exptime')})
    return result


class KeplerArchive(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name);self.store=Store(self.root/'ledger')
        self.cache=Cache(self.store,budget_bytes=64*1024**2,free_bytes=0)

    def file(self,*,identifier=11446443,quarter=1,timesys='TDB'):
        t=100.+np.arange(1000)*1765.5/86400
        # Genuine gap spanning an expected transit, separate from bad quality.
        t=t[(t<108)|(t>109)]
        quality=np.zeros(len(t),np.int32);quality[(t>102)&(t<103)]=1
        columns=[fits.Column(name='TIME',format='D',array=t),
            fits.Column(name='SAP_QUALITY',format='J',array=quality)]
        for name,data in [('SAP_FLUX',np.ones(len(t))*1000),('PDCSAP_FLUX',np.ones(len(t))*1000),
                          ('PDCSAP_FLUX_ERR',np.ones(len(t))*.1)]:
            columns.append(fits.Column(name=name,format='D',array=data))
        primary=fits.PrimaryHDU();primary.header['KEPLERID']=identifier;primary.header['QUARTER']=quarter
        table=fits.BinTableHDU.from_columns(columns)
        table.header.update(TIMESYS=timesys,BJDREFI=2454833,BJDREFF=0.,TIMEUNIT='d',TIMEDEL=1765.5/86400)
        path=self.root/'curve.fits';fits.HDUList([primary,table]).writeto(path,overwrite=True)
        return path

    def test_bkjd_conversion_and_exposure(self):
        curve=kepler.decode(self.file(),product())
        self.assertAlmostEqual(curve['time'][0],100-2167)
        self.assertAlmostEqual(curve['metadata']['exposure_seconds'],1765.5)
        self.assertGreater(len(curve['observed_time']),len(curve['time']))
        self.assertTrue(np.all(curve['sector']==-2))

    def test_identity_reference_and_path_fail_closed(self):
        for kwargs in ({'identifier':1},{'quarter':2},{'timesys':'UTC'}):
            with self.assertRaises(archive.ArchiveError):kepler.decode(self.file(**kwargs),product())
        self.assertFalse(kepler.valid_product({**product(),'dataURL':'https://example.com/input.fits'},'11446443'))
        self.assertFalse(kepler.valid_product(product(),'1'))

    def test_cached_preparation_preserves_observed_sampling(self):
        p=product();raw=self.file().read_bytes()
        reservation=self.cache.reserve(p['product_key'],len(raw));self.cache.install(reservation,[raw])
        prepared=archive.prepare_product(self.cache,p)
        curve=load_curve(self.cache.path(prepared['key']))
        self.assertEqual(curve['metadata']['mission'],'Kepler')
        self.assertEqual(curve['metadata']['quarter'],1)
        self.assertGreater(len(curve['observed_time']),len(curve['time']))
        self.assertEqual(archive.prepare_product(self.cache,p)['key'],prepared['key'])

    def test_inventory_uses_quarter_files_and_retains_short_cadence_alternatives(self):
        p=product();rows=[{'description':'Lightcurve Long Cadence (CLC) - Q1','dataURI':p['dataURL'],
            'productSubGroupDescription':'LLC','obsID':544538},
            {'description':'Lightcurve Short Cadence (CSC) - Q1','dataURI':p['dataURL'].replace('_llc','_slc'),
             'productSubGroupDescription':'SLC','obsID':601031}]
        with patch.object(kepler,'query',side_effect=[[{'obsid':544538,'target_name':'kplr011446443'}],rows]) as query:
            result=kepler.coverage(self.store,'11446443')
            self.assertEqual(len(result['products']),1)
            self.assertEqual(result['products'][0]['sequence_number'],-2)
            self.assertEqual(len(result['products'][0]['alternatives']),1)
            self.assertEqual(kepler.coverage(self.store,'11446443'),result)
            self.assertEqual(query.call_count,2)
        self.assertEqual(self.cache.summary()['stored_bytes'],0)

    def test_coverage_separates_missing_observations_and_quality_exclusion(self):
        curve=kepler.decode(self.file(),product())
        planet={'period':6.,'epoch':102.5-2167,'a_rs':15.,'radius_ratio':.1,'impact':.2,
                'q1':.36,'q2':.3,'eccentricity':0.,'omega':90.}
        result=sampling(curve,planet)
        self.assertEqual(result['expected'][0]['state'],'quality-excluded')
        self.assertEqual(result['expected'][1]['state'],'no-observations')
        self.assertEqual(sum(row[2] for row in result['bins']),len(curve['observed_time']))
        self.assertEqual(sum(row[3] for row in result['bins']),len(curve['time']))

    def test_long_cadence_transits_keep_native_samples_and_recover_midpoints(self):
        from app.moons.model import planet_flux
        from app.moons.measurements import windows,transit_duration
        target={'id':identity('long-cadence'),'parameters':{'pl_orbper':2.47,'pl_tranmid':2454967.,
            'pl_trandur':1.8,'pl_ratdor':8.,'pl_ratror':.12,'pl_imppar':.85,'pl_orbeccen':0.,
            'pl_orblper':90.,'st_rad':1.,'pl_bmasse':317.8}}
        planet={'period':2.47,'epoch':-2033.,'a_rs':8.,'radius_ratio':.12,'impact':.85,
            'q1':.36,'q2':.3,'eccentricity':0.,'omega':90.}
        time=-2035.+np.arange(1600)*1765.46/86400
        flux=planet_flux(time,planet,1765.46,subsamples=31)+np.random.default_rng(9).normal(0,50e-6,len(time))
        curve={'time':time,'observed_time':time.copy(),'flux':flux,'raw':flux.copy(),'error':np.full(len(time),50e-6),
            'sector':np.full(len(time),-2),'metadata':{'sector':-2,'mission':'Kepler','quarter':1,'exposure_seconds':1765.46}}
        measured=measure_curve(curve,target)
        events=[event for event in measured['events'] if event['state']=='measured']
        self.assertGreaterEqual(len(events),10)
        for event in events:
            offset=(event['midpoint_btjd']-planet['epoch']+planet['period']/2)%planet['period']-planet['period']/2
            self.assertLess(abs(offset)*86400,60)
            self.assertGreater(event['integration_samples'],3)
        for window in windows(curve,measured['planet'],transit_duration(measured['planet'])):
            self.assertTrue(np.isin(window['time'],time).all())


if __name__=='__main__':unittest.main()
