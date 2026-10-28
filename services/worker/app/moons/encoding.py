"""Stable JSON identities across Python and JavaScript numeric formatting."""
import json


def normalize(value):
    # JSON.parse/stringify turns 15.0 into 15. They are the same scientific
    # number and must not invalidate an assignment or a resumed checkpoint.
    if isinstance(value,float) and value.is_integer():return int(value)
    if isinstance(value,dict):return {key:normalize(item) for key,item in value.items()}
    if isinstance(value,(list,tuple)):return [normalize(item) for item in value]
    return value


def canonical(value):
    return json.dumps(normalize(value),sort_keys=True,separators=(',',':'),allow_nan=False)
