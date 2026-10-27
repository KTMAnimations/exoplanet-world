"""Bounded old/new PRF comparison on cached 11x11 TPFs, not production vetting.

Uses a cutout-sized bounded fit because the production initializer assumes
21x21 pixels. No alert thresholds or planet probabilities are evaluated.
"""
import os
os.environ.update(OPENBLAS_NUM_THREADS='1', OMP_NUM_THREADS='1')
import hashlib
import io
import json
from pathlib import Path
import sys
import time
import urllib.request

import numpy as np
from astropy.io import fits
from astropy.wcs import WCS
from scipy.optimize import minimize
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'services/worker'))
from app.discovery.tess_prf import CompleteGridTessPRF
from app.discovery.source_attribution import event_images
from app.discovery.science import candidate_mask, phase
from transitDiffImage.tessprfmodel import SimpleTessPRF


def run(folder, observed_only=False):
    cache = folder / 'prf'
    cache.mkdir(exist_ok=True)
    downloads = {}
    def read(self, url):
        url = url.replace('http://', 'https://', 1)
        path = cache / url.rsplit('/', 1)[-1]
        if not path.exists():
            with urllib.request.urlopen(url, timeout=25) as response:
                content = response.read(16*1024**2+1)
            if len(content) > 16*1024**2:
                raise ValueError('PRF file exceeds budget')
            path.write_bytes(content)
        content = path.read_bytes()
        downloads[url] = hashlib.sha256(content).hexdigest()
        with fits.open(io.BytesIO(content), memmap=False) as h:
            return h[0].data.copy(), *[h[0].header[k] for k in ('CRVAL1P', 'CRVAL2P', 'CDELT1P', 'CDELT2P')]
    class Old(SimpleTessPRF):
        _read_prf_calibration_file = read
    class New(CompleteGridTessPRF):
        _read_prf_calibration_file = read

    inputs = json.loads((folder/'pixel-inputs.json').read_text())
    timings = json.loads((folder/'localization.json').read_text())['results']
    output = []
    started = time.monotonic()
    for item in inputs:
        path = Path(item['path'])
        assert hashlib.sha256(path.read_bytes()).hexdigest() == item['sha256']
        candidate = next(r['candidate'] for r in timings if r['tic'] == item['tic'])
        with fits.open(path, memmap=False) as h:
            assert str(h[0].header['TICID']) == item['tic']
            assert h[1].header['TIMESYS'] == 'TDB'
            data = h[1].data
            t = np.asarray(data['TIME'], float)+h[1].header['BJDREFI']+h[1].header.get('BJDREFF', 0)-2457000
            cube = np.asarray(data['FLUX'], float)
            valid = (data['QUALITY']==0)&np.isfinite(t)&np.all(np.isfinite(cube), axis=(1,2))
            target = np.array(WCS(h[2].header).world_to_pixel_values(h[0].header['RA_OBJ'], h[0].header['DEC_OBJ']))
            physical = WCS(h[2].header, key='P')
            corner = np.array(physical.pixel_to_world_values(0, 0))
            args = (cube.shape[1:], h[0].header['SECTOR'], h[0].header['CAMERA'], h[0].header['CCD'], corner[0]-1, corner[1]-1)
        finite = np.isfinite(t)
        t, cube, valid = t[finite], cube[finite], valid[finite]
        models = {'old': Old(*args), 'corrected': New(*args)}
        def profile(model, point):
            return model.evaluate(*(corner+point))
        def fit(model, image):
            y = image.ravel()
            yc = y-y.mean()
            def residual(point, full=False):
                p = profile(model, point).ravel()
                pc = p-p.mean()
                amplitude = max(float(pc@yc/(pc@pc)), 0.)
                r = yc-amplitude*pc
                return (float(r@r), amplitude) if full else float(r@r)
            bounds = [(0, image.shape[1]-1), (0, image.shape[0]-1)]
            seeds = [target, np.array(np.unravel_index(np.argmax(image), image.shape))[::-1]]
            seeds += [np.clip(target+[dx,dy], [0,0], [image.shape[1]-1,image.shape[0]-1]) for dx in (-2,2) for dy in (-2,2)]
            trials = [minimize(residual, p, method='L-BFGS-B', bounds=bounds) for p in seeds]
            successful = [r for r in trials if r.success and np.isfinite(r.fun)]
            if not successful:
                return {'error': 'No converged fit'}
            best = min(successful, key=lambda r:r.fun)
            sse, amplitude = residual(best.x, True)
            return {'pixel':best.x.tolist(), 'offset_pixels':float(np.linalg.norm(best.x-target)), 'sse':sse, 'amplitude':amplitude, 'converged_starts':len(successful)}
        def measure(name, images):
            output.append({'tic':item['tic'], 'case':name, 'target_pixel':target.tolist(), 'event_count':len(images),
                           'fits':{name:fit(model,np.mean(images,axis=0)) for name,model in models.items()}})
        def differences(c, pixels, mask):
            images, *_ = event_images(t,pixels,mask,c['period_days'],c['epoch_btjd'],c['duration_hours']/24)
            if not len(images):
                raise ValueError('Missing event coverage')
            return images
        measure('blind_observed',differences(candidate,cube,valid))
        if observed_only:
            continue
        clean = valid & ~candidate_mask(t,[candidate],padding=2)
        template = profile(models['corrected'],target)
        template /= template.sum()
        for shift in (.25,.65):
            c = {**candidate,'epoch_btjd':candidate['epoch_btjd']+shift*candidate['period_days']}
            inside = abs(phase(t,c['period_days'],c['epoch_btjd'])) < c['duration_hours']/24*.4
            for amplitude in (0.,500.,2000.):
                pixels = cube.copy()
                pixels[inside] -= amplitude*template
                measure(f'phase_{shift}_injection_{amplitude}',differences(c,pixels,clean))
        print(f'Finished TIC {item["tic"]}',file=sys.stderr,flush=True)
    return {'scope':__doc__, 'observed_only':observed_only,
            'limitations':'Selected diagnostic inputs, not population validation. When enabled, PRF injections use the corrected fitting model and cannot establish independent completeness; zero-injection controls are retained. Cutout fitter differs from production. No threshold selection.',
            'script_sha256':hashlib.sha256(Path(__file__).read_bytes()).hexdigest(), 'inputs':inputs, 'calibration_sha256':downloads,
            'elapsed_seconds':time.monotonic()-started,'results':output}


if __name__ == '__main__':
    print(json.dumps(run(Path(sys.argv[1]), observed_only='--observed-only' in sys.argv[2:]),indent=2,allow_nan=False))
