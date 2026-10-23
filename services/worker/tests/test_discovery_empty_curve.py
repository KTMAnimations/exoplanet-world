from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
import numpy as np
from astropy.io import fits
from app.discovery.science import load_curve
from app.discovery.archive import ArchiveError


class EmptyQualitySelection(unittest.TestCase):
    def test_all_flagged_cadences_report_unavailable_data_without_index_error(self):
        primary=fits.PrimaryHDU()
        primary.header['TICID']=123
        primary.header['SECTOR']=12
        table=fits.BinTableHDU.from_columns([
            fits.Column(name='TIME',format='D',array=np.arange(250,dtype=float)),
            fits.Column(name='PDCSAP_FLUX',format='D',array=np.ones(250)),
            fits.Column(name='QUALITY',format='J',array=np.ones(250,dtype=int)),
        ])
        table.header['TIMESYS']='TDB';table.header['TIMEUNIT']='d';table.header['BJDREFI']=2457000
        with TemporaryDirectory() as folder:
            path=Path(folder)/'all-flagged.fits';fits.HDUList([primary,table]).writeto(path)
            with self.assertRaisesRegex(ArchiveError,'Fewer than 200 usable cadences'):
                load_curve(path,{'sequence_number':12},'123')


if __name__=='__main__':unittest.main()
