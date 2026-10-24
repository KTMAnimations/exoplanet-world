"""Guarded execution compatibility patch for the pinned released RAVEN runner.

No feature, model weight, threshold, prior or probability formula changes.
The uppercase public classifier option must load its uppercase-named XGB asset,
pass the named feature matrix, and reject unsupported dispatch names.
"""
from pathlib import Path
import hashlib,inspect,textwrap

SOURCE_SHA256='1e342303487187124f923fb84b5ae3d7e6de8116075bba77b23b3029cca1c416'

def install(module):
    path=Path(module.__file__)
    if hashlib.sha256(path.read_bytes()).hexdigest()!=SOURCE_SHA256:
        raise ValueError('RAVEN classifier source differs from the audited release')
    original=textwrap.dedent(inspect.getsource(module.Classify.run_scenario_classification))
    old="""elif clf == 'xgb':
            # Set the model file name
            model_file = f'{sim1}-{sim2}{self.model_suffix}_{clf}.json'
            # Load the model
            model = load_trained_XGB(self.model_loc / model_file)
            # Compute the ML posterior probabilities for the scenario
            clf_scenario_probs = model.predict_proba(clf_features)[:,1]"""
    new=old.replace("elif clf == 'xgb':", "elif clf == 'XGB':").replace('model.predict_proba(clf_features)', 'model.predict_proba(features)')
    new+="\n        else:\n            raise ValueError(f'Unsupported classifier: {clf}')"
    if original.count(old)!=1:
        raise ValueError('Unrecognized RAVEN classifier dispatch')
    patched=original.replace(old,new)
    namespace={}
    exec(compile(patched, '<audited-raven-dispatch-fix>', 'exec'),module.__dict__,namespace)
    module.Classify.run_scenario_classification=namespace['run_scenario_classification']
    return {'source_sha256':SOURCE_SHA256,'patched_function_sha256':hashlib.sha256(patched.encode()).hexdigest()}
