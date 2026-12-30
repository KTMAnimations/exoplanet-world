"""check stored tables without global switches"""
import io

from astropy import __version__ as astropy_version
from astropy.io import fits

from .fits_checksums import verified_datasum


def _valid_checksums(data, hdu):
    #only accelerate known untouched compressed tables
    if (astropy_version == "6.1.7" and type(hdu) is fits.CompImageHDU and isinstance(hdu, fits.BinTableHDU)
            and getattr(hdu, "_data_loaded", True) is False):
        header = getattr(hdu, "_header", None)
        calculate = getattr(hdu, "_calculate_checksum", None)
        if (isinstance(header, fits.Header) and header.get("XTENSION") == "BINTABLE" and header.get("ZIMAGE") is True
                and "DATASUM" in header and "CHECKSUM" in header and callable(calculate)):
            #reuse the verified stored table sum
            total = verified_datasum(data, hdu.fileinfo(), header)
            return total is not None and calculate(total) == header["CHECKSUM"]
    #two denotes an absent checksum
    return hdu.verify_datasum() in (1, 2) and hdu.verify_checksum() in (1, 2)


def verify_tables(data, damaged):
    with fits.open(io.BytesIO(data), memmap=False, lazy_load_hdus=False) as hdus:
        last = hdus[-1].fileinfo()
        if len(hdus) < 2 or len(data) < last["datLoc"] + last["datSpan"]:
            raise damaged("NOIRLab returned an incomplete image. Retry the import.")
        for hdu in hdus:
            #verify before accessing any decoded image
            if not _valid_checksums(data, hdu):
                raise damaged("NOIRLab returned a damaged image. Retry the import.")
