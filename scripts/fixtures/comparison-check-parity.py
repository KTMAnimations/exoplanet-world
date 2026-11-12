# Inputs are supplied by benchmark-comparison-checks.mjs. All images are synthetic.
# Compare every measurement, warning, screening decision, progress event and RNG state.
from pathlib import Path
from types import ModuleType, SimpleNamespace
from threading import Event
from unittest.mock import patch
import json,time,tempfile,warnings
import numpy as np
from astropy.io import fits

def module(name,source):
    m=ModuleType(name);m.__package__='app';exec(source,m.__dict__);return m
before=module('app.diagnostics_before',before_source)
after=module('app.diagnostics_after',after_source)
oldalign=module('app.alignment_before',oldalign_source)
newalign=module('app.alignment_after',newalign_source)
rng=np.random.default_rng(140)
yy,xx=np.indices((512,512));image=rng.normal(100,1,(512,512))
positions=[]
while len(positions)<36:
    candidate=tuple(int(v) for v in rng.integers(50,462,2))
    if all(np.linalg.norm(np.subtract(candidate,other))>25 for other in positions):positions.append(candidate)
for x,y in positions:image += rng.uniform(500,3000)*np.exp(-((xx-x)**2+(yy-y)**2)/(2*1.6**2))
original_rng=np.random.default_rng
records=[];signatures=[]
with tempfile.TemporaryDirectory() as directory:
    root=Path(directory);frames=[]
    for i in range(24):
        name=f'{i}.fits';fits.writeto(root/name,np.roll(image,(i//3,i//2),(0,1)),fits.Header({'SATURATE':64000}))
        frames.append({'path':name})
    request=SimpleNamespace(reference_file='0.fits',comparisons=positions[7:17])
    variants=[('before',before,oldalign),('after',after,newalign)]
    for run,(label,diag,align) in enumerate(variants + [variants[0],variants[1],variants[1],variants[0]] * 2):
        random=original_rng(58);progress=[];start=time.perf_counter()
        with patch.dict('sys.modules',{'app.alignment_reference':align}),patch.object(np.random,'default_rng',return_value=random),warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter('always');result=diag.diagnose(root,request,frames,Event(),lambda *a:progress.append(a))
        elapsed=time.perf_counter()-start
        signatures.append((json.dumps(result,sort_keys=True),[(str(w.message),w.category.__name__) for w in caught],progress,random.bit_generator.state))
        assert signatures[-1]==signatures[0],'Scientific outputs, progress, warnings or RNG changed'
        assert result['alignment_failures']==0
        if run < 2: continue  # Warm both paths before recording paired timings.
        records.append({'variant':label,'seconds':elapsed,'frames':len(frames),'pixels_per_frame':512**2,'comparisons':10,'exact':True})
        print(json.dumps(records[-1]),flush=True)
    # Deliberately mixed coverage and saturation, matching long selections.
    points=[{'stars':[{'error':'missing'} if rng.random()<.1 else {'flux':float(rng.uniform(1,10000)), 'fwhm':3.,'snr':50.,'saturated':bool(rng.random()<.05)} for _ in range(10)]} for _ in range(918)]
    expected=None
    for label,diag in [('before',before),('after',after)]:
        start=time.perf_counter();value=diag.summarize(points,10);elapsed=time.perf_counter()-start
        if expected is None:expected=json.dumps(value,sort_keys=True)
        assert json.dumps(value,sort_keys=True)==expected
        records.append({'stage':'summary','variant':label,'seconds':elapsed,'frames':918,'comparisons':10,'exact':True});print(json.dumps(records[-1]),flush=True)
result_json=json.dumps(records)
