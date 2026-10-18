"""Run the pinned EXOTIC CLI with validated, bounded NASA catalog requests.

EXOTIC 4.3.1 parses TAP error documents as CSV without checking HTTP status or
columns. Patch that HTTP boundary in the child only; leave catalog queries,
parameter selection, calibration and fitting to EXOTIC.
"""
from io import StringIO
import runpy
import sys
import time
from urllib.parse import quote

import pandas
import requests


CATALOG_ERROR_PREFIX = "NASA catalog lookup failed: "


class NasaCatalogError(RuntimeError):
    """No validated NASA response is available for this reduction."""


def catalog_query(self, base_url, query, dataframe=True):
    adql = " ".join(f"{key} {value}" for key, value in query.items() if key != "format").strip()
    url = f"{base_url}{quote(adql)}&format={query.get('format', 'csv')}"
    required = {column.strip() for column in query["select"].split(",")}
    delays = (2, 5)
    reason = "NASA returned an invalid catalog response."
    for attempt in range(3):
        retryable = True
        try:
            response = requests.get(url, timeout=(5, 25))
        except requests.Timeout:
            reason = "NASA's catalog request timed out."
        except requests.RequestException:
            reason = "Could not connect to NASA's catalog service."
        else:
            text = response.text
            # TAP currently reports an internal Oracle outage as HTTP 400.
            # Retry that specific service failure, rather than every bad query.
            if "failed to connect to cx_oracle" in text.lower():
                reason = "NASA's catalog database is temporarily unavailable."
            elif not response.ok:
                reason = f"NASA's catalog service returned HTTP {response.status_code}."
                retryable = response.status_code in {408, 429} or response.status_code >= 500
            else:
                try:
                    table = pandas.read_csv(StringIO(text))
                except (pandas.errors.ParserError, pandas.errors.EmptyDataError, UnicodeError):
                    reason = "NASA returned an unreadable catalog table."
                else:
                    if not required.issubset(table.columns):
                        reason = "NASA returned a catalog table without the requested columns."
                    elif "pl_name" in required and (table.pl_name.isna().any()
                            or any(not isinstance(name, str) or not name.strip() for name in table.pl_name)):
                        reason = "NASA returned invalid planet names."
                    else:
                        return table if dataframe else text
        if not retryable or attempt == 2:
            raise NasaCatalogError(reason + " Retry this observation when the catalog is available.")
        print(f"{reason} Retrying NASA catalog request ({attempt + 2}/3)…", flush=True)
        time.sleep(delays[attempt])


def main():
    from exotic.api.nea import NASAExoplanetArchive

    NASAExoplanetArchive._tap_query = catalog_query
    try:
        runpy.run_module("exotic.exotic", run_name="__main__")
    except NasaCatalogError as error:
        print(CATALOG_ERROR_PREFIX + str(error), flush=True)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
