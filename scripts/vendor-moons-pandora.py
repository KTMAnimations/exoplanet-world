"""Reproduce the pinned, attributed Pandora sources used by both Moons runtimes."""
import hashlib
import io
import json
from pathlib import Path
from urllib.request import urlopen
import zipfile

ROOT = Path(__file__).resolve().parents[1]
URL = 'https://files.pythonhosted.org/packages/d4/f9/7411850ee1113be8af48e37f7da4da8e941ee931299597ee1c5f152e98c2/pandoramoon-1.3-py3-none-any.whl'
SHA256 = '48f50c5583c0ddc15b4950b5ba8509259a1b8f00697e49a93507df764b7ade24'
cached = ROOT/'.browser-build/downloads/pandoramoon-1.3-py3-none-any.whl'
cached.parent.mkdir(parents=True,exist_ok=True)
data = cached.read_bytes() if cached.is_file() else b''
if hashlib.sha256(data).hexdigest()!=SHA256:
    with urlopen(URL,timeout=60) as response:
        data=response.read(1024*1024)
    if hashlib.sha256(data).hexdigest()!=SHA256:
        raise ValueError('Pandora source checksum mismatch')
    cached.write_bytes(data)
destination=ROOT/'services/worker/app/moons/vendor/pandoramoon'
destination.mkdir(parents=True,exist_ok=True)
(destination.parent/'__init__.py').write_text('"""Pinned scientific dependencies; see their individual licences."""\n')
records={}
with zipfile.ZipFile(io.BytesIO(data)) as source:
    for member in source.namelist():
        if not member.startswith('pandoramoon/') or not member.endswith(('.py','.csv')):
            continue
        name=member.split('/')[-1]
        original=source.read(member)
        adapted=original
        if name.endswith('.py'):
            # Preserve the upstream source apart from the documented adapters
            # and two independently tested orbital-coordinate corrections.
            adapted=adapted.replace(b'from numba import jit',b'from app.moons.acceleration import jit')
            adapted=adapted.replace(b'from pandoramoon.',b'from app.moons.vendor.pandoramoon.')
            if name=='__init__.py':
                adapted=b'"""Import numerical submodules explicitly; animation dependencies are optional."""\n'
            if name=='grids.py':
                old=b'epoch = int((time[idx] - t0_bary) / per_bary + 0.5)'
                if adapted.count(old)!=1:
                    raise ValueError('Review the upstream negative-epoch correction.')
                adapted=adapted.replace(old,b'epoch = int(np.floor((time[idx] - t0_bary) / per_bary + 0.5))')
            if name=='ellipse.py':
                start=adapted.index(b'    M = (2 * pi / per)')
                stop=adapted.index(b'    r = -(1 - e * cos(k))',start)
                adapted=adapted[:start]+b'''    # Solve Kepler's equation with a bounded Newton iteration. Upstream's
    # series approximation loses accuracy for large eccentricities near 2*pi.
    M = (2 * pi / per) * (time - (tau * per))
    M = (M + pi) % (2 * pi) - pi
    k = M.copy()
    for iteration in range(32):
        step = (k - e * sin(k) - M) / (1 - e * cos(k))
        k = k - step
        if np.max(np.abs(step)) < 1e-13:
            break
''' + adapted[stop:]
        (destination/name).write_bytes(adapted)
        records[name]={'upstream_sha256':hashlib.sha256(original).hexdigest(),
                       'adapted_sha256':hashlib.sha256(adapted).hexdigest()}
    (destination/'LICENSE.txt').write_bytes(source.read('pandoramoon-1.3.dist-info/licenses/LICENSE.txt'))
(destination/'provenance.json').write_text(json.dumps({'name':'pandoramoon','version':'1.3',
    'url':URL,'sha256':SHA256,'license':'GPL-3.0','files':records,
    'changes':['Local package import paths.','JIT dispatch through app.moons.acceleration.',
               '__init__.py: avoid eager imports of plotting and animation dependencies.',
               'grids.py: floor rather than integer truncation for negative transit epochs.',
               'ellipse.py: bounded Newton solve of Kepler equation in eccentric moon orbit.']},indent=2)+'\n')
print(f'Verified and adapted Pandora 1.3 ({len(records)} source/data files).')
