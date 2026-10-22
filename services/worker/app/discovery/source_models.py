"""Conditional source-template fits, independent of the image-moment centroid.

These diagnostics fit catalogued positions and an out-of-event Gaussian shape.
They do not validate that shape as a TESS PRF or measure planetary probability.
"""
import numpy as np
from scipy.optimize import nnls

VERSION = 'conditional-source-templates-1'


def fit_source_templates(summary, target, neighbors, *, seed=817):
    outcome={'status':'unresolved','version':VERSION,'validated':False,
        'interpretation':'Conditional inverse-variance fits at catalog positions. Gaussian shape, WCS, source completeness, saturation and unresolved blends are not validated; bootstrap covariance is conditional on this template.'}
    if target is None or summary.get('mean') is None or summary.get('difference') is None:
        return {**outcome,'reason':'Missing target position or retained difference-image evidence'}
    mean,difference,uncertainty=(np.asarray(summary[k],float) for k in ('mean','difference','uncertainty'))
    sources=[{'source_id':'target','pixel':list(target),'is_target':True}]
    for source in neighbors:
        pixel=source.get('pixel')
        if source.get('is_target') or pixel is None or len(pixel)!=2 or not np.all(np.isfinite(pixel)):
            continue
        if -.5 <= pixel[0] < mean.shape[1]-.5 and -.5 <= pixel[1] < mean.shape[0]-.5:
            sources.append({'source_id':str(source.get('source_id','unknown')),'pixel':list(pixel),'is_target':False})
    if len(sources)>8:
        return {**outcome,'reason':'More than eight catalogued sources in the stamp; a larger crowded-field model is required','source_count':len(sources)}
    if any(np.linalg.norm(np.array(a['pixel'])-b['pixel'])<.1 for i,a in enumerate(sources) for b in sources[i+1:]):
        return {**outcome,'reason':'Catalog positions are unresolved or target identity is ambiguous','sources':sources}
    use=np.isfinite(mean)&np.isfinite(difference)&np.isfinite(uncertainty)&(uncertainty>0)
    if use.sum()<max(20,len(sources)*3+3):
        return {**outcome,'reason':'Too few finite pixels with positive variance'}
    yy,xx=np.indices(mean.shape);weight=1/uncertainty[use]
    background=np.column_stack([np.ones(use.sum()),xx[use]-np.mean(xx[use]),yy[use]-np.mean(yy[use])])*weight[:,None]
    q,_=np.linalg.qr(background,mode='reduced')
    def project(value):
        return value-q@(q.T@value)
    def fit(matrix,image):
        y=np.asarray(image)[use]*weight
        projected=project(y)
        amplitudes,_=nnls(matrix,projected,maxiter=1000)
        residual=projected-matrix@amplitudes
        return amplitudes,float(residual@residual)
    best=None
    try:
        # Predeclared broad pixel-shape grid. Both axes and orientations are
        # learned from the same out-of-event image, before fitting the signal.
        for sx in (.5,.75,1.,1.5,2.):
            for sy in (.5,.75,1.,1.5,2.):
                for angle in (0.,np.pi/4):
                    templates=[]
                    for source in sources:
                        dx,dy=xx-source['pixel'][0],yy-source['pixel'][1]
                        ax=np.cos(angle)*dx+np.sin(angle)*dy
                        ay=-np.sin(angle)*dx+np.cos(angle)*dy
                        shape=np.exp(-.5*((ax/sx)**2+(ay/sy)**2))
                        shape/=shape.sum()
                        templates.append(shape[use])
                    matrix=project(np.array(templates).T*weight[:,None])
                    amplitudes,chi2=fit(matrix,mean)
                    if best is None or chi2<best[0]:best=(chi2,matrix,(sx,sy,angle),amplitudes)
        mean_chi2,matrix,shape_parameters,mean_amplitudes=best
        if np.linalg.matrix_rank(matrix)<len(sources):
            return {**outcome,'reason':'Source-template design is rank deficient','sources':sources}
        amplitudes,chi2=fit(matrix,difference)
        independent=[]
        for index,source in enumerate(sources):
            one,one_chi2=fit(matrix[:,index:index+1],difference)
            independent.append({**source,'single_source_amplitude':float(one[0]),'single_source_chi2':one_chi2,'delta_chi2_from_full':one_chi2-chi2})
        event_images=np.asarray(summary.get('event_differences',[]),float)
        samples=[];rng=np.random.default_rng(seed)
        if len(event_images)>=3:
            for _ in range(256):
                event_mean=np.mean(event_images[rng.integers(0,len(event_images),len(event_images))],axis=0)
                samples.append(fit(matrix,event_mean)[0])
        samples=np.asarray(samples)
        dominant=np.where(np.max(samples,axis=1)>0,np.argmax(samples,axis=1),-1) if len(samples) else []
        for index,source in enumerate(independent):
            source.update(joint_amplitude=float(amplitudes[index]),out_of_event_amplitude=float(mean_amplitudes[index]),
                          bootstrap_dominant_fraction=float(np.mean(np.asarray(dominant)==index)) if len(samples) else None,
                          bootstrap_amplitude_std=float(np.std(samples[:,index],ddof=1)) if len(samples)>1 else None)
        sx,sy,angle=shape_parameters
        return {**outcome,'status':'diagnostic_only','sources':independent,'preferred_source':sources[int(np.argmax(amplitudes))]['source_id'] if np.max(amplitudes)>0 else None,
                'template':{'model':'Elliptical Gaussian sampled on the retained pixel grid; normalized within the stamp',
                    'sigma_x_pixels':sx,'sigma_y_pixels':sy,'angle_radians':angle,
                    'extraction':'Shape chosen by inverse-variance fit to retained local out-of-event mean with simultaneous nonnegative catalog-source amplitudes and a linear background plane',
                    'grid_sigma_pixels':[.5,.75,1.,1.5,2.],'grid_angle_radians':[0.,float(np.pi/4)]},
                'out_of_event_chi2':mean_chi2,'difference_chi2':chi2,'used_pixels':int(use.sum()),
                'conditional_amplitude_covariance':np.atleast_2d(np.cov(samples.T)).tolist() if len(samples)>1 else None,
                'bootstrap_unit':'Observed transit event; fixed template, catalog positions and pixel variances',
                'bootstrap_samples':len(samples),'bootstrap_seed':seed,'source_validation':'unresolved'}
    except (ValueError,RuntimeError,np.linalg.LinAlgError) as exc:
        return {**outcome,'reason':'Source templates could not be fitted: '+str(exc)}
