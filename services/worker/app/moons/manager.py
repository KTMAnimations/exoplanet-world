"""Bounded survey coordination. Scientific fits execute on contributing devices."""
from __future__ import annotations

import math
import threading
import time

from .store import Store,Conflict,CapacityError,identity,key,canonical,RESULT_BYTES,CHECKPOINT_BYTES
from .cache import Cache
from . import archive
from .engine import science_identity,CAPABILITY,JOINT_CAPABILITY,VERSION
from .calibration import selection_score,summarize,summarize_diagnostics,SELECTION
from .plots import Plots
from .inputs import Inputs
from . import selection

DEFAULT_BUDGET=8192
FOLLOWUP_BUDGET=131072


def compact(target):
    # Daily catalogue timestamps and whole-catalogue hashes must not cause a
    # planet with identical scientific parameters to be computed again.
    return {**{name:target[name] for name in ('id','name','host','tic','kepid','parameters','parameter_sha256') if name in target},
            'catalogue':{name:target.get('catalogue',{}).get(name) for name in ('provider','url','query')}}


def product_manifest(products):
    fields=('product_key','dataURL','target_name','sequence_number','provenance_name','t_exptime','obsid','t_min','t_max','mission','quarter')
    return [{'input':archive.normalised_key(product),'product':{name:product.get(name) for name in fields}} for product in products]


def resources(products):
    """Conservative decoded-array/workspace allowance, before client admission."""
    points=0
    for item in products:
        product=item['product'];exposure=archive.number(product.get('t_exptime')) or 20
        span=100. if product.get('mission')=='Kepler' else max(1.,min(40.,(archive.number(product.get('t_max')) or 30)-(archive.number(product.get('t_min')) or 0)))
        points+=math.ceil(span*86400/max(20,exposure))
    # NPZ is compressed; reserve uncompressed input plus simultaneous curve,
    # windows, Jacobians and the runtime. Workers may decline after real sizes.
    return {'memory_bytes':min(64*1024**3,256*1024**2+points*256),
            'input_bytes':len(products)*16*1024**2}


class Manager:
    def __init__(self,store=None,cache=None,*,budget=DEFAULT_BUDGET,followup_budget=FOLLOWUP_BUDGET):
        self.store=store or Store();self.cache=cache or Cache(self.store)
        self.science=science_identity();self.budget=budget;self.followup_budget=followup_budget
        self.lock=threading.Lock();self.wake=threading.Event();self.stopped=threading.Event();self.thread=None
        self.plots=Plots(self.store,self.cache)
        self.inputs=Inputs(self.cache)

    def start(self):
        if self.thread and self.thread.is_alive():return
        self.thread=threading.Thread(target=self._loop,name='moons-coordinator',daemon=True);self.thread.start()

    def stop(self):
        self.stopped.set();self.wake.set()
        self.plots.close()
        self.inputs.close()

    def _loop(self):
        while not self.stopped.is_set():
            try:self.maintenance()
            except Exception as error:
                self.store.set_meta('maintenance-error',{'at':self.store.clock(),'message':str(error)[:500]})
            self.wake.wait(30);self.wake.clear()

    def maintenance(self,*,inventory_limit=3):
        """Metadata only until a contributor explicitly requests an input."""
        if not self.lock.acquire(blocking=False):return
        try:
            self.store.retire_science(self.science)
            try:self.cache.trim()
            except CapacityError as error:self.store.set_meta('storage-pressure',{'message':str(error),'at':self.store.clock()})
            archive.refresh_catalogue(self.store)
            with self.store.connection() as db:
                rows=db.execute('SELECT id,payload FROM targets').fetchall()
            import json
            targets=[json.loads(row['payload']) for row in rows]
            # The archive inventory is internal. Only quality-screened targets
            # enter the visible catalogue and orbital search.
            requested=self.store.get_meta('requested-targets',[])
            targets.sort(key=lambda target:(target['id'] not in requested,
                target.get('coverage',{}).get('checked_at',0),
                target.get('parameters',{}).get('sy_tmag') or 99,target['name']))
            for target in targets[:inventory_limit]:
                if self.store.clock()-target.get('coverage',{}).get('checked_at',0)<86400 and target['id'] not in requested:continue
                try:self.inventory(target['id'])
                except (archive.ArchiveError,ValueError,ConnectionError) as error:
                    self.store.patch_target(target['id'],coverage={**target.get('coverage',{}),
                        'state':'retrying','checked_at':self.store.clock(),'reason':str(error)[:300]})
            # A source/decoder update retires old queued work. Rebuild from
            # cached coverage in bounded batches without downloading metadata
            # again or leaving otherwise ready targets idle for a full day.
            with self.store.connection() as db:
                rebuild=db.execute('''SELECT p.id FROM targets p WHERE
                    json_array_length(p.payload,'$.coverage.products')>0
                    AND (COALESCE(json_extract(p.payload,'$.eligibility.science'),'')!=?
                      OR COALESCE(json_extract(p.payload,'$.eligibility.policy'),'')!=?
                      OR COALESCE(json_extract(p.payload,'$.eligibility.parameter_sha256'),'')!=json_extract(p.payload,'$.parameter_sha256'))
                    ORDER BY p.name LIMIT 64''',(self.science,selection.POLICY)).fetchall()
            for row in rebuild:self.reconcile(row['id'])
            # Work completion may have been accepted just before a restart.
            # Reconcile durable results, never re-run their computation here.
            with self.store.connection() as db:
                active=db.execute("SELECT DISTINCT target FROM tasks WHERE state='complete' ORDER BY updated DESC LIMIT 100").fetchall()
            for row in active:self.reconcile(row['target'])
            self.store.set_meta('maintenance',{'at':self.store.clock(),'science':self.science})
        finally:self.lock.release()

    def request_target(self,identifier):
        self.store.target(identifier)
        with self.store.connection(write=True) as db:
            import json
            row=db.execute("SELECT payload FROM meta WHERE key='requested-targets'").fetchone()
            previous=json.loads(row['payload']) if row else []
            value=list(dict.fromkeys([key(identifier),*previous]))[:100]
            db.execute("INSERT OR REPLACE INTO meta VALUES('requested-targets',?)",(canonical(value),))
        self.wake.set()

    def inventory(self,identifier):
        target=self.store.target(identifier)
        coverage=archive.coverage(self.store,target.get('tic'))
        if target.get('kepid'):
            from .kepler import coverage as kepler_coverage
            extra=kepler_coverage(self.store,target['kepid'])
            products=[*coverage.get('products',[]),*extra.get('products',[])]
            coverage={**coverage,'products':products,'state':'available' if products else 'no-public-light-curves',
                'kepler':{key:value for key,value in extra.items() if key!='products'},
                'scope':'Public TESS sectors and original Kepler quarters; no pixel extraction or usable-transit claim.'}
        coverage={**coverage,'checked_at':self.store.clock()}
        target=self.store.patch_target(identifier,coverage=coverage)
        self.reconcile(identifier)
        requested=self.store.get_meta('requested-targets',[])
        if identifier in requested:self.store.set_meta('requested-targets',[value for value in requested if value!=identifier])
        return coverage

    def _enqueue(self,target,stage,config,*,depends=(),shard=0,priority=0,exclude_peer=None):
        config={**config,'generation':target.get('_generation') or self.store.generation(target['id'])}
        if config['generation']!='initial':priority+=50
        required=resources(config['products'])
        # Measurements establish actual normalized sizes. Keep these tiny
        # bounds after cache eviction so many-sector fits are not rejected just
        # because each small input was provisionally reserved as a full 16 MiB.
        required['input_bytes']=sum(self.store.get_meta('input-bound:'+item['input'],16*1024**2)
                                    for item in config['products'])
        if required['input_bytes']>1024**3:
            self.store.patch_target(target['id'],assessment={'state':'larger-allocation-needed',
                'reason':'All sectors exceed the current per-runner input allowance; no sectors have been silently discarded.'})
            return None
        return self.store.enqueue(target=target['id'],stage=stage,science=self.science,configuration=config,
            inputs=[item['input'] for item in config['products']],depends=depends,shard=shard,
            capability=CAPABILITY if stage in ('measure','control-measure','diagnostics','control-diagnostics') else JOINT_CAPABILITY,
            priority=priority,exclude_peer=exclude_peer,**required)

    def measurement_products(self,target):
        chosen=[];excluded=[]
        for primary in target.get('coverage',{}).get('products',[]):
            candidates=[primary]
            for alternative in primary.get('alternatives',[]):
                candidate={**primary,**alternative}
                candidate['product_key']=identity({name:candidate.get(name) for name in
                    ('dataURL','obsid','sequence_number','provenance_name','t_exptime')})
                if archive.valid_product(candidate,archive.tic(primary['target_name'])):
                    candidates.append(candidate)
            for candidate in candidates:
                rejected=self.store.get_meta('input-rejection:'+archive.normalised_key(candidate))
                if not rejected:
                    chosen.append(candidate)
                    break
            else:
                excluded.append({'sector':primary['sequence_number'],'reason':rejected['reason'],
                    'products_checked':len(candidates)})
        return product_manifest(chosen),excluded

    def reconcile(self,identifier):
        """Idempotent task graph expansion from immutable accepted results."""
        target,generation=self.store.target(identifier,with_generation=True)
        target={**target,'_generation':generation};products,excluded=self.measurement_products(target)
        preliminary=selection.prescreen(target)
        if preliminary['state']!='screening':
            self._record_eligibility(target,preliminary)
            self.store.patch_target(identifier,assessment={'state':'not-selected','reason':preliminary['reason'],
                'science':self.science,'generation':generation})
            return
        wanted={item['input'] for item in products}
        companions=[compact(t) for t in self.store.companions(identifier) if t['id']!=identifier]
        companions.sort(key=lambda value:value['id'])
        underway=any(row['stage']=='measure' and row['state']=='complete' and row['specification']['science']==self.science
            and row['specification']['configuration'].get('generation','initial')==generation
            for row in self.store.target_tasks(identifier))
        measurement_ids=[self._enqueue(target,'measure',{'target':compact(target),'companions':companions,'products':[item]},priority=28 if underway else 20)
                         for item in products]
        measurements=[self.store.task(task) for task in measurement_ids if task]
        complete=[row for row in measurements if row['state']=='complete']
        base_assessment={'measured_sectors':len(complete),'available_sectors':len(products)+len(excluded),
                         'excluded_campaigns':excluded,'science':self.science,'generation':generation}
        finished={value for row in complete for value in row['specification']['inputs']}==wanted
        signature=identity({'inputs':sorted(wanted),'completed':sorted(row['id'] for row in complete),
                            'parameters':target.get('parameter_sha256'),'science':self.science,'policy':selection.POLICY,
                            'generation':base_assessment['generation'],'excluded':excluded})
        eligibility=target.get('eligibility',{})
        if eligibility.get('signature')!=signature:
            eligibility=self._record_eligibility(target,{**selection.assess(target,
                [self.store.result(row['id'])['measurement'] for row in complete],complete=finished),'signature':signature})
        if not finished:
            self.store.patch_target(identifier,assessment={**base_assessment,'state':'screening',
                'reason':'Checking individual transit quality.'})
            return
        if eligibility.get('state')!='eligible':
            self.store.patch_target(identifier,assessment={**base_assessment,'state':'not-selected','reason':eligibility['reason']})
            return
        complete.sort(key=lambda row:row['specification']['configuration']['products'][0]['product']['sequence_number'])
        parents=[row['id'] for row in complete]
        products=[row['specification']['configuration']['products'][0] for row in complete]
        base={'target':compact(target),'companions':measurements[0]['specification']['configuration'].get('companions',[]),
              'products':products,'measurements':parents}
        diagnostics=self._enqueue(target,'diagnostics',base,depends=parents,priority=35)
        base_assessment['diagnostics_task']=diagnostics
        original=self._enqueue(target,'joint',{**base,'budget':self.budget,'seed':0},depends=parents,priority=30)
        if not original:return
        result=self.store.result(original)
        if not result:
            self.store.patch_target(identifier,assessment={**base_assessment,'state':'joint-search',
                'reason':'Testing coherent moon orbits across all available sectors.','reference_task':original})
            return
        with self.store.connection() as db:
            peer=db.execute('SELECT peer FROM results WHERE task=?',(original,)).fetchone()['peer']
        independent=self._enqueue(target,'independent',{**base,'budget':self.budget,'seed':1},depends=[*parents,original],
            priority=31,exclude_peer=peer)
        fit=result['fit'];score=selection_score(fit)
        reference=original
        # A deep continuation carries its existing optimizer state through an
        # explicitly larger task; engine checkpoints are imported by assignment.
        if score is not None and score>=10:
            reference=self._enqueue(target,'joint',{**base,'budget':self.followup_budget,'seed':0,'continuation_of':original},
                depends=[*parents,original],shard=1,priority=40)
            deep=self.store.result(reference)
            if deep:
                result=deep;fit=deep['fit'];score=selection_score(fit)
                with self.store.connection() as db:
                    deep_peer=db.execute('SELECT peer FROM results WHERE task=?',(reference,)).fetchone()['peer']
                independent=self._enqueue(target,'independent',{**base,'budget':self.followup_budget,'seed':1,
                    'continuation_of':independent},depends=[*parents,reference,independent],shard=1,
                    priority=41,exclude_peer=deep_peer)
        calibration_reference=reference if self.store.result(reference) else original
        calibration_result=self.store.result(calibration_reference)
        self._controls(target,base,calibration_reference,calibration_result)
        check=self.store.result(independent) if independent else None
        status='limited-search';reason='The tested orbital search is complete for its budget; unconverged aliases remain open.'
        if fit['state'] not in ('fit-complete','search-budget-reached'):
            status=fit['state'];reason=fit.get('reason','This target needs more usable data or physical constraints.')
        elif score is not None and score>=10:
            status='awaiting-independent-check' if not check else 'signal-under-review'
            reason='A fitted signal predicts reserved transits; independent orbits, controls and competing explanations are being checked.'
        elif fit.get('held_out',{}).get('delta_chi2',0)<=0:
            reason='The current moon hypothesis did not improve the reserved observations. More orbital searches or data may change this.'
        trial_rows=[row for row in self.store.target_tasks(identifier) if row['stage']=='control-joint' and
                    row['specification']['configuration'].get('reference')==calibration_reference]
        trials=[]
        procedure=self._procedure(calibration_reference,calibration_result)
        input_set=identity(sorted(wanted))
        for row in trial_rows:
            output=self.store.result(row['id'])
            if output:
                control=row['specification']['configuration']['control']
                trials.append({'id':row['id'],'state':'complete','kind':control['kind'],'cell':control.get('cell'),
                    'fit':output['fit'],'procedure':procedure,'input_set':input_set})
        calibration=summarize(calibration_result['fit'],trials,procedure=procedure,input_set=input_set)
        diagnostic_trials=[]
        for row in self.store.target_tasks(identifier):
            config=row['specification']['configuration']
            if row['stage']!='control-diagnostics' or config.get('reference')!=calibration_reference:continue
            output=self.store.result(row['id'])
            if output:
                control=config['control']
                diagnostic_trials.append({'id':row['id'],'state':'complete','kind':control['kind'],'cell':control.get('cell'),
                    'result':output,'procedure':procedure,'input_set':input_set})
        diagnostic_result=self.store.result(diagnostics)
        method_calibration=summarize_diagnostics(diagnostic_result,diagnostic_trials,procedure=procedure,input_set=input_set) if diagnostic_result else None
        assessment={**base_assessment,'state':status,'reason':reason,'reference_task':reference,
            'current_result_task':calibration_reference,'independent_task':independent,
            'independent_score':selection_score(check['fit']) if check else None,'score':score,
            'controls_completed':len(trials),'controls_planned':len(trial_rows),'calibration':calibration,
            'method_calibration':method_calibration,
            'moon_confirmed':False,'updated':self.store.clock()}
        self.store.patch_target(identifier,assessment=assessment)
        # Corroborated promising evidence remains protected. An ordinary
        # unverified upload cannot permanently pin all input storage.
        if score is not None and score>=10 and check and (selection_score(check['fit']) or -1)>=10:
            for item in products:
                try:self.cache.protect(item['input'])
                except FileNotFoundError:pass

    def _record_eligibility(self,target,value):
        value={**value,'policy':selection.POLICY,'science':self.science,
               'parameter_sha256':target.get('parameter_sha256'),'generation':target.get('_generation') or self.store.generation(target['id'])}
        self.store.patch_target(target['id'],eligibility=value)
        return value

    @staticmethod
    def _procedure(reference,result):
        return identity({'reference':reference,'science':result['science'],'budget':result['fit'].get('budget'),
                         'seed':result['fit'].get('seed'),'selection':SELECTION})

    def _controls(self,target,base,reference,result):
        if not result or not result['fit'].get('baseline',{}).get('converged'):return
        from .inference import decode_moon
        import numpy as np
        fit=result['fit'];planet=fit['baseline']['planet'];procedure=self._procedure(reference,result)
        # A first calibration wave is deliberately finite and labelled coarse.
        # Its nonzero p-value resolution is shown, never rounded to certainty.
        for index in range(8):
            kind='null' if index<4 else 'injection'
            seed=int(identity({'procedure':procedure,'index':index})[:8],16)
            control={'kind':kind,'seed':seed,'planet':planet,'procedure':procedure,'reference':reference}
            if kind=='injection':
                rng=np.random.default_rng(seed)
                unit=np.asarray([.7,.15 if index<6 else .35,.35 if index%2 else .7,rng.random(),.5,rng.random(),0.,0.])
                try:control['moon']=decode_moon(unit,planet)
                except ValueError:continue
                control['cell']={'mass_ratio':control['moon']['mass_ratio'],
                    'radius_relative_to_planet':control['moon']['radius_ratio']/planet['radius_ratio'],
                    'orbital_position_fraction':float(unit[2]),'eccentricity':0.,'inclination_degrees':90.,
                    'phase_and_node':'uniform draws','scope':'conditional on the recorded planet parameters'}
            dependencies=[]
            for item,measurement in zip(base['products'],base['measurements']):
                config={**base,'products':[item],'control':control,'original_measurements':[measurement],
                        'reference':reference}
                dependencies.append(self._enqueue(target,'control-measure',config,depends=[measurement,reference],
                                                  shard=index,priority=25))
            config={**base,'budget':fit['budget'],'seed':fit['seed'],'control':control,
                'original_measurements':base['measurements'],'measurements':dependencies,'reference':reference}
            self._enqueue(target,'control-joint',config,depends=[*base['measurements'],*dependencies,reference],
                          shard=index,priority=26)
            self._enqueue(target,'control-diagnostics',config,depends=[*base['measurements'],*dependencies,reference],
                          shard=index,priority=27)

    def claim(self,peer,instance,*,maximum_task_memory=None):
        for _ in range(16):
            assignment=self.store.claim(peer,instance,science=self.science,maximum_task_memory=maximum_task_memory)
            if not assignment:self.wake.set();return None
            spec=assignment['specification'];target=self.store.target(spec['target'])
            if spec['stage']=='measure':
                rejected=self.store.get_meta('input-rejection:'+spec['inputs'][0])
                if rejected:
                    self.store.reject_measurement(assignment['id'],peer,instance,assignment['attempt'],rejected['reason'])
                    self.reconcile(spec['target'])
                    continue
                allowed=selection.prescreen(target)['state']=='screening'
            else:
                self.reconcile(spec['target']);target=self.store.target(spec['target'])
                eligible=target.get('eligibility',{})
                allowed=(eligible.get('state')=='eligible' and eligible.get('policy')==selection.POLICY
                         and eligible.get('science')==self.science and eligible.get('generation')==self.store.generation(target['id']))
            if allowed:return assignment
            # Retire obsolete pre-policy work without ever running its fit.
            with self.store.connection(write=True) as db:
                db.execute('DELETE FROM leases WHERE task=?',(assignment['id'],))
                db.execute("UPDATE tasks SET state='superseded' WHERE id=? AND state='leased'",(assignment['id'],))
        self.wake.set();return None

    def context(self,task,peer,instance,attempt,parent):
        self.store.authorize(task,peer,instance,attempt)
        specification=self.store.task(task)['specification']
        if key(parent) not in specification['dependencies']:raise ValueError('This result is not an assigned prerequisite.')
        value=self.store.result(parent)
        if value is None:raise Conflict('The prerequisite is not complete.')
        return value

    def input(self,task,peer,instance,attempt,identifier,*,background=False):
        self.store.authorize(task,peer,instance,attempt)
        spec=self.store.task(task)['specification']
        if key(identifier) not in spec['inputs']:raise ValueError('This input is not assigned to this task.')
        item=next(item for item in spec['configuration']['products'] if item['input']==identifier)
        try:
            rejected=self.store.get_meta('input-rejection:'+identifier)
            if rejected:raise archive.ArchiveError(rejected['reason'],failure_kind='data_quality')
            prepared=self.inputs.request(item['product']) if background else archive.prepare_product(self.cache,item['product'])
        except archive.ArchiveError as error:
            if error.failure_kind!='data_quality' or spec['stage']!='measure':raise
            self.store.reject_measurement(task,peer,instance,attempt,str(error))
            self.reconcile(spec['target']);self.wake.set()
            raise Conflict('This campaign has no usable data. Continuing with available work.') from error
        if prepared['state']=='preparing':return prepared
        if prepared['state']=='waiting':raise Conflict('Another transfer is preparing this light curve. Retry shortly.')
        self.store.set_meta('input-bound:'+identifier,min(16*1024**2,prepared['bytes']+1024**2))
        return prepared

    def publish(self,task,peer,instance,attempt,result):
        spec=self.store.task(task)['specification']
        self.validate_result(task,spec,result)
        receipt=self.store.complete(task,peer,instance,attempt,result)
        # Receipt/credit stays durable even if subsequent metadata work fails.
        try:self.reconcile(spec['target'])
        except Exception as error:self.store.set_meta('reconcile-error:'+spec['target'],{'message':str(error)[:500],'at':self.store.clock()})
        self.wake.set()
        return receipt

    def checkpoint(self,task,peer,instance,attempt,*,revision,data):
        self.store.authorize(task,peer,instance,attempt)
        canonical(data,CHECKPOINT_BYTES)
        specification=self.store.task(task)['specification']
        if not isinstance(data,dict) or data.get('version')!=VERSION or data.get('task')!=task:
            raise ValueError('Checkpoint identity does not match this scientific task.')
        inner=data.get('science')
        if not isinstance(inner,dict):raise ValueError('Missing scientific checkpoint.')
        key(inner.get('run_key'))
        if specification['stage'] in ('measure','control-measure'):
            from .measurements import VERSION as measurement_version
            if (inner.get('version')!=measurement_version or inner.get('fit_pass') not in (1,2)
                    or not isinstance(inner.get('events'),list)
                    or any(not isinstance(event,dict) for event in inner['events'])
                    or any(not isinstance(inner.get(name),dict) for name in ('planet','location','shape'))):
                raise ValueError('Invalid transit-measurement checkpoint.')
        else:
            import numpy as np
            from .inference import VERSION as joint_version,restore_rng_state
            search=inner.get('search',{})
            try:
                population=np.asarray(search['population'],dtype=float)
                energies=search['energies'];budget=specification['configuration']['budget']
                if (inner.get('version')!=joint_version or not isinstance(inner.get('baseline'),dict)
                        or population.shape!=(90,15) or not np.isfinite(population).all()
                        or np.any((population<0)|(population>1)) or not isinstance(energies,list)
                        or len(energies)!=90 or any(value is not None and not isinstance(value,(int,float)) for value in energies)
                        or type(search['evaluations']) is not int or not 0<=search['evaluations']<=budget
                        or type(search['cursor']) is not int or not 0<=search['cursor']<90
                        or type(search['generations']) is not int or not 0<=search['generations']<=budget
                        or not isinstance(search['history'],list) or len(search['history'])>32):
                    raise ValueError()
                generator=np.random.PCG64();generator.state=restore_rng_state(search['rng'])
            except (ValueError,TypeError,KeyError,OverflowError):
                raise ValueError('Invalid orbital-search checkpoint.') from None
        # Structural validation prevents corrupt cursors; it cannot prove the
        # contributor actually performed the claimed scientific computation.
        self.store.checkpoint(task,peer,instance,attempt,revision=revision,data=data)

    @staticmethod
    def validate_result(task,spec,result):
        canonical(result,RESULT_BYTES)
        if not isinstance(result,dict) or any(result.get(name)!=value for name,value in {
                'version':VERSION,'task':task,'science':spec['science'],'target':spec['target'],
                'stage':spec['stage'],'state':'complete','moon_confirmed':False,'inputs':spec['inputs']}.items()):
            raise ValueError('Result identity or scientific contract does not match the assignment.')
        if spec['stage'] in ('measure','control-measure'):
            measurement=result.get('measurement',{})
            sector=spec['configuration']['products'][0]['product']['sequence_number']
            if measurement.get('target')!=spec['target'] or measurement.get('sector')!=sector or not isinstance(measurement.get('events'),list):
                raise ValueError('Invalid transit-measurement result.')
            if len(measurement['events'])>2000:raise ValueError('The measurement result is oversized.')
            for event in measurement['events']:
                if event.get('midpoint_btjd') is not None and not (
                    -10000<event['midpoint_btjd']<100000 and 0<event.get('midpoint_error_seconds',0)<1e8 and
                    0<event.get('duration_hours',0)<10000 and 0<event.get('radius_ratio',0)<1):
                    raise ValueError('Invalid measured transit parameters.')
        elif spec['stage'] in ('diagnostics','control-diagnostics'):
            if not isinstance(result.get('indicators'),dict) or not isinstance(result.get('origami'),dict):
                raise ValueError('Missing complementary search outputs.')
            if result['origami'].get('moon_confirmed') is not False or not isinstance(result.get('coverage'),list):
                raise ValueError('Invalid diagnostic result.')
        else:
            fit=result.get('fit',{})
            if fit.get('moon_confirmed') is not False or fit.get('state') not in (
                    'fit-complete','search-budget-reached','no-admissible-model-sampled','physical-priors-needed','insufficient-transits','data-unusable'):
                raise ValueError('Invalid joint-search status.')
            if fit.get('budget') is not None and (fit['budget']!=spec['configuration']['budget'] or fit.get('seed')!=spec['configuration']['seed']):
                raise ValueError('The result used different search settings.')
        # Boundary validation is not scientific authentication. Independent
        # execution and review remain explicit, even for a signed contributor.

    def detail(self,identifier,run=None):
        target=self.store.target(identifier)
        tasks=self.store.target_tasks(identifier)
        generation=self.store.generation(identifier);science=self.science
        if run:
            selected=next((row for row in tasks if row['id']==key(run) and row['state']=='complete'),None)
            if not selected:raise KeyError(run)
            generation=selected['specification']['configuration'].get('generation','initial')
            science=selected['specification']['science']
        history=[{'id':row['id'],'stage':row['stage'],'completed_at':row['updated']}
                 for row in tasks if row['state']=='complete' and row['stage'] in ('measure','diagnostics','joint','independent')
                 and (row['specification']['configuration'].get('generation','initial')!=generation or row['specification']['science']!=science)]
        tasks=[row for row in tasks if row['specification']['configuration'].get('generation','initial')==generation
               and row['specification']['science']==science]
        historical=generation!=self.store.generation(identifier) or science!=self.science
        if historical:
            products={item['input']:item['product'] for row in tasks for item in row['specification']['configuration'].get('products',[])}
            target={**target,'coverage':{'state':'historical','products':list(products.values())},
                    'assessment':{'state':'previous-analysis','science':science,'generation':generation}}
        return {'target':target,'tasks':[{name:row[name] for name in ('id','stage','state','attempts','error','updated')} for row in tasks],
                'previous_runs':history,'historical':historical,
                'results':[{'id':row['id'],'stage':row['stage'],'result':self.store.result(row['id'])}
                           for row in tasks if row['state']=='complete' and row['stage'] in ('measure','diagnostics','joint','independent')],
                'interpretation':'Contributor results are hypotheses and measurements; no moon is automatically confirmed.'}

    def summary(self):
        return {**self.store.summary(),'storage':self.cache.summary(),'catalogue':self.store.get_meta('catalogue'),
                'science':self.science,'capability':CAPABILITY,'maintenance':self.store.get_meta('maintenance'),
                'error':self.store.get_meta('maintenance-error'),'local_computation':True}
