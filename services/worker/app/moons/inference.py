"""Checkpointed joint photodynamical fitting of all retained transit windows.

This is a bounded optimisation/search, not a Bayesian posterior sampler.
Likelihood improvements and BIC are diagnostics; only matching upstream
injection/null experiments can calibrate the search's selection rule. A budget
exit remains an incomplete search, and optimizer convergence does not prove
that every moon-period alias has been explored.
"""
from __future__ import annotations

import hashlib
import json
import math
import numpy as np
from scipy.optimize import least_squares

from .model import planet_flux,moon_flux,moon_geometry,G,DAY
from .measurements import transit_duration,windows,profile_baseline,supersamples
from .indicators import combine_measurements
from .encoding import canonical

VERSION='moons-joint-search-5'
MOON_DIMENSIONS=8


def portable_rng_state(generator):
    """PCG64's 128-bit state must survive JavaScript's 53-bit JSON integers."""
    value=generator.bit_generator.state
    return {**value,'state':{name:str(number) for name,number in value['state'].items()}}


def restore_rng_state(value):
    if not isinstance(value,dict) or value.get('bit_generator')!='PCG64':
        raise ValueError('Unsupported checkpoint random generator.')
    state={}
    for name in ('state','inc'):
        number=value['state'][name]
        if not isinstance(number,str) or not number.isascii() or not number.isdecimal() or len(number)>39:
            raise ValueError('The checkpoint random state must use exact decimal strings.')
        state[name]=int(number)
        if not 0<=state[name]<2**128:raise ValueError('Invalid random-generator state.')
    return {**value,'state':state}


def data_identity(groups,configuration):
    digest=hashlib.sha256(canonical(configuration).encode())
    for group in groups:
        digest.update(canonical([group['cycle'],group['sector'],group['exposure_seconds'],group.get('control_id')]).encode())
        for key in ('time',) if group.get('control_id') else ('time','flux','error'):
            digest.update(np.ascontiguousarray(group[key],dtype=np.float64).tobytes())
    return digest.hexdigest()


def joint_groups(curves,measurements,*,companions=()):
    if len(curves)!=len(measurements):
        raise ValueError('Every sector must have its matching measurement record.')
    groups=[];used_times=set();omitted=0
    reference=measurements[0]['planet']
    for curve,measurement in zip(curves,measurements):
        if int(curve['metadata']['sector'])!=measurement['sector']:
            raise ValueError('Measurement sector does not match its light curve.')
        planet=measurement['planet'];duration=transit_duration(planet)
        by_cycle={event['cycle']:event for event in measurement['events'] if event.get('midpoint_btjd') is not None}
        for window in windows(curve,planet,duration,companions=companions,target_id=measurement['target']):
            # Do not gate joint inference on a significant timing signal or on
            # the apparent planet-only measurement being unflagged.
            event=by_cycle.get(window['cycle'])
            use=~window['overlap']
            unique=np.asarray([float(t) not in used_times for t in window['time']])
            omitted+=int(np.sum(use&~unique))
            use&=unique
            if np.sum(use)<20:continue
            used_times.update(map(float,window['time'][use]))
            scale=np.sqrt(event['noise_variance_scale'])*event['red_noise_beta'] if event else 1.
            groups.append({'time':window['time'][use],'flux':window['flux'][use],
                           'error':window['error'][use]*scale,
                           'cycle':round((window['center']-reference['epoch'])/reference['period']),
                           'source_cycle':window['cycle'],
                           'center':window['center'],'half_width':window['half_width'],
                           'sector':window['sector'],'exposure_seconds':window['exposure_seconds'],
                           'control_id':curve['metadata'].get('control_id'),
                           'subsamples':supersamples(window['exposure_seconds'],duration,planet)})
    groups.sort(key=lambda group:(group['cycle'],group['sector']))
    if sum(len(group['time']) for group in groups)>8_000_000:
        raise ValueError('This joint fit requires a larger native resource allocation; no sectors were silently omitted.')
    return groups,{'duplicate_cadences_omitted':omitted,'sectors':sorted({g['sector'] for g in groups}),
                   'points':sum(len(g['time']) for g in groups),'transit_windows':len(groups)}


def evaluate(groups,planet,moon=None,*,degree=1,residuals=False):
    values=[];chi2=0.
    for group in groups:
        if moon is None:
            shape=planet_flux(group['time'],planet,group['exposure_seconds'],subsamples=group['subsamples'])
        else:
            shape=moon_flux(group['time'],planet,moon,group['exposure_seconds'],subsamples=group['subsamples'])
        _,_,residual=profile_baseline(group['time'],group['flux'],group['error'],shape,
                                      group['center'],group['half_width'],degree)
        if residuals:values.append(residual)
        else:chi2+=float(residual@residual)
    return np.concatenate(values) if residuals else chi2


def review_curves(groups,fit,*,maximum_events=48,maximum_points=160):
    """Compact plotting evidence; fitting always uses the original cadences."""
    if not groups or not fit.get('planet') or not fit.get('moon'):
        return {'events':[],'available_events':len(groups),'scope':'No joint fitted light curve is available yet.'}
    selected=np.unique(np.linspace(0,len(groups)-1,min(maximum_events,len(groups)),dtype=int))
    events=[];degree=fit['baseline_degree']
    for index in selected:
        group=groups[index];time=group['time'];flux=group['flux'];error=group['error']
        planet=planet_flux(time,fit['baseline']['planet'],group['exposure_seconds'],subsamples=group['subsamples'])
        moon=moon_flux(time,fit['planet'],fit['moon'],group['exposure_seconds'],subsamples=group['subsamples'])
        planet=profile_baseline(time,flux,error,planet,group['center'],group['half_width'],degree)[0]
        moon=profile_baseline(time,flux,error,moon,group['center'],group['half_width'],degree)[0]
        labels=np.minimum(maximum_points-1,((time-time[0])/max(1e-12,np.ptp(time))*maximum_points).astype(int))
        normal=float(np.median(flux));values=[]
        for label in np.unique(labels):
            keep=labels==label;weight=1/error[keep]**2;weight/=np.sum(weight)
            values.append([round(float(np.sum(time[keep]*weight)),8),
                *[round(float(np.sum(array[keep]*weight)/normal),9) for array in (flux,planet,moon)],
                round(float(np.sqrt(np.sum((error[keep]*weight)**2))/normal),9),int(np.sum(keep))])
        events.append({'cycle':group.get('source_cycle',group['cycle']),'sector':group['sector'],
            'held_out':group['cycle'] in fit['held_out_cycles'],'center_btjd':group['center'],
            'columns':['time_btjd','observed_flux','planet_fit','moon_fit','error','cadences'],
            'points':values,'original_points':len(time)})
    return {'events':events,'available_events':len(groups),
            'scope':'Inverse-variance bins for display only; the joint fit used all retained original cadences.',
            'sampled_events':len(selected)<len(groups)}


def planet_space(groups,planet):
    time=np.concatenate([group['time'] for group in groups])
    anchor=planet['epoch']+round((float(np.median(time))-planet['epoch'])/planet['period'])*planet['period']
    base={**planet,'epoch':anchor}
    duration=transit_duration(base)
    period_range=min(.02,max(1e-5,2*duration/max(np.ptp(time),planet['period'])))
    # These are explicit search bounds, not a claimed astrophysical prior PDF.
    lower=np.asarray([-duration,max(.001,base['radius_ratio']*.5),np.log(max(1.01,base['a_rs']*.5)),0.,.001,.001,-period_range])
    upper=np.asarray([duration,min(.8,base['radius_ratio']*1.7),np.log(base['a_rs']*2),.999,.999,.999,period_range])
    initial=np.asarray([0.,base['radius_ratio'],np.log(base['a_rs']),base['impact']/(1+base['radius_ratio']),base['q1'],base['q2'],0.])
    return base,lower,upper,np.clip(initial,lower+1e-8,upper-1e-8)


def decode_planet(values,base):
    return {**base,'epoch':float(base['epoch']+values[0]),'radius_ratio':float(values[1]),
            'a_rs':float(np.exp(values[2])),'impact':float(values[3]*(1+values[1])),
            'q1':float(values[4]),'q2':float(values[5]),'period':float(base['period']*(1+values[6]))}


def fit_planet(groups,planet,*,degree=1,emit=lambda value:None):
    base,lower,upper,initial=planet_space(groups,planet)
    size=sum(len(group['time']) for group in groups);calls=0
    def residual(values):
        nonlocal calls
        calls+=1
        if calls%32==0:emit({'stage':'planet-fit','progress':None,'message':'Fitting planet orbit','evaluations':calls})
        try:return evaluate(groups,decode_planet(values,base),degree=degree,residuals=True)
        except ValueError:return np.full(size,1e6)
    fitted=least_squares(residual,initial,bounds=(lower,upper),x_scale='jac',max_nfev=180)
    return {'planet':decode_planet(fitted.x,base),'chi2':float(fitted.fun@fitted.fun),
            'converged':bool(fitted.success),'model_evaluations':calls,'parameters':len(initial),
            'parameter_values':fitted.x.tolist(),'base':base,'lower':lower.tolist(),'upper':upper.tolist(),
            'covariance':(np.linalg.pinv(fitted.jac.T@fitted.jac,rcond=1e-12)*
                          max(1.,float(fitted.fun@fitted.fun)/max(1,size-len(initial)-(degree+1)*len(groups)))).tolist()}


def decode_moon(unit,planet):
    mass_ratio=10**(-5+math.log10(.2/1e-5)*unit[0])
    radius_ratio=planet['radius_ratio']*(.01+.89*unit[1])
    eccentricity=.6*unit[6]
    radius=planet['stellar_radius_m'];mass=planet['planet_mass_kg']
    star_mass=4*np.pi**2*(planet['a_rs']*radius)**3/(G*(planet['period']*DAY)**2)
    hill=planet['a_rs']*(1-planet['eccentricity'])*(mass/(3*star_mass))**(1/3)
    roche=2.44*radius_ratio/mass_ratio**(1/3)
    inner=max(planet['radius_ratio']+radius_ratio,roche)/(1-eccentricity)
    outer=.95*hill/(1+eccentricity)
    if inner>=outer:raise ValueError('No admitted satellite orbit for these masses and radii.')
    axis=inner*(outer/inner)**unit[2]
    period=2*np.pi*np.sqrt((axis*radius)**3/(G*mass*(1+mass_ratio)))/DAY
    return {'mass_ratio':float(mass_ratio),'radius_ratio':float(radius_ratio),'period':float(period),
            'phase':float(unit[3]),'inclination':float(np.degrees(np.arccos(2*unit[4]-1))),
            'node':float(unit[5]*360),'eccentricity':float(eccentricity),'omega':float(unit[7]*360)}


def differential_search(objective,dimensions,*,budget=4096,seed=0,checkpoint=None,
                        initial=None,initial_spread=None,emit=lambda value:None,checkpoint_every=32):
    """DE/rand/1/bin with a deterministic, resumable per-evaluation state.

    An interrupted worker resumes its exact population, cursor and PCG state.
    Repeated independent searches use different seeds and separate task IDs.
    """
    population_size=max(32,dimensions*6)
    if budget<population_size or not 0<=seed<2**32 or budget>10_000_000:
        raise ValueError('Invalid physical search budget or seed.')
    if checkpoint:
        population=np.asarray(checkpoint['population'],dtype=float)
        energies=np.asarray([1e100 if e is None else e for e in checkpoint['energies']],dtype=float)
        if population.shape!=(population_size,dimensions) or energies.shape!=(population_size,):
            raise ValueError('The search checkpoint has incompatible dimensions.')
        if not np.isfinite(population).all() or np.any((population<0)|(population>1)):
            raise ValueError('Invalid search checkpoint coordinates.')
        rng=np.random.default_rng();rng.bit_generator.state=restore_rng_state(checkpoint['rng'])
        evaluations=int(checkpoint['evaluations']);cursor=int(checkpoint['cursor'])
        if not 0<=evaluations<=budget or not 0<=cursor<population_size:
            raise ValueError('Invalid search checkpoint position.')
        generations=int(checkpoint['generations']);history=list(checkpoint['history'])
    else:
        rng=np.random.default_rng(seed)
        population=np.column_stack([(rng.permutation(population_size)+rng.random(population_size))/population_size for _ in range(dimensions)])
        if initial is not None:
            start=np.asarray(initial,dtype=float)
            if start.shape!=(dimensions,):raise ValueError('Invalid search initialisation.')
            if initial_spread is not None:
                spread=np.asarray(initial_spread,dtype=float)
                if spread.ndim!=1 or not 0<len(spread)<=dimensions or not np.isfinite(spread).all() or np.any(spread<=0):
                    raise ValueError('Invalid initial parameter spread.')
                # The known planet is already strongly measured. Initialise
                # most nuisance coordinates around that measurement, while
                # keeping broad starts and the full bounds available to DE.
                # Satellite coordinates still span their entire search space.
                nearby=int(population_size*.9)
                population[:nearby,:len(spread)]=np.clip(
                    start[:len(spread)]+rng.normal(size=(nearby,len(spread)))*spread,0,1)
            population[0]=np.clip(start,0,1)
        energies=np.full(population_size,1e100)
        evaluations=cursor=generations=0;history=[]
    def state():
        return {'population':population.tolist(),'energies':[None if e>=1e99 else float(e) for e in energies],
                'rng':portable_rng_state(rng),'evaluations':evaluations,'cursor':cursor,
                'generations':generations,'history':history[-32:]}
    while evaluations<budget:
        if evaluations<population_size:
            proposal=population[cursor].copy()
        else:
            choices=np.delete(np.arange(population_size),cursor)
            a,b,c=rng.choice(choices,3,replace=False)
            origin=population[np.argmin(energies)] if rng.random()<.25 else population[a]
            mutant=origin+rng.uniform(.5,1.)*(population[b]-population[c])
            mutant=np.where((mutant>=0)&(mutant<=1),mutant,rng.random(dimensions))
            cross=rng.random(dimensions)<.8;cross[rng.integers(dimensions)]=True
            proposal=np.where(cross,mutant,population[cursor])
        value=float(objective(proposal))
        if not math.isfinite(value):value=1e100
        if value<=energies[cursor]:
            population[cursor]=proposal;energies[cursor]=value
        evaluations+=1;cursor=(cursor+1)%population_size
        if cursor==0:
            generations+=1
            history.append(float(np.min(energies)))
        if evaluations%checkpoint_every==0 or evaluations==budget:
            emit({'evaluations':evaluations,'budget':budget,'checkpoint':state()})
    valid=energies<1e99
    spread=float(np.std(energies[valid])) if np.any(valid) else None
    improvement=history[-6]-history[-1] if len(history)>=6 else None
    converged=bool(np.all(valid) and spread is not None and spread<.1 and improvement is not None and improvement<.01)
    best=int(np.argmin(energies))
    return {'best':population[best].tolist() if energies[best]<1e99 else None,
            'chi2':float(energies[best]) if energies[best]<1e99 else None,'evaluations':evaluations,
            'converged':converged,'population_chi2_std':spread,'recent_best_improvement':improvement,
            'state':state(),'convergence_scope':'optimizer population only; global alias completeness and posterior convergence are not established'}


def search(groups,measurements,*,budget=4096,seed=0,checkpoint=None,baseline_degree=1,emit=lambda value:None):
    cycles=sorted({group['cycle'] for group in groups})
    if len(cycles)<3:
        return {'version':VERSION,'state':'insufficient-transits','observed_transits':len(cycles),
                'reason':'At least three observed events are needed for this joint orbital search.','moon_confirmed':False}
    seed_planet=dict(measurements[0]['planet'])
    if not all(seed_planet.get(key,0)>0 for key in ('stellar_radius_m','planet_mass_kg')):
        return {'version':VERSION,'state':'physical-priors-needed',
                'reason':'Stellar radius and planet mass constraints are required; timing and shadow indicators remain available.',
                'moon_confirmed':False}
    config={'version':VERSION,'seed':seed,'baseline_degree':baseline_degree,'initial_planet':seed_planet}
    run_key=data_identity(groups,config)
    if checkpoint and checkpoint.get('run_key')!=run_key:
        raise ValueError('The joint search checkpoint belongs to different inputs or settings.')
    holdout=set(cycles[-max(1,len(cycles)//5):]) if len(cycles)>=6 else set()
    training=[g for g in groups if g['cycle'] not in holdout]
    validation=[g for g in groups if g['cycle'] in holdout]
    if checkpoint:
        baseline=checkpoint['baseline']
    else:
        emit({'stage':'planet-fit','progress':None,'message':'Fitting planet orbit'})
        baseline=fit_planet(training,seed_planet,degree=baseline_degree,emit=emit)
    lower=np.asarray(baseline['lower']);upper=np.asarray(baseline['upper']);base=baseline['base']
    def decode(unit):
        planet=decode_planet(lower+unit[:7]*(upper-lower),base)
        return planet,decode_moon(unit[7:],planet)
    def objective(unit):
        try:
            planet,moon=decode(unit)
            return evaluate(training,planet,moon,degree=baseline_degree)
        except (ValueError,FloatingPointError,OverflowError):return 1e100
    def report(value):
        emit({'stage':'moon-fit','progress':100*value['evaluations']/budget,
              'message':'Testing exomoon orbits','completed':value['evaluations'],'total':budget,'unit':'configurations',
              'checkpoint':{'version':VERSION,'run_key':run_key,'baseline':baseline,'search':value['checkpoint']}})
    initial=np.r_[(np.asarray(baseline['parameter_values'])-lower)/(upper-lower),
                  [.7,.12,.5,.5,.5,.0,.0,.0]]
    completed=checkpoint['search']['evaluations'] if checkpoint else 0
    emit({'stage':'moon-fit','progress':100*completed/budget,'message':'Testing exomoon orbits',
          'completed':completed,'total':budget,'unit':'configurations'})
    optimized=differential_search(objective,7+MOON_DIMENSIONS,budget=budget,seed=seed,
        checkpoint=checkpoint.get('search') if checkpoint else None,initial=initial,
        initial_spread=np.clip(2*np.sqrt(np.maximum(0,np.diag(baseline['covariance'])))/(upper-lower),.001,.1),emit=report)
    emit({'stage':'validation','progress':None,'message':'Checking predictions'})
    common={'version':VERSION,'run_key':run_key,'moon_confirmed':False,'seed':seed,'budget':budget,
            'evaluations':optimized['evaluations'],'baseline':baseline,'baseline_degree':baseline_degree,
            'training_cycles':[c for c in cycles if c not in holdout],'held_out_cycles':sorted(holdout),
            'search_bounds':{'mass_ratio':[1e-5,.2],'radius_relative_to_planet':[.01,.9],
                'eccentricity':[0,.6],'inclination_degrees':[0,180],'node_degrees':[0,360],
                'orbital_region':'outside contact/fluid Roche, inside 0.95 instantaneous Hill radius at apsides'},
            'assumptions':['Nested Keplerian orbits; long-term stability not proven.',
                'Planet mass, stellar radius and planetary eccentricity conditional on recorded catalogue/fit values.',
                'Ninety percent of initial planet coordinates start near the measured planet fit; satellite starts span the search bounds.',
                'Profiled polynomial baselines and measured residual-noise inflation; no posterior probability inferred.'],
            'convergence':{key:optimized[key] for key in ('converged','population_chi2_std','recent_best_improvement','convergence_scope')}}
    if optimized['best'] is None:
        return {**common,'state':'no-admissible-model-sampled',
                'reason':'This bounded search sampled no admissible moon model; it is not an exclusion of moons.'}
    planet,moon=decode(optimized['best'])
    improvement=baseline['chi2']-optimized['chi2']
    n=sum(len(g['time']) for g in training)
    validation_result={'state':'insufficient-held-out-events'}
    if validation:
        base_chi=evaluate(validation,baseline['planet'],degree=baseline_degree)
        moon_chi=evaluate(validation,planet,moon,degree=baseline_degree)
        validation_result={'state':'evaluated','planet_chi2':base_chi,'moon_chi2':moon_chi,
                           'delta_chi2':base_chi-moon_chi,
                           'scope':'Shared orbital parameters predicted held-out events; local flux baselines fitted to each event.'}
    alternatives=[]
    if baseline_degree==1:
        emit({'stage':'alternatives','progress':None,'message':'Testing alternative models'})
        flexible=fit_planet(training,baseline['planet'],degree=2)
        alternatives.append({'model':'planet with quadratic local trends','chi2':flexible['chi2'],
            'delta_bic_vs_moon':flexible['chi2']-optimized['chi2']+(len(training)-MOON_DIMENSIONS)*np.log(n),
            'converged':flexible['converged'],'scope':'Detrending alternative; not a complete stellar-activity model.'})
    # Free per-transit shapes cover an intentionally flexible timing/shape
    # alternative without assigning an invented perturbing planet or starspot.
    trained={(group['sector'],group.get('source_cycle',group['cycle'])) for group in training}
    free=sum(event['chi2']/max(1.,event['noise_variance_scale']*event['red_noise_beta']**2)
             for result in measurements for event in result['events']
             if event.get('midpoint_btjd') is not None and (event['sector'],event['cycle']) in trained)
    alternatives.append({'model':'independent transit timing/duration/depth','chi2':float(free),
                         'scope':'Diagnostic from per-event fits; correlated across shared shape and not a physical companion solution.'})
    return {**common,'state':'fit-complete' if optimized['converged'] else 'search-budget-reached',
            'planet':planet,'moon':moon,'geometry':moon_geometry(planet,moon),'chi2':optimized['chi2'],
            'delta_chi2':improvement,'delta_bic':float(improvement-MOON_DIMENSIONS*np.log(n)),
            'held_out':validation_result,'alternatives':alternatives,
            'interpretation':'A fitted hypothesis awaiting independent runs and matching injection/null calibration.'}
