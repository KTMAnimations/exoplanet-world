"""Upstream physical injections and correlated-residual null experiments.

Controls enter before transit location, shape fitting, per-event detrending and
joint inference. They preserve the recorded sampling and instrumental errors.
Their scope is the delivered pipeline light curve, not raw detector pixels.
Residual permutation is an empirical null assumption, never a guarantee that
stellar activity, instrumental artefacts and unseen planets have been exhausted.
"""
from __future__ import annotations

import hashlib
import json
import math
import numpy as np
from scipy.ndimage import uniform_filter1d
from scipy.stats import beta

from .model import planet_flux,moon_flux
from .measurements import transit_duration,supersamples,windows
from .encoding import canonical

VERSION='moons-calibration-1'
SELECTION='delta-bic-and-positive-held-out-v1'


def json_identity(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def remove_planet_shape(curve,measurement):
    """Remove the fitted planet while retaining flux trends and residuals."""
    planet=measurement['planet'];duration=transit_duration(planet)
    shape=planet_flux(curve['time'],planet,curve['metadata']['exposure_seconds'],
                      subsamples=supersamples(curve['metadata']['exposure_seconds'],duration,planet))
    events={event['cycle']:event for event in measurement['events'] if event.get('midpoint_btjd') is not None}
    for window in windows(curve,planet,duration):
        event=events.get(window['cycle'])
        if event is None:continue
        left,right=np.searchsorted(curve['time'],[window['time'][0],window['time'][-1]])
        idx=slice(left,right+1)
        shape[idx]=planet_flux((curve['time'][idx]-event['midpoint_btjd'])/event['stretch'],
            {**planet,'epoch':0.,'radius_ratio':event['radius_ratio']},
            curve['metadata']['exposure_seconds']/event['stretch'],subsamples=event['integration_samples'])
    if np.any(shape<.05):
        raise ValueError('Residual resampling is ill conditioned for this deep transit.')
    return shape


def control_curve(curve,measurement,*,seed,planet=None,moon=None):
    """Reconstruct a deterministic upstream control from its small manifest.

    Each contiguous segment receives an independent circular residual shift.
    Scaling residuals by their reported errors before shifting preserves the
    original heteroscedastic noise weights. Slow trends stay at their real times.
    No interpolation crosses a gap and no original array is modified.
    """
    if not isinstance(seed,int) or not 0<=seed<2**32:
        raise ValueError('Invalid control seed.')
    planet=dict(planet or measurement['planet'])
    duration=transit_duration(planet)
    rng=np.random.default_rng(seed)
    time=curve['time'];exposure=curve['metadata']['exposure_seconds']
    original=remove_planet_shape(curve,measurement)
    flattened=curve['flux']/original
    error=curve['error']/original
    boundaries=np.r_[0,np.where(np.diff(time)>max(exposure/86400*5,np.median(np.diff(time))*5))[0]+1,len(time)]
    background=np.empty(len(time));segments=[]
    for begin,end in zip(boundaries[:-1],boundaries[1:]):
        span=end-begin
        minimum=max(3,int(math.ceil(2*duration/(exposure/86400))))
        width=min(span,max(5,int(max(4*duration,1.)/(exposure/86400))))
        trend=uniform_filter1d(flattened[begin:end],size=width,mode='reflect')
        residual=(flattened[begin:end]-trend)/error[begin:end]
        if span>=2*minimum+1:
            shift=int(rng.integers(minimum,span-minimum+1));sign=1
            method='circular shift'
        else:
            shift=0;sign=int(rng.choice([-1,1]));method='short-segment block sign resampling'
        background[begin:end]=trend+sign*np.roll(residual,shift)*error[begin:end]
        segments.append({'start':int(begin),'end':int(end),'shift_cadences':shift,'sign':sign,'method':method})
    samples=supersamples(exposure,duration,planet)
    shape=moon_flux(time,planet,moon,exposure,subsamples=samples) if moon else planet_flux(time,planet,exposure,subsamples=samples)
    flux=background*shape
    # SAP is a diagnostic only. Keep its trends and apply the same physical
    # replacement, rather than pretending corrected residuals are raw pixels.
    raw=curve['raw']/original*shape
    source=hashlib.sha256()
    for name in ('time','flux','error'):source.update(np.ascontiguousarray(curve[name],dtype=np.float64).tobytes())
    manifest={'version':VERSION,'kind':'injection' if moon else 'null','seed':seed,
        'source_arrays_sha256':source.hexdigest(),
        'planet':planet,'moon':moon,'segments':segments,
        'source_measurement':measurement['run_key'],
        'scope':'Correlated residual circular shifts within continuous segments of delivered pipeline photometry; slow trends and sampling retained.',
        'limitations':['Planet subtraction is conditional on its measured transit shape.',
            'Circular boundaries and unmodelled coherent astrophysical signals can affect this empirical null.',
            'Short segments use block sign resampling, conditional on residual sign symmetry.',
            'No detector-level or upstream archive-pipeline recovery probability is measured.']}
    metadata={**curve['metadata'],'control':manifest,'control_id':json_identity(manifest)}
    return {**curve,'flux':flux,'raw':raw,'error':error*shape,'metadata':metadata}


def selection_score(fit):
    """Fixed rule shared by real, injected and null fits; no nominal p-value."""
    if fit.get('state') not in ('fit-complete','search-budget-reached'):
        return None
    if not fit.get('baseline',{}).get('converged'):
        return None
    held=fit.get('held_out',{})
    if held.get('state')!='evaluated' or held.get('delta_chi2',0)<=0:
        return None
    value=fit.get('delta_bic')
    return float(value) if isinstance(value,(float,int)) and math.isfinite(value) else None


def interval(successes,trials,confidence=.95):
    """Exact binomial interval; zero successes does not mean zero probability."""
    if not 0<=successes<=trials or trials<1:raise ValueError('Invalid binomial experiment.')
    alpha=1-confidence
    return [0. if successes==0 else float(beta.ppf(alpha/2,successes,trials-successes+1)),
            1. if successes==trials else float(beta.ppf(1-alpha/2,successes+1,trials-successes))]


def summarize(reference,trials,*,procedure,input_set,threshold=10.):
    """Only compare trials using the same versioned procedure and source data.

    The procedure must include budgets, search seeds, model bounds, selection
    rule and all screening decisions. A stronger continuation needs its own
    controls. Independent seeds of one target do not count as new planets.
    """
    matching=[];rejected=0;seen=set()
    for trial in trials:
        if trial.get('procedure')!=procedure or trial.get('input_set')!=input_set or trial.get('state')!='complete':
            rejected+=1;continue
        token=trial.get('id')
        if not token or token in seen:
            rejected+=1;continue
        seen.add(token);matching.append(trial)
    reference_score=selection_score(reference)
    nulls=[trial for trial in matching if trial['kind']=='null']
    injections=[trial for trial in matching if trial['kind']=='injection']
    null={'state':'pending','trials':len(nulls),'selection':SELECTION}
    if nulls and reference_score is not None:
        scores=[selection_score(trial['fit']) for trial in nulls]
        exceed=sum(value is not None and value>=reference_score for value in scores)
        null={'state':'calibrated-for-tested-procedure','trials':len(nulls),'exceedances':exceed,
            'empirical_tail_probability':(exceed+1)/(len(nulls)+1),
            'binomial_interval_95':interval(exceed,len(nulls)),
            'resolution':1/(len(nulls)+1),'selection':SELECTION,
            'scope':'Per-target empirical null. This is not a posterior moon probability or a survey-wide false discovery rate.'}
    elif reference_score is None:
        null['state']='reference-does-not-pass-prediction-rule'
    # Recovery is pooled only within an explicitly declared injection cell.
    cells={}
    for trial in injections:
        cell=trial.get('cell')
        if not isinstance(cell,dict):rejected+=1;continue
        identifier=json_identity(cell)
        group=cells.setdefault(identifier,{'parameters':cell,'trials':0,'recovered':0})
        group['trials']+=1
        value=selection_score(trial['fit'])
        group['recovered']+=int(value is not None and value>=threshold)
    sensitivity=[]
    for identifier,group in cells.items():
        sensitivity.append({'id':identifier,**group,'recovery_fraction':group['recovered']/group['trials'],
            'binomial_interval_95':interval(group['recovered'],group['trials']),
            'interpretation':'Recovery of the declared selection rule in this tested cell; not unique orbital-parameter identification.'})
    return {'version':VERSION,'procedure':procedure,'input_set':input_set,'selection':SELECTION,
        'reference_score':reference_score,'threshold':threshold,'null':null,'sensitivity':sensitivity,
        'rejected_or_duplicate_trials':rejected,'moon_confirmed':False,
        'interpretation':'Conditional sensitivity and empirical null evidence. Untested parameter regions remain unconstrained.'}


def diagnostic_scores(result):
    """Maximum over the complete recorded search, including its trial factor."""
    indicators=result.get('indicators',{})
    scores={name:max((row[1] for row in indicators.get(name,{}).get('spectrum',[])),default=None)
            for name in ('timing','duration','depth')}
    scores['origami']=result.get('origami',{}).get('best',{}).get('delta_chi2')
    scores['extra-dips']=max((row['formal_snr']**2 for row in result.get('shadows',{}).get('peaks',[])),default=None)
    return scores


def summarize_diagnostics(reference,trials,*,procedure,input_set,threshold=10.):
    """Identical upstream trials for each method; coarse, per-target evidence."""
    accepted={trial['id']:trial for trial in trials if trial.get('procedure')==procedure and
              trial.get('input_set')==input_set and trial.get('state')=='complete'}
    rows=[]
    for method,score in diagnostic_scores(reference).items():
        nulls=[diagnostic_scores(trial['result'])[method] for trial in accepted.values() if trial['kind']=='null']
        injections=[trial for trial in accepted.values() if trial['kind']=='injection']
        exceed=sum(score is not None and (value or 0.)>=score for value in nulls)
        cells={}
        for trial in injections:
            cell=trial.get('cell',{});identifier=json_identity(cell)
            group=cells.setdefault(identifier,{'parameters':cell,'trials':0,'recovered':0})
            group['trials']+=1;value=diagnostic_scores(trial['result'])[method]
            group['recovered']+=int(value is not None and value>=threshold)
        rows.append({'method':method,'reference_score':score,'null_trials':len(nulls),'exceedances':exceed,
            'empirical_tail_probability':(exceed+1)/(len(nulls)+1) if nulls and score is not None else None,
            'resolution':1/(len(nulls)+1) if nulls else None,'threshold':threshold,
            'null_scores':nulls,'injections':[{'id':identifier,**group,
                'binomial_interval_95':interval(group['recovered'],group['trials'])} for identifier,group in cells.items()]})
    return {'procedure':procedure,'input_set':input_set,'methods':rows,
        'scope':'Maximum search scores on matching upstream controls. Injection recovery uses the declared score threshold, not unique parameter recovery. Per-target empirical null, not moon probability or survey-wide significance.'}
