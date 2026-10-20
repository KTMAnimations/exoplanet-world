"""Validate namespace compatibility against NASA's full confirmed-planet table.

Run with --refresh to replace the public reference fixture from NASA, then run
npm test to check the frontend against that same snapshot. No user data is read.
"""
import argparse
from collections import defaultdict
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import urllib.parse
import urllib.request

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'services/worker'))
from app.catalog_targets import planet_catalog_key, planet_host
from app.lco import query
from app.models import PlanetName
from pydantic import TypeAdapter

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--refresh', action='store_true')
args = parser.parse_args()
path = ROOT / 'services/worker/tests/fixtures/nasa-planet-names.json'
if args.refresh:
    sql = 'select pl_name,hostname from pscomppars'
    url = 'https://exoplanetarchive.ipac.caltech.edu/TAP/sync?' + urllib.parse.urlencode({'query': sql, 'format': 'json'})
    with urllib.request.urlopen(url, timeout=60) as response:
        rows = json.load(response)
    if not isinstance(rows, list) or len(rows) < 6000 or any(not isinstance(row.get('pl_name'), str) or not isinstance(row.get('hostname'), str) for row in rows):
        raise ValueError('The catalog response was incomplete or malformed; the previous fixture is preserved.')
    fixture = {'retrieved': datetime.now(timezone.utc).date().isoformat(), 'source': url, 'query': sql,
               'planets': [[row['pl_name'], row['hostname']] for row in rows]}
    temporary = path.with_suffix('.tmp')
    header = json.dumps({key: value for key, value in fixture.items() if key != 'planets'}, indent=2)[:-2]
    temporary.write_text(header + ',\n  "planets": [\n' + ',\n'.join('    ' + json.dumps(row) for row in fixture['planets']) + '\n  ]\n}\n')
    temporary.replace(path)
fixture = json.loads(path.read_text())
keys = defaultdict(list)
errors = []
adapter = TypeAdapter(PlanetName)
for name, host in fixture['planets']:
    keys[planet_catalog_key(name)].append(name)
    try:
        adapter.validate_python(name)
        query(name)
        if not planet_host(name):
            raise ValueError('No syntactic host')
    except ValueError as error:
        errors.append({'name': name, 'error': str(error)})
collisions = {key: names for key, names in keys.items() if len(names) > 1}
print(json.dumps({'retrieved': fixture['retrieved'], 'planets': len(fixture['planets']),
    'numeric_designations': sum(not name.endswith(tuple(' ' + letter for letter in 'bcdefghijklmnopqrstuvwxyz')) for name, _ in fixture['planets']),
    'host_differs_from_suffix_removal': sum(planet_host(name) != host for name, host in fixture['planets']),
    'validation_errors': errors, 'identity_collisions': collisions}, indent=2))
raise SystemExit(bool(errors or collisions))
