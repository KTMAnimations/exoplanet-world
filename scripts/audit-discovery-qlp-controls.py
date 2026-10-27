"""Locate frozen QLP product choices for confirmed-host control experiments.

Inventory availability is not usable cadence coverage or a successful download.
This does not score light curves or select on a new pipeline outcome.
"""
import argparse
from collections import Counter, defaultdict
import hashlib
import json
from pathlib import Path


def inventory(hosts, files):
    products = defaultdict(dict); hashes = {}
    for path in sorted(files):
        raw = path.read_bytes(); hashes[path.name] = hashlib.sha256(raw).hexdigest()
        for row in json.loads(raw):
            if row.get('provenance_name') != 'QLP' or not str(row.get('dataURL', '')).endswith('_llc.fits'):
                continue
            tic = str(int(row['target_name']))
            products[tic][row['dataURL']] = row
    candidates = []; counts = Counter()
    for host in hosts:
        confirmed = [r for r in host['references'] if r.get('tfopwg_disp') in {'CP', 'KP'}]
        if not confirmed:
            continue
        counts['confirmed_hosts'] += 1
        available = list(products.get(host['tic'], {}).values())
        if not available:
            continue
        counts['confirmed_hosts_with_qlp_inventory'] += 1
        matching = [p for p in available if int(p['sequence_number']) in host['selected_sectors']]
        counts['confirmed_hosts_with_same_selected_sector_qlp'] += bool(matching)
        eligible_reference = any(r.get('pl_orbper') and .5 <= r['pl_orbper'] <= 15
                                 and r.get('pl_tranmid') and r.get('pl_trandurh') for r in confirmed)
        counts['in_scope_scorable_hosts_with_qlp_inventory'] += eligible_reference
        counts['in_scope_scorable_hosts_with_same_sector_qlp'] += eligible_reference and bool(matching)
        # Prefer the original sector for a cross-extraction comparison; otherwise
        # retain the latest frozen QLP sector. No photometry has been inspected.
        chosen = max(matching or available, key=lambda p: (int(p['sequence_number']), str(p['dataURL'])))
        candidates.append({**host, 'original_products': host['products'],
                           'original_selected_sectors': host['selected_sectors'],
                           'products': [chosen], 'selected_sectors': [int(chosen['sequence_number'])],
                           'qlp_same_sector': bool(matching), 'in_scope_scorable_reference': bool(eligible_reference)})
        candidates[-1].pop('input_sha256', None)
    return candidates, {'counts': dict(counts), 'catalog_file_hashes': hashes,
                         'scope': 'Frozen archive metadata inventory only, not measured coverage, independent validation, or download availability. Confirmed-host controls preserve all reference signals and stellar metadata.'}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ('hosts', 'catalogs', 'output'):
        parser.add_argument('--' + key, type=Path, required=True)
    args = parser.parse_args()
    controls, receipt = inventory(json.loads(args.hosts.read_text()), args.catalogs.glob('*.json'))
    # Alternate products need newly measured hashes. Never inherit hashes for
    # the original SPOC product and mistake them for QLP byte identities.
    raw = (json.dumps(controls, indent=2) + '\n').encode()
    receipt['hosts_sha256'] = hashlib.sha256(args.hosts.read_bytes()).hexdigest()
    receipt['control_manifest_sha256'] = hashlib.sha256(raw).hexdigest()
    receipt['auditor_sha256'] = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    with args.output.open('xb') as stream:
        stream.write(raw)
    args.output.with_suffix('.receipt.json').write_text(json.dumps(receipt, indent=2) + '\n')
    print(json.dumps(receipt['counts'], indent=2))
