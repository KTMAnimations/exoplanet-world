"""Device adapter: unchanged pixel detector, WCS checks and linker, staged I/O."""
from pathlib import Path
import base64
import json
from . import pixels,fields,known
from .archive import ArchiveError
from ..rubin.storage import read_json, file_hash, digest

_pending = None
_work = None
_root = None


def analyze(encoded, root, progress=lambda message:None):
    global _pending,_work,_root
    _work=json.loads(encoded); _root=Path(root)
    expected={name:file_hash(Path(__file__).with_name(name)) for name in ('pixels.py','fields.py','known.py','linker.py')}
    if expected != _work['implementation_sha256']: raise ArchiveError('Scientific source version differs from the supplied field')
    files={f['archive_url']:(i,f) for i,f in enumerate(_work['files'])}
    def staged(url,*args):
        i,record=files[url]; path=_root/f'input-{i}.fits.gz'
        if file_hash(path) != record['stored_sha256']: raise ArchiveError('Source image checksum mismatch')
        return path,record['receipt']
    def pending_catalog(*args): raise ArchiveError('Catalog check pending on this device')
    previous=(fields.fetch,pixels.metadata,pixels.cone)
    try:
        fields.fetch=staged; pixels.metadata=lambda *a:(_work['rows'],_work['selection']); pixels.cone=pending_catalog
        _pending=pixels.run(_work['search'],_root/'result',progress=progress)
    finally:
        fields.fetch,pixels.metadata,pixels.cone=previous
        for i in range(len(_work['files'])): (_root/f'input-{i}.fits.gz').unlink(missing_ok=True)
    return json.dumps({'tracks':len(_pending['tracks'])})


def finalize(encoded):
    if _pending is None: raise ArchiveError('Analyze the field before saving it')
    checks=json.loads(encoded); catalogs={c['exposure']:c['objects'] for c in checks if 'objects' in c}
    result={**_pending,'known_object_queries':[c['receipt'] for c in checks if 'objects' in c],
            'known_object_failures':[c for c in checks if 'objects' not in c],'execution':'browser'}
    result['tracks']=[{**t,**known.classify(t['observations'],catalogs)} for t in result['tracks']]
    images={}
    if _work['target']['kind']!='followup':
        for t in result['tracks']:
            if t['catalog_status']!='unmatched': continue
            directory=_root/'result'/t['id']; manifest=read_json(directory/'images.json')
            images[t['id']]={'manifest':manifest,'frames':[base64.b64encode((directory/f'frame-{i}.png').read_bytes()).decode() for i in range(len(manifest['frames']))]}
    return json.dumps({'packet_sha256':_work['sha256'],'result':result,'images':images},allow_nan=False)
