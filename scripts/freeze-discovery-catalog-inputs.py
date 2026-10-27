"""Pin prepared catalogue hosts to input bytes recorded by an earlier run.

No scientific outcomes are selected or removed. Missing byte identities remain
explicit and the catalogue runner records those hosts as failed before search.
"""
import argparse
import hashlib
import json
from pathlib import Path


def freeze(hosts, outcomes):
    by_tic = {host['tic']: host for host in hosts}
    if len(by_tic) != len(hosts):
        raise ValueError('Duplicate manifest TIC')
    records = {}
    source_hash = hashlib.sha256()
    with outcomes.open('rb') as stream:
        for line in stream:
            source_hash.update(line)
            row = json.loads(line)
            tic = row['tic']
            if tic in records:
                raise ValueError('Duplicate outcome TIC: ' + tic)
            if tic not in by_tic:
                raise ValueError('Outcome TIC outside host manifest: ' + tic)
            # Full scientific outcomes are large; retain input identity only.
            records[tic] = {'inputs': row.get('inputs', []), 'state': row.get('state')}
    pinned = []
    missing = []
    for host in hosts:
        row = records.get(host['tic'], {})
        hashes = {}
        selected = {p['dataURL'] for p in host['products']}
        for item in row.get('inputs', []):
            uri, value = item['product']['dataURL'], item['sha256']
            if uri not in selected:
                raise ValueError('Outcome product differs from frozen selection: ' + uri)
            if not isinstance(value, str) or len(value) != 64 or any(c not in '0123456789abcdef' for c in value):
                raise ValueError('Invalid SHA-256: ' + uri)
            if uri in hashes and hashes[uri] != value:
                raise ValueError('Conflicting input hashes: ' + uri)
            hashes[uri] = value
        if selected - hashes.keys():
            missing.append({'tic': host['tic'], 'products': sorted(selected - hashes.keys()),
                            'historical_state': row.get('state', 'missing_outcome')})
        pinned.append({**host, 'input_sha256': hashes})
    return pinned, {'outcomes_sha256': source_hash.hexdigest(), 'hosts': len(hosts),
                    'fully_pinned_hosts': len(hosts) - len(missing), 'missing': missing,
                    'scope': 'Historical input identity; not new scientific evaluation or independent validation.'}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--hosts', type=Path, required=True)
    parser.add_argument('--outcomes', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    hosts, receipt = freeze(json.loads(args.hosts.read_text()), args.outcomes)
    receipt['hosts_source_sha256'] = hashlib.sha256(args.hosts.read_bytes()).hexdigest()
    raw = (json.dumps(hosts, indent=2, allow_nan=False) + '\n').encode()
    receipt['pinned_hosts_sha256'] = hashlib.sha256(raw).hexdigest()
    with args.output.open('xb') as stream:
        stream.write(raw)
    receipt_path = args.output.with_suffix('.receipt.json')
    with receipt_path.open('x') as stream:
        stream.write(json.dumps(receipt, indent=2) + '\n')
    print(json.dumps(receipt, indent=2))
