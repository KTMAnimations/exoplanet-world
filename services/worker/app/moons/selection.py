"""Operational data selection, independent of any apparent exomoon signal.

These cuts select a usable timing/photometric search sample, not an exomoon
detection threshold or a claim of completeness for small/long-period moons.
"""
import math

POLICY='moons-data-selection-1'
MIN_TRANSITS=10
MIN_DEPTH_SNR=5.
MAX_TIMING_FRACTION=.1


def number(value):
    return float(value) if isinstance(value,(int,float)) and not isinstance(value,bool) and math.isfinite(value) else None


def prescreen(target):
    p=target.get('parameters',{})
    missing=[name for name in ('pl_orbper','st_rad','pl_bmasse') if (number(p.get(name)) or 0)<=0]
    if missing:return {'state':'parameters-needed','reason':'Orbital period, stellar radius and planet mass are required.','missing':missing}
    products=target.get('coverage',{}).get('products',[])
    if not products:return {'state':'coverage-needed','reason':'No public light curves have been verified.'}
    # An optimistic upper bound can reject impossible inventories without
    # downloading FITS files. It never certifies usable observed transits.
    intervals=[];unknown=False
    for product in products:
        start,end=number(product.get('t_min')),number(product.get('t_max'))
        if start is None or end is None or end<=start:unknown=True;continue
        intervals.append((start,end))
    merged=[]
    for start,end in sorted(intervals):
        if merged and start<=merged[-1][1]:merged[-1]=(merged[-1][0],max(end,merged[-1][1]))
        else:merged.append((start,end))
    maximum=sum(math.floor((end-start)/p['pl_orbper'])+1 for start,end in merged)
    if not unknown and maximum<MIN_TRANSITS:
        return {'state':'insufficient-coverage','reason':f'The archive can contain at most {maximum} transits; {MIN_TRANSITS} are required.',
                'maximum_possible_transits':maximum}
    return {'state':'screening','reason':'Checking individual transit quality.'}


def assess(target,measurements,*,complete):
    preliminary=prescreen(target)
    if preliminary['state']!='screening':return {**preliminary,'usable_transits':0}
    events=[event for measurement in measurements for event in measurement.get('events',[])]
    accepted=[]
    for event in events:
        if event.get('state')!='measured' or event.get('flags'):continue
        values=[number(event.get(name)) for name in ('midpoint_btjd','midpoint_error_seconds','duration_hours','depth_ppm','depth_error_ppm')]
        if any(value is None for value in values):continue
        midpoint,error,duration,depth,depth_error=values
        if min(error,duration,depth,depth_error)<=0:continue
        if depth/depth_error<MIN_DEPTH_SNR or error/(duration*3600)>MAX_TIMING_FRACTION:continue
        accepted.append((midpoint,error,depth/depth_error,error/(duration*3600)))
    # The same transit can be present in overlapping missions/campaigns.
    # Use absolute midpoints, never sector-local cycle numbers.
    origin=min((event[0] for event in accepted),default=0.)
    distinct={}
    for event in sorted(accepted,key=lambda event:event[1]):
        epoch=round((event[0]-origin)/target['parameters']['pl_orbper'])
        distinct.setdefault(epoch,event)
    count=len(distinct);eligible=count>=MIN_TRANSITS
    return {'state':'eligible' if eligible else 'insufficient-data' if complete else 'screening',
            'reason':f'{count} transits pass the data checks.' if eligible else f'{count} of {MIN_TRANSITS} required transits pass the data checks.',
            'usable_transits':count,'measured_transits':len(events),
            'minimum_depth_snr':min((event[2] for event in distinct.values()),default=None),
            'maximum_timing_fraction':max((event[3] for event in distinct.values()),default=None),
            'criteria':{'minimum_distinct_transits':MIN_TRANSITS,'minimum_transit_depth_snr':MIN_DEPTH_SNR,
                        'maximum_midpoint_error_over_duration':MAX_TIMING_FRACTION,'unflagged_fits':True}}
