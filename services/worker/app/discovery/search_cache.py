"""Verified, disposable reuse of the enhanced lane across independent seed references.

Every reference search still runs. This cache stores only deterministic enhanced
search output, keyed by all input arrays, scientific provenance and implementation.
Failure to read/write the cache never substitutes different scientific evidence.
"""
from functools import lru_cache
import hashlib
from importlib.metadata import version, PackageNotFoundError
import json
import logging
import os
import platform
import sys
from pathlib import Path
import shutil
import tempfile
import time
import types

import numpy as np

from .archive import atomic_json, root, ArchiveError
if sys.platform != 'emscripten':
    from . import ledger

SCHEMA = 1
MAX_BYTES = 512 * 1024**2
# These control orchestration or the independent reference lane, not enhanced_search.
NON_SCIENTIFIC = {'id','owner','shared','survey','operation','targets','sectors','reference_sectors','products',
    'state','message','progress','created_at','completed_at','saved','attempts','request_key',
    'cohort','parent_job','parent_key','worker_id','queue_wait_seconds','active_seconds','capacity_retry_at',
    'pause_reason','stages_queued','combined_search','checks_job','initial_followup','last_pixel_request'}
VOLATILE = {'checked_at','retry_at','updated_at','created_at','cached_at','expires_at'}


def stable(value):
    if isinstance(value,dict): return {str(k):stable(v) for k,v in value.items() if k not in VOLATILE}
    if isinstance(value,(list,tuple)): return [stable(v) for v in value]
    if isinstance(value,np.ndarray): return value.tolist()
    if isinstance(value,np.generic): return value.item()
    return value


@lru_cache(maxsize=1)
def implementation():
    digest=hashlib.sha256()
    digest.update((platform.machine()+sys.version+np.__version__).encode())
    for path in sorted(Path(__file__).parent.glob('*.py')):
        digest.update(path.name.encode()); digest.update(path.read_bytes())
    for name in ('numpy','scipy','astropy','lightkurve'):
        try: dependency=version(name)
        except PackageNotFoundError: dependency='absent'
        digest.update(f'{name}:{dependency}'.encode())
    return digest.hexdigest()


def code_identity(code):
    # marshal.dumps(code) changes after CPython 3.11 quickening. co_code exposes
    # stable unquickened bytecode; recursively encode constants without addresses.
    constants=[code_identity(value) if isinstance(value,types.CodeType) else repr(value) for value in code.co_consts]
    payload=(constants,code.co_names,code.co_varnames,code.co_freevars,code.co_cellvars,code.co_argcount,code.co_kwonlyargcount,code.co_flags)
    return hashlib.sha256(code.co_code+json.dumps(payload,separators=(',',':')).encode()).hexdigest()


def cache_key(curves,known,options,compute):
    digest=hashlib.sha256()
    digest.update(implementation().encode())
    # Runtime bytecode also distinguishes a test override or code loaded before a
    # development file changed. Source/dependency hash covers scientific helpers.
    if isinstance(compute,types.FunctionType): digest.update(code_identity(compute.__code__).encode())
    descriptor={'schema':SCHEMA,'known':stable(known),
                'options':stable({k:v for k,v in options.items() if k not in NON_SCIENTIFIC})}
    digest.update(json.dumps(descriptor,sort_keys=True,separators=(',',':')).encode())
    for curve in curves:
        for name,value in sorted(curve.items()):
            digest.update(name.encode())
            if isinstance(value,np.ndarray):
                array=np.ascontiguousarray(value)
                if array.dtype.hasobject: raise ValueError('Object cadence arrays cannot be cached safely')
                digest.update(array.dtype.str.encode()); digest.update(str(array.shape).encode()); digest.update(memoryview(array).cast('B'))
            else: digest.update(json.dumps(stable(value),sort_keys=True,separators=(',',':')).encode())
    return digest.hexdigest()


def _read(folder,key):
    manifest=json.loads((folder/'complete.json').read_text())
    if manifest.get('schema')!=SCHEMA or manifest.get('key')!=key: raise ValueError('Wrong enhanced-search cache manifest')
    result_bytes=(folder/'result.json').read_bytes(); rows_bytes=(folder/'rows.npz').read_bytes()
    if hashlib.sha256(result_bytes).hexdigest()!=manifest['result_sha256'] or hashlib.sha256(rows_bytes).hexdigest()!=manifest['rows_sha256']:
        raise ValueError('Enhanced-search cache integrity check failed')
    with np.load(folder/'rows.npz',allow_pickle=False) as saved:
        rows=saved['rows']
    if rows.dtype!=np.float64 or rows.ndim!=2 or list(rows.shape)!=manifest['shape']: raise ValueError('Wrong enhanced-search cadence schema')
    result=json.loads(result_bytes)
    if len(result.get('columns',[]))!=rows.shape[1]: raise ValueError('Wrong enhanced-search columns')
    os.utime(folder/'complete.json',None)
    return result,rows


def _trim(store,reserve,protected):
    from .limits import disk_bytes
    budget=max(0,int(os.environ.get('EXOPLANET_WORLD_DISCOVERY_SEARCH_CACHE_BYTES',os.environ.get('EXORELAY_DISCOVERY_SEARCH_CACHE_BYTES',str(MAX_BYTES)))))
    if reserve>budget: return False
    for stale in store.glob('.search-*'):
        if stale.is_dir():
            shutil.rmtree(stale)
            ledger.sync_files(stale)
    folders=[path for path in store.iterdir() if path.is_dir() and not path.name.startswith('.')]
    sizes={path:disk_bytes([path]) for path in folders}
    total=sum(sizes.values())
    from .network import file_lock
    for path in sorted(folders,key=lambda p:(p/'complete.json').stat().st_mtime if (p/'complete.json').exists() else 0):
        if total+reserve<=budget: break
        if path==protected: continue
        try:
            with file_lock('enhanced-search:'+path.name,timeout=0):
                shutil.rmtree(path)
                ledger.sync_files(path)
                total-=sizes[path]
        except (ArchiveError,OSError): continue
    return total+reserve<=budget


def _publish(folder,key,result,rows):
    from .limits import check_capacity
    store=folder.parent; store.mkdir(parents=True,exist_ok=True)
    payload=json.dumps(result,separators=(',',':')).encode()
    estimate=rows.nbytes+len(payload)+1024**2
    if not _trim(store,estimate,folder): return
    reservation='search-cache:'+os.environ.get('EXOPLANET_WORLD_DISCOVERY_CURRENT_JOB',os.environ.get('EXORELAY_DISCOVERY_CURRENT_JOB','standalone'))+':'+key
    check_capacity(reserve=estimate,job_id=reservation)
    temporary=None
    try:
        temporary=Path(tempfile.mkdtemp(prefix='.search-',dir=store))
        (temporary/'result.json').write_bytes(payload)
        with (temporary/'rows.npz').open('wb') as stream:
            np.savez_compressed(stream,rows=rows)
            stream.flush(); os.fsync(stream.fileno())
        atomic_json(temporary/'complete.json',{'schema':SCHEMA,'key':key,'shape':list(rows.shape),
                    'result_sha256':hashlib.sha256(payload).hexdigest(),'rows_sha256':hashlib.sha256((temporary/'rows.npz').read_bytes()).hexdigest()})
        if folder.exists():
            shutil.rmtree(folder); ledger.sync_files(folder)
        os.rename(temporary,folder)
        ledger.sync_files(folder)
    finally:
        if temporary is not None: shutil.rmtree(temporary,ignore_errors=True)
        ledger.release(reservation)


def cached_enhanced_search(curves,known,options,progress,compute):
    # A browser interpreter owns only its current assignment. Its ephemeral
    # filesystem is not the shared server ledger/cache. Run the unchanged
    # numerical function directly rather than importing native SQLite there.
    if sys.platform == 'emscripten':
        return compute(curves,known,options,progress)
    try:
        key=cache_key(curves,known,options,compute)
        from .network import file_lock
        guard=file_lock('enhanced-search:'+key,timeout=30)
        guard.__enter__()
    except Exception:
        return compute(curves,known,options,progress)
    try:
        folder=root()/'artifacts'/'search-cache'/key
        try:
            result,rows=_read(folder,key)
            progress(87,'Reusing verified combined-sector search evidence')
            result['enhanced_cache']={'status':'hit','key':key,'schema':SCHEMA}
            result['csv_data']=rows
            return result
        except Exception: pass
        result=compute(curves,known,options,progress)
        # Materialize once: a cache-write error must not consume the caller's rows.
        values=result.pop('csv_data')
        rows=np.asarray(values if isinstance(values,np.ndarray) else list(values),dtype=np.float64)
        try:
            from .network import file_lock
            with file_lock('enhanced-search-store',timeout=30):
                _publish(folder,key,result,rows)
        except Exception:
            logging.warning('Enhanced-search cache unavailable; computed evidence is retained',exc_info=True)
        result['enhanced_cache']={'status':'computed','key':key,'schema':SCHEMA}
        result['csv_data']=rows
        return result
    finally:
        guard.__exit__(None,None,None)
