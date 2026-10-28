"""Shared native/Pyodide task entry point; no network or coordinator imports."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import time

from .measurements import load_curve,measure_curve,seed_planet,measurement_curves
from .indicators import combine_measurements,shadow_scan
from .inference import joint_groups,search,review_curves
from .calibration import control_curve,selection_score
from .encoding import canonical

VERSION='moons-engine-1'
CAPABILITY='moons-science-v1'
JOINT_CAPABILITY='moons-joint-v1'
SOURCES=('acceleration.py','encoding.py','model.py','orbits.py','measurements.py','indicators.py',
         'inference.py','calibration.py','engine.py')


def science_identity():
    root=Path(__file__).parent
    paths=sorted([root/name for name in SOURCES]+list((root/'vendor').rglob('*.py')))
    digest=hashlib.sha256()
    for path in paths:
        digest.update(path.relative_to(root).as_posix().encode()+b'\0'+path.read_bytes()+b'\0')
    return digest.hexdigest()


def fingerprint(specification):
    return hashlib.sha256(canonical(specification).encode()).hexdigest()


def run(specification,paths,context,*,checkpoint=None,emit=lambda value:None):
    """Run only the assigned immutable stage, resuming its scientific cursor.

    `paths` maps verified input identities to local files. `context` contains
    immutable completed dependencies; clients retrieve each result separately.
    No executable code or external URL is accepted in a task specification.
    """
    started=time.monotonic();science=science_identity();task_id=fingerprint(specification)
    if specification['science']!=science:
        raise ValueError('The Moons science version changed. Update the local runner before continuing.')
    if set(paths)!=set(specification['inputs']):
        raise ValueError('The assigned light-curve batches are incomplete.')
    if any(parent not in context for parent in specification['dependencies']):
        raise ValueError('A completed prerequisite is missing.')
    if checkpoint and checkpoint.get('task')!=task_id:
        raise ValueError('Checkpoint belongs to a different assignment.')
    config=specification['configuration'];stage=specification['stage']
    target=config['target'];companions=config.get('companions',[])
    products=config['products']
    emit({'stage':'prepare','progress':None,'message':'Preparing light curves'})
    curves=[load_curve(paths[product['input']]) for product in products]
    for curve,product in zip(curves,products):
        recorded=curve['metadata'].get('product',{})
        if (recorded.get('product_key')!=product['product']['product_key'] or
                recorded.get('target_name')!=product['product']['target_name']):
            raise ValueError('A light curve does not match the assigned public product.')
    control=config.get('control')
    if control:
        emit({'stage':'control','progress':None,'message':'Preparing control trial'})
        baseline=[context[parent]['measurement'] for parent in config['original_measurements']]
        by_sector={item['sector']:item for item in baseline}
        curves=[control_curve(curve,by_sector[int(curve['metadata']['sector'])],
                    seed=(control['seed']+int(curve['metadata']['sector'])*1009)%2**32,
                    planet=control['planet'],moon=control.get('moon')) for curve in curves]
    inner=checkpoint.get('science') if checkpoint else None
    if inner is None and config.get('continuation_of'):
        prior=context[config['continuation_of']]
        inner=prior.get('continuation')
        if inner is None:raise ValueError('The earlier search has no continuation state.')
    last_scientific=inner
    def progress(value):
        nonlocal last_scientific
        outgoing={**value}
        if 'checkpoint' in value:
            last_scientific=value['checkpoint']
            outgoing['checkpoint']={'version':VERSION,'task':task_id,'science':value['checkpoint']}
        emit(outgoing)
    common={'version':VERSION,'task':task_id,'science':science,'target':target['id'],
        'stage':stage,'inputs':specification['inputs'],'moon_confirmed':False}
    if stage in ('measure','control-measure'):
        if len(curves)!=1:raise ValueError('A measurement assignment must contain one sector.')
        try:
            measurement=measure_curve(curves[0],target,companions=companions,checkpoint=inner,emit=progress)
            emit({'stage':'shadows','progress':None,'message':'Checking extra dips'})
            shadows=shadow_scan(curves[0],measurement,companions=companions)
        except ValueError as error:
            if inner is not None:raise
            try:planet,assumptions=seed_planet(target)
            except ValueError:planet=None;assumptions=[]
            measurement={'state':'not-measurable','target':target['id'],
                'sector':int(curves[0]['metadata']['sector']),'planet':planet,'events':[],
                'input':curves[0]['metadata'],'reason':str(error)[:500],'assumptions':assumptions,
                'run_key':fingerprint({'task':task_id,'stage':'not-measurable'})}
            shadows={'state':'data-needed','reason':'Transit geometry could not be constrained for residual shadows.','peaks':[]}
        emit({'stage':'summary','progress':None,'message':'Preparing results'})
        result={**common,'state':'complete','measurement':measurement,'shadows':shadows}
        if stage=='measure':
            result['review_curves']=measurement_curves(curves[0],measurement,companions=companions)
            result['indicators']=combine_measurements([measurement])
    elif stage in ('joint','independent','control-joint'):
        measurements=[context[parent]['measurement'] for parent in config['measurements']]
        by_sector={item['sector']:item for item in measurements}
        measurements=[by_sector[int(curve['metadata']['sector'])] for curve in curves]
        groups=[]
        try:
            if any(value.get('planet') is None for value in measurements):
                raise ValueError('The known planet needs an orbital period and valid transit geometry.')
            emit({'stage':'prepare','progress':None,'message':'Combining sectors'})
            groups,coverage=joint_groups(curves,measurements,companions=companions)
            fitted=search(groups,measurements,budget=config['budget'],seed=config['seed'],checkpoint=inner,emit=progress)
        except ValueError as error:
            if inner is not None:raise
            coverage={'sectors':[int(curve['metadata']['sector']) for curve in curves]}
            fitted={'state':'data-unusable','reason':str(error)[:500],'moon_confirmed':False}
        emit({'stage':'summary','progress':None,'message':'Preparing results'})
        result={**common,'state':'complete','fit':fitted,'coverage':coverage,
                'indicators':combine_measurements(measurements),'score':selection_score(fitted),
                'continuation':last_scientific,
                'review_curves':review_curves(groups,fitted) if stage!='control-joint' else None}
    else:
        raise ValueError('Unsupported Moons scientific stage.')
    if control:
        result['control']={k:v for k,v in control.items() if k!='planet'}
    result['execution']={'elapsed_seconds':time.monotonic()-started,
                         'resumed':checkpoint is not None,'scope':'this executor attempt'}
    return result
