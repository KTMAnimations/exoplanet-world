"""Optional execution checks against the pinned upstream RAVEN model assets."""
from pathlib import Path
import argparse
import sys,json
from unittest.mock import patch
import pandas as pd
import numpy as np
parser=argparse.ArgumentParser(description=__doc__)
parser.add_argument('--upstream-source',required=True,type=Path)
parser.add_argument('--output',required=True,type=Path)
args=parser.parse_args()
sys.path.insert(0,str(args.upstream_source.resolve()))
from CandidateSet import ML_Classification as mod
from TrainingSet.utils import load_pickled_model
from discovery_raven_compat import install, install_prior_integral
identity=install(mod);models=args.upstream_source/'TrainingSet/Output';rows=[]
for scenario in ['EB','TRIPLE','BEB','PIB','NPLA','NEB','NTRIPLE','NSFP']:
 qt=load_pickled_model(models/f'PLA-{scenario}_New_transformer.pkl');raw=dict(zip(qt.feature_names_in_,qt.quantiles_[len(qt.quantiles_)//2]));names=json.loads((models/f'PLA-{scenario}_New_XGB.json').read_text())['learner']['feature_names'];raw={**{name:raw.get(name,1.) for name in names},**raw}
 for name in ['disp','flag','t0','tdur','tdur_per','depth','transits','median_SES','min_SES','MES_0','albedo','ptemp','teff','ptemp_stat','target_fraction','nearby_fraction']:raw.setdefault(name,0.)
 f=pd.DataFrame([raw],index=pd.MultiIndex.from_tuples([(0,'engineering-fixture')],names=['ticid','candidate']));som=np.ones((1,48));calls={'GP':0,'XGB':0};realgp=mod.load_trained_GP;realxgb=mod.load_trained_XGB;reference=[]
 def gp(*args,**kwargs):calls['GP']+=1;return realgp(*args,**kwargs)
 class Wrapper:
  def __init__(self,m):self.model=m
  def predict_proba(self,features):
   assert list(features)==self.model.get_booster().feature_names
   p=self.model.predict_proba(features);reference.append(float(p[0,1]));return p
 def xgb(*args,**kwargs):calls['XGB']+=1;return Wrapper(realxgb(*args,**kwargs))
 with patch.object(mod,'load_trained_GP',gp),patch.object(mod,'load_trained_XGB',xgb):
  obj=mod.Classify(f,som,['GP','XGB'],model_loc=models,model_suffix='_New');obj.run_scenario_classification('PLA',scenario)
  column=obj.sim_to_scenario[scenario];probs={key:float(df.iloc[0][column]) for key,df in obj.classifier_probabiltiies.items()}
  assert calls=={'GP':1,'XGB':1},calls
  assert probs['XGB']==reference[0]
  assert float(obj.classifications.iloc[0][column])==float(np.mean(np.asarray([probs['GP'],probs['XGB']],dtype=np.float32)))
  solo=mod.Classify(f,som,['XGB'],model_loc=models,model_suffix='_New');solo.run_scenario_classification('PLA',scenario)
  assert float(solo.classifications.iloc[0][column])==probs['XGB']
 rows.append({'scenario':scenario,'features':len(names),'both_models_executed':True,'named_features_match_model':True,'standalone_xgb_matches':True,'fixture_probabilities':probs})
try:
 unsupported=mod.Classify(f,som,['typo'],model_loc=models,model_suffix='_New');unsupported.run_scenario_classification('PLA','NSFP')
except ValueError as exc:assert 'Unsupported classifier' in str(exc)
else:raise AssertionError('Unknown classifier silently accepted')
from Priors import priorutils
native_integral=priorutils.planet_prior
prior_patch=install_prior_integral(priorutils)
radius_edges=[.5,.75,1.,1.25,1.5,1.75,2.,2.5,3.,4.,6.,8.,12.,16.]
period_edges=[.5,1.,2.,4.,8.,16.,32.,64.,128.,256.,500.]
rates=np.genfromtxt(args.upstream_source/'Priors/hsu19_occrates.txt',delimiter=',')
for i in range(13):
 for j in range(10):
  periods=period_edges[j:j+2];radii=radius_edges[i:i+2]
  exact=priorutils.planet_prior(periods,radii)
  np.testing.assert_allclose(exact,rates[i,j],rtol=1e-14,atol=1e-16)
  np.testing.assert_allclose(exact,native_integral(periods,radii),rtol=1e-13,atol=1e-15)
np.testing.assert_allclose(priorutils.planet_prior([.5,500],[.5,16]),rates.sum(),rtol=1e-15)
np.testing.assert_allclose(priorutils.planet_prior([.5,16],[1,16]),.30272,rtol=1e-15)
# A non-bin-aligned split must preserve the integral.
whole=priorutils.planet_prior([.8,12.3],[1.1,13.])
split=priorutils.planet_prior([.8,3.7],[1.1,13.])+priorutils.planet_prior([3.7,12.3],[1.1,13.])
np.testing.assert_allclose(whole,split,rtol=1e-14)
for bounds in ([0,16],[.5,501],[2,1],[.5,float('nan')]):
 try:priorutils.planet_prior(bounds,[1,16])
 except ValueError:pass
 else:raise AssertionError('Unsupported prior bounds accepted')
report={'scope':'Synthetic feature execution tests against8released scenario model pairs and numerical prior integration checks. Not a scientific accuracy benchmark.','state':'passed','patch':identity,'scenarios':rows,'prior_patch':prior_patch,'prior_cells_checked':130,'standard_planet_prior':.30272};args.output.write_text(json.dumps(report,indent=2)+'\n');print(json.dumps({k:v for k,v in report.items() if k!='scenarios'},indent=2))
