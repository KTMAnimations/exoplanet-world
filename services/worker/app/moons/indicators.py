"""Complementary exomoon indicators, never automatic discovery probabilities."""
from __future__ import annotations

import math
import numpy as np

from .measurements import DAY, planet_flux, transit_duration, windows, profile_baseline

VERSION='moons-indicators-2'


def usable(event):
    return event.get('state')=='measured' and all(
        isinstance(event.get(k),(int,float)) and math.isfinite(event[k]) and event[k]>0
        for k in ('midpoint_error_seconds','duration_error_hours','radius_error'))


def linear_fit(design,values,errors):
    weighted=design/errors[:,None]
    coefficients=np.linalg.lstsq(weighted,values/errors,rcond=1e-12)[0]
    residual=values-design@coefficients
    chi2=float(np.sum((residual/errors)**2))
    covariance=np.linalg.pinv(weighted.T@weighted,rcond=1e-12)
    return coefficients,residual,chi2,covariance


def period_scan(cycles,values,errors,*,sectors=None,linear=False,max_frequencies=4096):
    if len(cycles)<6 or np.ptp(cycles)<3:
        return {'state':'insufficient-events','points':len(cycles)}
    x=np.asarray(cycles,dtype=float);x=x-x.mean()
    y=np.asarray(values,dtype=float);err=np.asarray(errors,dtype=float)
    columns=[np.ones(len(x))]
    if linear:columns.append(x)
    if sectors is not None:
        for sector in np.unique(sectors)[1:]:
            columns.append((sectors==sector).astype(float))
    base=np.column_stack(columns)
    if len(x)<base.shape[1]+4:
        return {'state':'insufficient-events','points':len(x)}
    _,_,null_chi2,_=linear_fit(base,y,err)
    desired=max(32,int(np.ceil(np.ptp(x)*4)))
    frequencies=np.linspace(1/(2*np.ptp(x)),.5,min(max_frequencies,desired))
    peaks=[];spectrum=[];best=None
    for frequency in frequencies:
        angle=2*np.pi*frequency*x
        design=np.column_stack([base,np.sin(angle),np.cos(angle)])
        coef,_,chi2,cov=linear_fit(design,y,err)
        if np.linalg.matrix_rank(design)<design.shape[1]:
            continue
        improvement=max(0.,null_chi2-chi2)
        sampling_power=float(abs(np.sum(np.exp(1j*angle)/err**2)/np.sum(1/err**2))**2)
        spectrum.append([float(1/frequency),improvement,sampling_power])
        if best is None or improvement>best[0]:
            best=(improvement,frequency,coef.copy())
        peaks.append({'frequency_per_orbit':float(frequency),'period_in_planet_orbits':float(1/frequency),
                      'delta_chi2':max(0.,null_chi2-chi2),'amplitude':float(np.hypot(coef[-2],coef[-1])),
                      'phase_radians':float(np.arctan2(coef[-1],coef[-2])),
                      'amplitude_components_covariance':cov[-2:,-2:].tolist()})
    ordered=sorted(peaks,key=lambda p:-p['delta_chi2'])
    independent=[]
    for peak in ordered:
        if all(abs(peak['frequency_per_orbit']-other['frequency_per_orbit'])>1/np.ptp(x) for other in independent):
            independent.append(peak)
        if len(independent)==8:break
    fold=None
    if best is not None:
        _,frequency,coef=best
        phase=(x*frequency)%1
        adjusted=y-base@coef[:-2]
        grid=np.linspace(0,1,161)
        fold={'points':[[float(p),float(v),float(e)] for p,v,e in zip(phase,adjusted,err)],
              'model':[[float(p),float(coef[-2]*np.sin(2*np.pi*p)+coef[-1]*np.cos(2*np.pi*p))] for p in grid],
              'period_in_planet_orbits':float(1/frequency)}
    return {'state':'screened','points':len(x),'null_chi2':null_chi2,'spectrum':spectrum,'fold':fold,
            'frequencies_tested':len(peaks),'frequency_grid_capped':desired>max_frequencies,
            'frequency_range_per_orbit':[float(frequencies[0]),float(frequencies[-1])],
            'nuisance_model':'constant'+(' + linear ephemeris' if linear else '')+(' + sector offsets' if sectors is not None else ''),
            'peaks':independent,'calibration':'Pending upstream injection/null controls; delta chi-square is not a global significance.'}


def combine_measurements(results):
    all_events=[{**event,'measurement_sector':result['sector']} for result in results for event in result.get('events',[])]
    measured=[event for event in all_events if usable(event)]
    # Sectors can touch the same physical event. Without disjoint cadence proof,
    # retain one measurement rather than count it as two independent transits.
    by_cycle={}
    duplicates=[]
    period=next(((r.get('planet') or {}).get('period') for r in results if (r.get('planet') or {}).get('period',0)>0),None)
    origin=min((event['midpoint_btjd'] for event in measured),default=0.)
    for event in sorted(measured,key=lambda e:e['midpoint_error_seconds']):
        epoch=round((event['midpoint_btjd']-origin)/period) if period else event['cycle']
        event['epoch_number']=epoch
        if epoch in by_cycle:
            duplicates.append({'cycle':event['cycle'],'sector':event['sector']})
        else:by_cycle[epoch]=event
    events=sorted(by_cycle.values(),key=lambda e:e['epoch_number'])
    answer={'version':VERSION,'state':'insufficient-events','events':events,
            'all_event_count':len(all_events),'usable_event_count':len(events),
            'excluded_event_count':len(all_events)-len(events),'duplicate_epoch_measurements':duplicates,
            'moon_confirmed':False}
    if len(events)<3:
        return answer
    cycles=np.asarray([event['epoch_number'] for event in events],dtype=float)
    mids=np.asarray([event['midpoint_btjd'] for event in events])
    errors=np.asarray([event['midpoint_error_seconds'] for event in events])/DAY
    pivot=float(np.mean(cycles));reference=float(np.mean(mids))
    design=np.column_stack([np.ones(len(cycles)),cycles-pivot])
    coef,residual,chi2,cov=linear_fit(design,mids-reference,errors)
    inflation=max(1.,chi2/max(1,len(events)-2))
    cov*=inflation
    for event,offset in zip(events,residual):event['timing_residual_seconds']=float(offset*DAY)
    sectors=np.asarray([event['sector'] for event in events])
    answer.update(state='indicators',ephemeris={'epoch_btjd':float(reference+coef[0]-pivot*coef[1]),
        'period_days':float(coef[1]),'pivot_cycle':pivot,'pivot_epoch_btjd':float(reference+coef[0]),
        'pivot_covariance_days':cov.tolist(),'chi2':chi2,'degrees_of_freedom':len(events)-2},
        timing=period_scan(cycles,mids-reference,errors,sectors=sectors,linear=True),
        duration=period_scan(cycles,np.asarray([e['duration_hours'] for e in events]),
                             np.asarray([e['duration_error_hours'] for e in events]),sectors=sectors),
        radius=period_scan(cycles,np.asarray([e['radius_ratio'] for e in events]),
                           np.asarray([e['radius_error'] for e in events]),sectors=sectors),
        depth=period_scan(cycles,np.asarray([e['depth_ppm'] for e in events]),
                          np.asarray([e.get('depth_error_ppm',2*e['radius_ratio']*e['radius_error']*1e6) for e in events]),sectors=sectors))
    if answer['timing']['state']=='screened':
        for peak in answer['timing']['peaks']:
            peak['amplitude_seconds']=peak.pop('amplitude')*DAY
        if answer['timing']['fold']:
            for point in answer['timing']['fold']['points']:
                point[1]*=DAY;point[2]*=DAY
            for point in answer['timing']['fold']['model']:point[1]*=DAY
    alternatives=[]
    if len(events)>=6:
        quadratic=np.column_stack([design,(cycles-pivot)**2])
        _,_,quadratic_chi2,_=linear_fit(quadratic,mids-reference,errors)
        alternatives.append({'model':'quadratic ephemeris','delta_chi2':max(0.,chi2-quadratic_chi2),
                             'interpretation':'Secular timing change; not unique to a moon.'})
        proxies=np.asarray([[e['baseline'][0],e['baseline'][1],e['outside_scatter_ppm']] for e in events])
        proxies-=np.mean(proxies,axis=0)
        scales=np.std(proxies,axis=0)
        usable_proxies=scales>1e-12
        if np.any(usable_proxies) and len(events)>2+np.sum(usable_proxies)+2:
            activity=np.column_stack([design,proxies[:,usable_proxies]/scales[usable_proxies]])
            _,_,activity_chi2,_=linear_fit(activity,mids-reference,errors)
            alternatives.append({'model':'local flux/slope/noise correlations','delta_chi2':max(0.,chi2-activity_chi2),
                                 'interpretation':'Activity/instrumental diagnostic, not an identified physical cause.'})
    answer['alternative_timing_checks']=alternatives
    answer['interpretation']='Indicators require joint moon fitting, alternative models, independent checks and survey calibration.'
    return answer


def event_residual(window,planet,event):
    use=~window['overlap']
    time,flux,error=(window[name][use] for name in ('time','flux','error'))
    physical={**planet,'epoch':0.,'radius_ratio':event['radius_ratio']}
    model=planet_flux((time-event['midpoint_btjd'])/event['stretch'],physical,
                      window['exposure_seconds']/event['stretch'],subsamples=event['integration_samples'])
    fitted,_,_=profile_baseline(time,flux,error,model,event['baseline_center_btjd'],
                               event['baseline_half_days'],event['baseline_degree'])
    scale=np.sqrt(event['noise_variance_scale'])*event['red_noise_beta']
    return time,flux-fitted,error*scale


def shadow_scan(curve,measurement,*,companions=(),maximum=16):
    planet=measurement['planet'];duration=transit_duration(planet)
    by_cycle={event['cycle']:event for event in measurement['events'] if event.get('midpoint_btjd') is not None}
    peaks=[];trials=0
    for window in windows(curve,planet,duration,companions=companions,target_id=measurement['target']):
        event=by_cycle.get(window['cycle'])
        if not event:continue
        time,residual,error=event_residual(window,planet,event)
        if len(time)<15:continue
        weights=1/error**2
        sw=np.r_[0.,np.cumsum(weights)];sr=np.r_[0.,np.cumsum(-residual*weights)]
        for width in np.geomspace(max(3*window['exposure_seconds']/DAY,duration*.15),duration*1.25,8):
            centers=time[::max(1,len(time)//160)]
            left=np.searchsorted(time,centers-width/2);right=np.searchsorted(time,centers+width/2)
            total=sw[right]-sw[left]
            valid=(right-left>=3)&(total>0)&(centers-width/2>=time[0])&(centers+width/2<=time[-1])
            depth=np.divide(sr[right]-sr[left],total,out=np.zeros(len(total)),where=total>0)
            score=depth*np.sqrt(total)
            trials+=int(np.sum(valid))
            if not np.any(valid):continue
            selected=np.flatnonzero(valid)[np.argmax(score[valid])]
            if depth[selected]<=0:continue
            peaks.append({'cycle':int(window['cycle']),'sector':int(window['sector']),
                          'center_btjd':float(centers[selected]),'offset_hours':float((centers[selected]-event['midpoint_btjd'])*24),
                          'duration_hours':float(width*24),'depth_ppm':float(depth[selected]*1e6),
                          'formal_snr':float(score[selected]),'points':int(right[selected]-left[selected])})
    distinct=[]
    for peak in sorted(peaks,key=lambda p:-p['formal_snr']):
        if all(peak['cycle']!=old['cycle'] or abs(peak['center_btjd']-old['center_btjd'])*24>
               (peak['duration_hours']+old['duration_hours'])/2 for old in distinct):
            distinct.append(peak)
        if len(distinct)==maximum:break
    return {'state':'screened','trials':trials,'peaks':distinct,
            'scope':'Extra negative residuals, including overlaps with the planet transit, across retained Hill-aware windows.',
            'calibration':'Formal SNR includes measured noise inflation but not search trials; upstream controls required.'}
