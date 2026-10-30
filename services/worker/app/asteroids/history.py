"""Compact personal review/search history; never allocates or recomputes work."""
from . import identification
from ..rubin.storage import read_json


def history(manager, owner):
    reviews, fields = [], []
    for job in manager.jobs(owner):
        if job.get('mode') != 'images': continue
        path = manager.directory(owner, job['id'])
        record = manager.get(owner, job['id'])
        for track in (record.get('result') or {}).get('tracks', []):
            review = track.get('review')
            if track.get('catalog_status') != 'unmatched' or not review: continue
            if review['decision'] == 'unreviewed' and not review.get('history'): continue
            reviews.append({'job_id': job['id'], 'track_id': track['id'], 'date': track['observations'][0]['date_utc'][:10], 'review': review})
        packets = {}
        for filename in sorted((path/'device').glob('*/packet.json')):
            packet = read_json(filename)
            if packet['target']['kind'] == 'followup': continue
            key = packet['target']['index']
            images = []
            for i, source in enumerate(packet['files']):
                if source['kind'] != 'image': continue
                saved = read_json(filename.parent/f'file-{i}.json') if packet.get('lazy_sources') else source
                images.append(bool(saved and (path/saved['stored_path']).is_file()))
            if images and all(images) and len(images) >= 2:
                previous = packets.get(key)
                if not previous or packet['prepared_at'] > previous['prepared_at']: packets[key] = packet
        plan = read_json(path/'search-plan.json', {}).get('fields', []) if job.get('survey') else [job.get('search')]
        for index, search in enumerate(plan):
            if not search: continue
            directory = path/'fields'/f'{index:04d}' if job.get('survey') else path
            result = read_json(directory/'result.json')
            viewed = read_json(directory/'viewed.json')
            failed = read_json(directory/'device-failure.json') or read_json(directory/'field-manifest.json', {}).get('failed_exposures')
            packet = packets.get(index)
            if not any((result, viewed, failed, packet)): continue
            status = 'Viewed only' if viewed else 'Unavailable' if failed and not result else 'Not analyzed'
            if result:
                tracks = [identification.resolve(t) for t in result.get('tracks', [])]
                count = sum(t['catalog_status'] == 'unmatched' for t in tracks)
                incomplete = result.get('known_object_failures') or any(t['catalog_status'] in {'unchecked','ambiguous'} for t in tracks)
                ambiguous=sum(t['catalog_status']=='ambiguous' for t in tracks)
                status = f'{count} candidate' + ('s' if count != 1 else '') if count else f'{ambiguous} moving track' + ('s' if ambiguous!=1 else '') + ' · catalog match uncertain' if ambiguous else 'Catalog checks incomplete' if incomplete else 'No unmatched candidates'
            fields.append({'job_id': job['id'], 'index': index, 'search': search, 'status': status,
                           'packet_id': packet['id'] if packet else None, 'created_at': job['created_at']})
    return {'reviews': sorted(reviews, key=lambda r:r['review']['updated_at'], reverse=True),
            'fields': sorted(fields, key=lambda f:(f['created_at'],f['index']), reverse=True)}
