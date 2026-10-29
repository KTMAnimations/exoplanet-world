"""Individual-transit measurements and common input preparation for Moons.

These are planet-only measurements, not moon detections. A fitted moon can bias
their apparent midpoints, durations and radii; the joint photodynamical search
therefore also consumes the original photometry. Covariances here are local
likelihood approximations with measured residual-noise inflation, not posterior
credible intervals or a survey false-alarm probability.
"""
from __future__ import annotations

import json
import math
import hashlib
import numpy as np
from scipy.ndimage import uniform_filter1d
from scipy.optimize import least_squares, brentq
from astropy.timeseries import BoxLeastSquares

from .model import (planet_flux, G, DAY, SOLAR_RADIUS, EARTH_RADIUS, EARTH_MASS,
                    SOLAR_MASS)
from .orbits import orbit_xy
from .encoding import canonical

VERSION = 'moons-measurements-4'
MAX_CADENCES = 1_000_000


def load_curve(path):
    with np.load(path,allow_pickle=False) as saved:
        curve={name:np.asarray(saved[name],dtype=float).copy() for name in ('time','flux','raw','error','sector')}
        curve['metadata']=json.loads(str(saved['metadata'].item()))
        if 'observed_time' in saved:
            observed=np.asarray(saved['observed_time'],dtype=float)
            if observed.ndim!=1 or len(observed)>MAX_CADENCES or not np.isfinite(observed).all() or np.any(np.diff(observed)<=0):
                raise ValueError('Invalid archive sampling times.')
            curve['observed_time']=observed.copy()
    n=len(curve['time'])
    if not 20<=n<=MAX_CADENCES or any(curve[k].shape!=(n,) for k in ('time','flux','raw','error','sector')):
        raise ValueError('Invalid or oversized light-curve arrays.')
    if any(not np.isfinite(curve[k]).all() for k in ('time','flux','error','sector')):
        raise ValueError('Light curve contains nonfinite measurements.')
    if np.any(curve['error']<=0) or np.any(np.diff(curve['time'])<=0):
        raise ValueError('Light-curve errors or time ordering are invalid.')
    exposure=curve['metadata'].get('exposure_seconds')
    if not isinstance(exposure,(int,float)) or not 0<exposure<=3600:
        raise ValueError('The exposure duration is missing or unsupported.')
    return curve


def finite(value):
    return isinstance(value,(int,float)) and not isinstance(value,bool) and math.isfinite(value)


def positive(value):
    return finite(value) and value>0


def seed_planet(target):
    p=target['parameters']
    period=p.get('pl_orbper')
    if not positive(period):
        raise ValueError('A published orbital period is required to locate this known planet.')
    guessed=[]
    epoch=p.get('pl_tranmid')
    epoch=float(epoch)-2457000 if finite(epoch) else 0.
    stellar_radius=p.get('st_rad')
    radius=p.get('pl_ratror')
    if not positive(radius) and positive(stellar_radius) and positive(p.get('pl_rade')):
        radius=p['pl_rade']*EARTH_RADIUS/(stellar_radius*SOLAR_RADIUS)
    if not positive(radius) or radius>=.9:
        radius=.05
        guessed.append('radius ratio initial guess; fitted from photometry')
    axis=p.get('pl_ratdor')
    if not positive(axis) and positive(stellar_radius) and positive(p.get('st_mass')):
        axis=(G*p['st_mass']*SOLAR_MASS*(period*DAY/(2*np.pi))**2)**(1/3)/(stellar_radius*SOLAR_RADIUS)
    if not positive(axis) or axis<=1.01:
        duration=p.get('pl_trandur')
        axis=max(1.1,period*24/(np.pi*duration)) if positive(duration) else max(2.,period**(2/3)*4.2)
        guessed.append('scaled orbital radius initial guess; fitted from photometry')
    impact=p.get('pl_imppar')
    if not finite(impact) or not 0<=impact<1+radius:
        impact=.3
        guessed.append('impact parameter initial guess; fitted from photometry')
    eccentricity=p.get('pl_orbeccen')
    if not finite(eccentricity) or not 0<=eccentricity<.95:
        eccentricity=0.
        guessed.append('circular planetary orbit assumed until constrained')
    omega=p.get('pl_orblper')
    if not finite(omega):
        omega=90.
        if eccentricity:
            guessed.append('planetary argument of pericentre requires a prior')
    planet=dict(period=float(period),epoch=epoch,a_rs=float(axis),radius_ratio=float(radius),
                impact=float(impact),q1=.36,q2=.3,eccentricity=float(eccentricity),omega=float(omega))
    if positive(stellar_radius):
        planet['stellar_radius_m']=stellar_radius*SOLAR_RADIUS
    if positive(p.get('pl_bmasse')):
        planet['planet_mass_kg']=p['pl_bmasse']*EARTH_MASS
    return planet,guessed


def phase(time,period,epoch):
    return (time-epoch+period/2)%period-period/2


def transit_duration(planet):
    """Geometric first-to-fourth-contact interval, before exposure integration."""
    p={**planet,'epoch':0.}
    def edge(offset):
        x,y,_=orbit_xy(np.asarray([offset]),p['period'],0.,p['a_rs'],p['impact'],p['eccentricity'],p['omega'])
        return float(np.hypot(x[0],y[0])-1-p['radius_ratio'])
    if edge(0)>=0:
        raise ValueError('The fitted geometry has no central transit.')
    # Stop at quadrature rather than selecting the secondary conjunction.
    bound=p['period']*.25
    left=brentq(edge,-bound,0.,xtol=1e-12)
    right=brentq(edge,0.,bound,xtol=1e-12)
    return right-left


def supersamples(exposure_seconds,duration,planet):
    ingress=max(10.,duration*DAY*planet['radius_ratio']/max(.1,1+planet['radius_ratio']))
    return min(31,max(3,int(math.ceil(exposure_seconds/(ingress/7)))))


def companion_mask(time,companions,target_id):
    mask=np.zeros(len(time),dtype=bool)
    for companion in companions:
        if companion.get('id')==target_id:
            continue
        p=companion.get('parameters',{})
        period,epoch,duration=p.get('pl_orbper'),p.get('pl_tranmid'),p.get('pl_trandur')
        if positive(period) and finite(epoch) and positive(duration):
            mask|=np.abs(phase(time,period,epoch-2457000))<duration/24*.75+.015
    return mask


def locate(curve,target,planet):
    """Catalogue timing seeds windows; observed TDB photometry sets their origin."""
    time,flux,error=curve['time'],curve['flux'],curve['error']
    p=target['parameters']
    duration=p.get('pl_trandur')
    duration=float(duration)/24 if positive(duration) else transit_duration(planet)
    duration=float(np.clip(duration,planet['period']*.002,planet['period']*.2))
    cadence=float(np.median(np.diff(time)))
    width=max(5,min(len(time),int(max(4*duration,.5)/cadence)))
    # Only the locating pass uses this smooth baseline; the scientific fits
    # use raw corrected flux and independently fitted local baselines.
    trend=uniform_filter1d(flux,size=width,mode='nearest')
    flattened=flux/np.maximum(trend,1e-6)
    durations=np.unique(np.clip(np.asarray([.6,1.,1.5])*duration,max(cadence,planet['period']*.001),planet['period']*.25))
    power=BoxLeastSquares(time,flattened,error/np.maximum(trend,1e-6)).power(
        [planet['period']],durations,oversample=15)
    observed=float(power.transit_time[0])
    # Keep the catalogue integer orbit numbering, but never use an unspecified
    # JD/HJD scale as an observed TDB measurement.
    if finite(p.get('pl_tranmid')):
        cycle=round((observed-planet['epoch'])/planet['period'])
        observed-=cycle*planet['period']
    return {**planet,'epoch':observed}, {'method':'fixed-known-period BLS location; independent local transit fits',
        'catalogue_time_reference':p.get('pl_tranmid_systemref'),
        'catalogue_epoch_is_measurement':False,'depth_snr':float(power.depth_snr[0]),
        'duration_days':duration,'located_duration_days':float(power.duration[0])}


def window_half_width(planet,duration):
    half=2.5*duration
    if positive(planet.get('planet_mass_kg')) and positive(planet.get('stellar_radius_m')):
        star_mass=4*np.pi**2*(planet['a_rs']*planet['stellar_radius_m'])**3/(G*(planet['period']*DAY)**2)
        hill_rs=planet['a_rs']*(1-planet['eccentricity'])*(planet['planet_mass_kg']/(3*star_mass))**(1/3)
        projected_speed=2*np.pi*planet['a_rs']/planet['period']*(1+planet['eccentricity']*np.sin(np.radians(planet['omega'])))/np.sqrt(1-planet['eccentricity']**2)
        half=max(half,duration/2+hill_rs/projected_speed+duration)
    return min(planet['period']*.45,half)


def windows(curve,planet,duration,*,companions=(),target_id=None):
    time=curve['time']
    half=window_half_width(planet,duration)
    # Long-cadence Kepler can have only a few integrations inside a transit.
    # Obtain enough surrounding baseline without changing the native cadence
    # or manufacturing in-transit points. Short-period blends remain bounded.
    if not curve['metadata'].get('legacy_window'):
        half=min(planet['period']*.45,max(half,14*curve['metadata']['exposure_seconds']/DAY))
    first=math.ceil((time[0]-half-planet['epoch'])/planet['period'])
    last=math.floor((time[-1]+half-planet['epoch'])/planet['period'])
    overlap=companion_mask(time,companions,target_id)
    for cycle in range(first,last+1):
        center=planet['epoch']+cycle*planet['period']
        left,right=np.searchsorted(time,[center-half,center+half])
        idx=np.arange(left,right)
        if len(idx)<15 or not np.any(np.abs(time[idx]-center)<duration/2):
            continue
        yield {'cycle':cycle,'center':center,'half_width':half,'time':time[idx],
               'flux':curve['flux'][idx],'raw':curve['raw'][idx],'error':curve['error'][idx],
               'exposure_seconds':curve['metadata']['exposure_seconds'],
               'sector':int(curve['metadata']['sector']),'overlap':overlap[idx]}


def profile_baseline(time,flux,error,model,center,scale,degree=1):
    coordinate=(time-center)/scale
    design=np.column_stack([model*coordinate**i for i in range(degree+1)])
    coefficients=np.linalg.lstsq(design/error[:,None],flux/error,rcond=1e-12)[0]
    fitted=design@coefficients
    return fitted,coefficients,(flux-fitted)/error


def template_fit(curve,planet,duration,*,companions=(),target_id=None,alignment=()):
    """A shared shape estimate; complete inference later refits the original data."""
    pieces=[]
    by_cycle={event['cycle']:event for event in alignment if event.get('midpoint_btjd') is not None}
    for window in windows(curve,planet,duration,companions=companions,target_id=target_id):
        out=(np.abs(window['time']-window['center'])>duration)&~window['overlap']
        if np.sum(out)<5:
            continue
        design=np.column_stack([np.ones(np.sum(out)),(window['time'][out]-window['center'])/window['half_width']])
        coef=np.linalg.lstsq(design/window['error'][out,None],window['flux'][out]/window['error'][out],rcond=None)[0]
        trend=coef[0]+coef[1]*(window['time']-window['center'])/window['half_width']
        aligned=by_cycle.get(window['cycle'])
        center=aligned['midpoint_btjd'] if aligned else window['center']
        stretch=aligned['stretch'] if aligned else 1.
        depth_scale=(planet['radius_ratio']/aligned['radius_ratio'])**2 if aligned else 1.
        relative=(window['time']-center)/stretch
        keep=(np.abs(relative)<1.3*duration)&~window['overlap']&(trend>0)
        pieces.append((relative[keep],1+(window['flux'][keep]/trend[keep]-1)*depth_scale,
                       window['error'][keep]/trend[keep]*depth_scale))
    if not pieces:
        raise ValueError('No transit has enough surrounding baseline for a shape fit.')
    time,flux,error=(np.concatenate([piece[i] for piece in pieces]) for i in range(3))
    # Shape initialization only. Individual and joint fits retain native cadences.
    width=duration/160
    groups=np.floor((time+1.3*duration)/width).astype(int)
    _,inverse=np.unique(groups,return_inverse=True)
    weight=1/error**2
    weights=np.bincount(inverse,weights=weight)
    time=np.bincount(inverse,weights=weight*time)/weights
    flux=np.bincount(inverse,weights=weight*flux)/weights
    error=1/np.sqrt(weights)
    base={**planet,'epoch':0.}
    initial=[0.,planet['radius_ratio'],np.log(planet['a_rs']),planet['impact']/(1+planet['radius_ratio']),planet['q1'],planet['q2']]
    lower=[-duration,.001,np.log(1.01),0.,.001,.001]
    upper=[duration,.8,np.log(max(2000.,planet['a_rs']*2)),.999,.999,.999]
    sample=supersamples(curve['metadata']['exposure_seconds'],duration,planet)
    def unpack(x):
        return {**base,'epoch':x[0],'radius_ratio':x[1],'a_rs':np.exp(x[2]),
                'impact':x[3]*(1+x[1]),'q1':x[4],'q2':x[5]}
    def residual(x):
        try:
            value=planet_flux(time,unpack(x),curve['metadata']['exposure_seconds'],subsamples=sample)
            return (value-flux)/error
        except ValueError:
            return np.full(len(time),1e6)
    fit=least_squares(residual,np.clip(initial,np.asarray(lower)+1e-8,np.asarray(upper)-1e-8),
                      bounds=(lower,upper),x_scale='jac',max_nfev=250)
    shape=unpack(fit.x)
    shape['epoch']+=planet['epoch']
    shape={k:float(v) for k,v in shape.items()}
    return shape,{'converged':bool(fit.success),'evaluations':int(fit.nfev),
                  'chi2':float(np.sum(fit.fun**2)),'degrees_of_freedom':max(1,len(time)-len(fit.x)),
                  'initialisation_bin_days':width,'scope':'shared sector shape estimate; nuisance parameters refit in joint inference'}


def measurement_curves(curve,measurement,*,companions=(),maximum_events=24,maximum_points=160):
    """Display the actual saved event fits; never fit an exomoon for this plot."""
    planet=measurement.get('planet')
    measured={event['cycle']:event for event in measurement.get('events',[]) if event.get('midpoint_btjd') is not None}
    if not planet or not measured:
        return {'events':[],'available_events':0,'scope':'No fitted transits.'}
    selected=set(np.asarray(sorted(measured))[np.unique(np.linspace(0,len(measured)-1,min(maximum_events,len(measured)),dtype=int))])
    output=[]
    for window in windows(curve,planet,transit_duration(planet),companions=companions,target_id=measurement['target']):
        if window['cycle'] not in selected:continue
        event=measured[window['cycle']];keep=~window['overlap']
        time,flux,error=(window[name][keep] for name in ('time','flux','error'))
        shape=planet_flux((time-event['midpoint_btjd'])/event['stretch'],
            {**planet,'epoch':0.,'radius_ratio':event['radius_ratio']},
            window['exposure_seconds']/event['stretch'],subsamples=event['integration_samples'])
        model=shape*np.polynomial.polynomial.polyval((time-event['baseline_center_btjd'])/event['baseline_half_days'],event['baseline'])
        labels=np.minimum(maximum_points-1,((time-time[0])/max(1e-12,np.ptp(time))*maximum_points).astype(int))
        normal=float(np.median(flux));points=[]
        for label in np.unique(labels):
            mask=labels==label;weight=1/error[mask]**2;weight/=np.sum(weight)
            fitted=round(float(np.sum(model[mask]*weight)/normal),9)
            points.append([round(float(np.sum(time[mask]*weight)),8),round(float(np.sum(flux[mask]*weight)/normal),9),
                fitted,fitted,round(float(np.sqrt(np.sum((error[mask]*weight)**2))/normal),9),int(np.sum(mask))])
        output.append({'cycle':window['cycle'],'sector':window['sector'],'held_out':False,'has_moon':False,
            'center_btjd':event['midpoint_btjd'],'columns':['time_btjd','observed_flux','transit_fit','transit_fit','error','cadences'],
            'points':points,'original_points':len(time)})
    return {'events':output,'available_events':len(measured),'sampled_events':len(output)<len(measured),
            'scope':'Binned for display; measurements use the original cadences.'}


def residual_beta(time,residual):
    """Measured time-averaging inflation at 5–30 minute scales, never below one."""
    if len(time)<20:
        return 1.
    white=float(np.std(residual,ddof=1))
    if not white>0:
        return 1.
    beta=1.
    for minutes in (5,10,20,30):
        labels=np.floor((time-time[0])/(minutes/1440)).astype(int)
        means=[];counts=[]
        for label in np.unique(labels):
            selected=residual[labels==label]
            if len(selected)>=2:
                means.append(float(np.mean(selected)));counts.append(len(selected))
        if len(means)>=4:
            expected=white*np.sqrt(np.mean(1/np.asarray(counts))*len(means)/(len(means)-1))
            beta=max(beta,float(np.std(means,ddof=1))/expected)
    return beta


def measure_event(window,planet,duration,*,baseline_degree=1):
    usable=~window['overlap']
    time,flux,error=(window[name][usable] for name in ('time','flux','error'))
    center=window['center'];half=window['half_width']
    if len(time)<20:
        return {'cycle':window['cycle'],'sector':window['sector'],'state':'insufficient-data','reason':'Too few uncontaminated cadences.'}
    sample=supersamples(window['exposure_seconds'],duration,planet)
    base={**planet,'epoch':0.}
    def model(x):
        return planet_flux((time-center-x[0])/x[1],{**base,'radius_ratio':x[2]},
                           window['exposure_seconds']/x[1],subsamples=sample)
    def residual(x):
        try:
            return profile_baseline(time,flux,error,model(x),center,half,baseline_degree)[2]
        except ValueError:
            return np.full(len(time),1e6)
    lower=np.asarray([-duration,.4,max(.001,planet['impact']-1+1e-4)])
    upper=np.asarray([duration,2.5,min(.8,max(.2,planet['radius_ratio']*3))])
    initial=np.clip([0.,1.,planet['radius_ratio']],lower+1e-7,upper-1e-7)
    fit=least_squares(residual,initial,bounds=(lower,upper),x_scale='jac',max_nfev=150,
                      diff_step=[1e-4,1e-4,1e-4])
    fitted,baseline,standardized=profile_baseline(time,flux,error,model(fit.x),center,half,baseline_degree)
    degrees=max(1,len(time)-len(fit.x)-baseline_degree-1)
    chi2=float(np.sum(standardized**2))
    noise_region=np.abs(time-center)>min(half*.8,max(1.5*duration,half-duration))
    if np.sum(noise_region)>=20:
        # A possible moon dip is a signal to search, not a noise estimate.
        # Estimate inflation outside the protected planet/Hill window.
        noise_residual=standardized[noise_region]
        noise_scale=max(1.,float(np.var(noise_residual,ddof=1)))
        beta=residual_beta(time[noise_region],noise_residual)
        noise_scope='outside the protected planet/Hill window'
    else:
        noise_scale=max(1.,chi2/degrees)
        beta=residual_beta(time,standardized)
        noise_scope='full-window fallback; baseline noise is weakly constrained'
    information=fit.jac.T@fit.jac
    covariance=np.linalg.pinv(information,rcond=1e-12)*noise_scale*beta**2
    uncertainty=np.sqrt(np.maximum(0,np.diag(covariance)))
    event_planet={**planet,'radius_ratio':float(fit.x[2])}
    try:
        unscaled=transit_duration(event_planet)
        measured_duration=unscaled*fit.x[1]
        step=max(1e-6,fit.x[2]*1e-4)
        derivative=(transit_duration({**event_planet,'radius_ratio':fit.x[2]+step})-unscaled)/step
        grad=np.asarray([0.,unscaled,fit.x[1]*derivative])
        duration_error=math.sqrt(max(0,float(grad@covariance@grad)))
    except ValueError:
        measured_duration=duration*fit.x[1]
        duration_error=duration*uncertainty[1]
    near=(np.abs((fit.x-lower)/(upper-lower))<1e-3)|(np.abs((upper-fit.x)/(upper-lower))<1e-3)
    flags=[]
    if not fit.success:flags.append('Transit fit reached its evaluation limit.')
    if np.any(near):flags.append('A fitted parameter is at its search boundary.')
    if np.linalg.matrix_rank(information)<3:flags.append('Transit parameters are not independently constrained.')
    if np.any(window['overlap']):flags.append('Overlapping known-planet cadences excluded.')
    if not (np.any(time<center-measured_duration/2) and np.any(time>center+measured_duration/2)):
        flags.append('Transit or surrounding baseline is incomplete.')
    if beta>2:flags.append('Time-correlated residuals inflate the uncertainties.')
    if uncertainty[0]<=0 or uncertainty[0]>duration/2:flags.append('Midpoint is weakly constrained.')
    raw=window['raw'][usable]
    out=np.abs(time-center)>duration
    scatter=float(np.std((flux-fitted)[out])) if np.sum(out)>4 else float(np.std(flux-fitted))
    return {'cycle':int(window['cycle']),'sector':int(window['sector']),
            'state':'measured' if not flags else 'flagged','flags':flags,'points':len(time),
            'midpoint_btjd':float(center+fit.x[0]),'midpoint_error_seconds':float(uncertainty[0]*DAY),
            'duration_hours':float(measured_duration*24),'duration_error_hours':float(duration_error*24),
            'radius_ratio':float(fit.x[2]),'radius_error':float(uncertainty[2]),
            'depth_ppm':float(fit.x[2]**2*1e6),'depth_error_ppm':float(2*fit.x[2]*uncertainty[2]*1e6),
            'stretch':float(fit.x[1]),'covariance_parameters':['midpoint_days','duration_scale','radius_ratio'],
            'covariance':covariance.tolist(),'chi2':chi2,'degrees_of_freedom':degrees,'red_noise_beta':beta,
            'noise_variance_scale':noise_scale,'noise_estimation_scope':noise_scope,
            'baseline':baseline.tolist(),'baseline_degree':baseline_degree,'baseline_half_days':float(half),
            'baseline_center_btjd':float(center),'outside_scatter_ppm':scatter*1e6,
            'raw_median':float(np.nanmedian(raw)) if np.any(np.isfinite(raw)) else None,
            'integration_samples':sample,'evaluations':int(fit.nfev)}


def measure_curve(curve,target,*,companions=(),checkpoint=None,emit=lambda value:None,baseline_degree=1):
    if baseline_degree not in (1,2):
        raise ValueError('Unsupported baseline model.')
    seed,assumptions=seed_planet(target)
    digest=hashlib.sha256(canonical({'target':target,'companions':companions,'baseline_degree':baseline_degree,
                                    'metadata':curve['metadata']}).encode())
    # Regenerated controls are identified by their original arrays and exact
    # seeded transformation. Native/WASM floating-point roundoff in the
    # forward model must not discard an otherwise valid transferred checkpoint.
    if curve['metadata'].get('control_id'):
        digest.update(curve['metadata']['control_id'].encode())
    else:
        for name in ('time','flux','error'):
            digest.update(np.ascontiguousarray(curve[name],dtype=np.float64).tobytes())
    run_key=digest.hexdigest()
    if checkpoint and (checkpoint.get('version')!=VERSION or checkpoint.get('run_key')!=run_key):
        raise ValueError('The checkpoint belongs to different inputs or scientific settings.')
    if checkpoint:
        planet=checkpoint['planet'];location=checkpoint['location'];shape=checkpoint['shape'];events=list(checkpoint['events'])
        fit_pass=checkpoint['fit_pass']
    else:
        emit({'stage':'locate','progress':None,'message':'Locating transits'})
        located,location=locate(curve,target,seed)
        emit({'stage':'shape','progress':None,'message':'Fitting transit shape'})
        planet,shape=template_fit(curve,located,location['duration_days'],companions=companions,target_id=target['id'])
        events=[];fit_pass=1
    while fit_pass<=2:
        duration=transit_duration(planet)
        planned=list(windows(curve,planet,duration,companions=companions,target_id=target['id']))
        def report():
            return {'stage':f'measure-{fit_pass}','progress':100*len(events)/len(planned) if planned else None,
                    'completed':len(events),'total':len(planned),'unit':'transits',
                    'message':f'{"Measuring" if fit_pass==1 else "Refining"} transits · pass {fit_pass}/2'}
        emit(report())
        for offset in range(len(events),len(planned)):
            event=measure_event(planned[offset],planet,duration,baseline_degree=baseline_degree)
            events.append(event)
            emit({**report(),
                  'checkpoint':{'version':VERSION,'run_key':run_key,'fit_pass':fit_pass,
                                'planet':planet,'location':location,'shape':shape,'events':events.copy()}})
        if fit_pass==2 or not events:break
        emit({'stage':'shape','progress':None,'message':'Refining transit shape'})
        refined,refinement=template_fit(curve,planet,duration,companions=companions,target_id=target['id'],alignment=events)
        planet=refined;shape={**refinement,'initial_fit':shape,'alignment':'individual midpoint, duration and depth estimates'}
        events=[];fit_pass=2
        emit({'stage':'shape','progress':None,'message':'Transit shape refined',
              'checkpoint':{'version':VERSION,'run_key':run_key,'fit_pass':fit_pass,
                            'planet':planet,'location':location,'shape':shape,'events':[]}})
    from .coverage import sampling
    return {'version':VERSION,'run_key':run_key,'state':'measurements' if events else 'no-observed-transits',
            'target':target['id'],'sector':int(curve['metadata']['sector']),'planet':planet,
            'mission':curve['metadata'].get('mission') or 'TESS','coverage':sampling(curve,planet,events),
            'location':location,'template':shape,'events':events,'assumptions':assumptions,
            'input':curve['metadata'],'baseline_degree':baseline_degree,
            'uncertainty_method':'local profiled-likelihood covariance; reduced-chi2 and time-averaging inflation',
            'scientific_status':'Measurements only; moon interpretation and calibrated sensitivity pending.'}
