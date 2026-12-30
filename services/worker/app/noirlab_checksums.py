"""check stored tables without global switches"""
import io

from astropy.io import fits


def verify_tables(data, damaged):
    with fits.open(io.BytesIO(data), memmap=False, lazy_load_hdus=False) as hdus:
        last = hdus[-1].fileinfo()
        if len(hdus) < 2 or len(data) < last["datLoc"] + last["datSpan"]:
            raise damaged("NOIRLab returned an incomplete image. Retry the import.")
        for hdu in hdus:
            #verify before accessing any decoded image
            #two denotes an absent checksum
            if hdu.verify_datasum() not in (1, 2) or hdu.verify_checksum() not in (1, 2):
                raise damaged("NOIRLab returned a damaged image. Retry the import.")
