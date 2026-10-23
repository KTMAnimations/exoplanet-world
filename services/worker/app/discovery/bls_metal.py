"""Optional exact binary64 BLS on Apple Metal; CPU remains the safe fallback.

Each preparation lane owns a trial period. Cadences are accumulated in their
original order; phase windows use a deterministic max and first-window tie break.
Software IEEE-754 arithmetic avoids silently reducing the scientific precision.
All host and shader sources are included in scientific source snapshots.
Derived from Astropy's BSD-3-Clause BLS kernel; its full license is in bls.py.
"""
from functools import lru_cache
import hashlib
import json
import logging
import os
from pathlib import Path
import platform
import subprocess
import sys
import tempfile
import threading
import time

import numpy as np

from .bls_metal_float64 import SOURCE as FLOAT64_SOURCE


class MetalUnavailable(RuntimeError):
    pass


HOST_SOURCE = r'''
#import <Foundation/Foundation.h>
#import <Metal/Metal.h>
#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

static id<MTLDevice> device;
static id<MTLCommandQueue> queue;
static id<MTLComputePipelineState> pipeline;
static id<MTLComputePipelineState> score_pipeline;

int bls_metal_init(const char *source, char *error, int error_len) {
    @autoreleasepool {
        device = MTLCreateSystemDefaultDevice();
        if (!device || !device.hasUnifiedMemory) {
            snprintf(error, error_len, "An Apple unified-memory Metal GPU is required"); return 1;
        }
        MTLCompileOptions *options = [MTLCompileOptions new];
        options.fastMathEnabled = NO;
        NSError *failure = nil;
        id<MTLLibrary> library = [device newLibraryWithSource:[NSString stringWithUTF8String:source]
                                                     options:options error:&failure];
        if (!library) { snprintf(error,error_len,"%s",failure.localizedDescription.UTF8String); return 2; }
        pipeline = [device newComputePipelineStateWithFunction:[library newFunctionWithName:@"exact_bls_prepare"] error:&failure];
        if (!pipeline) { snprintf(error,error_len,"%s",failure.localizedDescription.UTF8String); return 3; }
        score_pipeline = [device newComputePipelineStateWithFunction:[library newFunctionWithName:@"exact_bls_score"] error:&failure];
        if (!score_pipeline || score_pipeline.maxTotalThreadsPerThreadgroup < 32) {
            snprintf(error,error_len,"Metal BLS score pipeline unavailable"); return 3;
        }
        queue = [device newCommandQueue];
        return queue ? 0 : 4;
    }
}

const char *bls_metal_device(void) { return device.name.UTF8String; }

// Buffers have a period-interleaved layout so neighboring lanes can share
// cache lines. A bounded tile prevents period count from multiplying memory.
int bls_metal_run(int N, const double *t, const double *y, const double *w,
                  int P, const double *periods, int D, const double *durations,
                  int oversample, int likelihood, int fused, int tile_limit,
                  double *out, char *error, int error_len) {
    @autoreleasepool {
        double bin = durations[0] / oversample, sy = 0, sw = 0;
        for (int k=1;k<D;k++) bin = fmin(bin,durations[k]/oversample);
        for (int i=0;i<N;i++) { sy = fused ? fma(y[i],w[i],sy) : sy + y[i]*w[i]; sw += w[i]; }
        int dbins[D];
        for (int k=0;k<D;k++) dbins[k] = (int)round(durations[k]/bin);
        id<MTLBuffer> bt=[device newBufferWithBytes:t length:N*8 options:MTLResourceStorageModeShared];
        id<MTLBuffer> by=[device newBufferWithBytes:y length:N*8 options:MTLResourceStorageModeShared];
        id<MTLBuffer> bw=[device newBufferWithBytes:w length:N*8 options:MTLResourceStorageModeShared];
        id<MTLBuffer> bd=[device newBufferWithBytes:dbins length:D*4 options:MTLResourceStorageModeShared];
        if (!bt || !by || !bw || !bd) return 5;
        for (int start=0; start<P;) {
            @autoreleasepool {
                int count=MIN(tile_limit,P-start), maxbins=0;
                for (int p=0;p<count;p++) maxbins=MAX(maxbins,(int)ceil(periods[start+p]/bin)+oversample+1);
                // At most 256 MiB of phase storage, independent of grid size.
                count=MIN(count,MAX(1,(256*1024*1024)/(16*maxbins)));
                uint32_t params[7]={(uint32_t)N,(uint32_t)count,(uint32_t)D,
                    (uint32_t)oversample,(uint32_t)likelihood,(uint32_t)fused,(uint32_t)maxbins};
                double scalars[4]={bin,sy,sw,t[0]};
                id<MTLBuffer> bp=[device newBufferWithBytes:periods+start length:count*8 options:MTLResourceStorageModeShared];
                id<MTLBuffer> work=[device newBufferWithLength:(NSUInteger)maxbins*count*16 options:MTLResourceStorageModePrivate];
                id<MTLBuffer> result=[device newBufferWithLength:count*7*8 options:MTLResourceStorageModeShared];
                if (!bp || !work || !result) return 5;
                id<MTLCommandBuffer> command=[queue commandBuffer];
                id<MTLComputeCommandEncoder> encoder=[command computeCommandEncoder];
                [encoder setComputePipelineState:pipeline];
                [encoder setBuffer:bt offset:0 atIndex:0]; [encoder setBuffer:by offset:0 atIndex:1];
                [encoder setBuffer:bw offset:0 atIndex:2]; [encoder setBuffer:bp offset:0 atIndex:3];
                [encoder setBuffer:bd offset:0 atIndex:4]; [encoder setBuffer:work offset:0 atIndex:5];
                [encoder setBuffer:result offset:0 atIndex:6];
                [encoder setBytes:params length:sizeof(params) atIndex:7];
                [encoder setBytes:scalars length:sizeof(scalars) atIndex:8];
                NSUInteger width=MIN(pipeline.threadExecutionWidth,pipeline.maxTotalThreadsPerThreadgroup);
                [encoder dispatchThreads:MTLSizeMake(count,1,1) threadsPerThreadgroup:MTLSizeMake(width,1,1)];
                [encoder memoryBarrierWithScope:MTLBarrierScopeBuffers];
                [encoder setComputePipelineState:score_pipeline];
                [encoder dispatchThreadgroups:MTLSizeMake(count,1,1) threadsPerThreadgroup:MTLSizeMake(32,1,1)];
                [encoder endEncoding]; [command commit]; [command waitUntilCompleted];
                if (command.status != MTLCommandBufferStatusCompleted) {
                    snprintf(error,error_len,"%s",command.error.localizedDescription.UTF8String); return 6;
                }
                double *values=(double *)result.contents;
                for (int k=0;k<7;k++) memcpy(out+k*P+start,values+k*count,count*8);
                // C fmod and host contraction rules reproduce Astropy's phase.
                for (int p=0;p<count;p++) {
                    uint64_t phase=((uint64_t *)values)[4*count+p];
                    double duration=out[3*P+start+p];
                    double mid=fused ? fma((double)phase,bin,.5*duration) : (double)phase*bin+.5*duration;
                    out[4*P+start+p]=fmod(mid+t[0],periods[start+p]);
                }
                start+=count;
            }
        }
        return 0;
    }
}
'''


METAL_SOURCE = r'''
using namespace metal;
inline ulong a64(ulong a,ulong b) { return __softfloat64_fadd(a,b,0); }
inline ulong s64(ulong a,ulong b) { return __softfloat64_fsub(a,b,0); }
inline ulong m64(ulong a,ulong b) { return __softfloat64_fmul(a,b,0); }
inline ulong d64(ulong a,ulong b) { return __softfloat64_fdiv(a,b,0); }
inline ulong i64(long a) { return __softfloat64_cvt_i64_to_f64(a,0); }
inline long trunc64(ulong a) { return __softfloat64_cvt_f64_to_i64(a,3); }
inline bool lt64(ulong a,ulong b) { return __softfloat64_flt(a,b); }
inline bool gt64(ulong a,ulong b) { return __softfloat64_fgt(a,b); }
constant ulong ONE64=0x3ff0000000000000UL;
constant ulong HALF64=0x3fe0000000000000UL;
constant ulong EPS64=0x3cb0000000000000UL;
constant ulong MIN64=0x0010000000000000UL;
constant ulong GUARD64=0x3fefffffffffffe0UL; // 1 - 16*DBL_EPSILON

kernel void exact_bls_prepare(device const ulong *t [[buffer(0)]],
                      device const ulong *y [[buffer(1)]],
                      device const ulong *w [[buffer(2)]],
                      device const ulong *periods [[buffer(3)]],
                      device const int *durations [[buffer(4)]],
                      device ulong *work [[buffer(5)]],
                      device ulong *out [[buffer(6)]],
                      constant uint *args [[buffer(7)]],
                      constant ulong *scalars [[buffer(8)]],
                      uint p [[thread_position_in_grid]]) {
    uint N=args[0], P=args[1], D=args[2], oversample=args[3], likelihood=args[4], fused=args[5];
    if(p>=P) return;
    ulong bin=scalars[0], sy=scalars[1], sw=scalars[2], mint=scalars[3], period=periods[p];
    uint bins=(uint)__softfloat64_cvt_f64_to_i64(d64(period,bin),2)+oversample;
    device ulong *wy=work+p, *ww=work+args[6]*P+p;
    for(uint n=0;n<=bins;n++) { wy[n*P]=0; ww[n*P]=0; }
    ulong epoch=0, edge=0;
    for(uint n=0;n<N;n++) {
        ulong x=s64(t[n],mint);
        if(!lt64(x,edge)) {
            epoch=i64(__softfloat64_cvt_f64_to_i64(d64(x,period),1));
            ulong next=m64(period,a64(epoch,ONE64));
            ulong bound=m64(0x3ce0000000000000UL,gt64(next,ONE64)?next:ONE64);
            edge=s64(next,bound); // Same eight-epsilon cycle-boundary guard as CPU.
        }
        ulong phase=fused ? __softfloat64_fma(period ^ (1UL<<63),epoch,x,0) : s64(x,m64(period,epoch));
        uint index=(uint)trunc64(d64(phase,bin))+1;
        wy[index*P]=fused ? __softfloat64_fma(y[n],w[n],wy[index*P],0) : a64(wy[index*P],m64(y[n],w[n]));
        ww[index*P]=a64(ww[index*P],w[n]);
    }
    for(uint n=1,index=bins-oversample;n<=oversample;n++,index++) { wy[index*P]=wy[n*P]; ww[index*P]=ww[n*P]; }
    for(uint n=1;n<=bins;n++) { wy[n*P]=a64(wy[n*P],wy[(n-1)*P]); ww[n*P]=a64(ww[n*P],ww[(n-1)*P]); }
}

// Phase windows are independent after the ordered prefix sums. A deterministic
// max with the original duration/phase index as tie-break preserves first wins.
kernel void exact_bls_score(device const ulong *t [[buffer(0)]],
                      device const ulong *y [[buffer(1)]],
                      device const ulong *w [[buffer(2)]],
                      device const ulong *periods [[buffer(3)]],
                      device const int *durations [[buffer(4)]],
                      device const ulong *work [[buffer(5)]],
                      device ulong *out [[buffer(6)]],
                      constant uint *args [[buffer(7)]],
                      constant ulong *scalars [[buffer(8)]],
                      uint p [[threadgroup_position_in_grid]],
                      uint lane [[thread_index_in_threadgroup]]) {
    uint P=args[1], D=args[2], oversample=args[3], likelihood=args[4];
    ulong bin=scalars[0],sy=scalars[1],sw=scalars[2];
    uint bins=(uint)__softfloat64_cvt_f64_to_i64(d64(periods[p],bin),2)+oversample;
    device const ulong *wy=work+p, *ww=work+args[6]*P+p;
    threadgroup ulong values[7*32];
    threadgroup uint indices[32];
    for(uint k=0;k<7;k++) values[k*32+lane]=0;
    indices[lane]=0xffffffffU;
    ulong best=0xfff0000000000000UL;
    for(uint k=0;k<D;k++) {
        uint dur=(uint)durations[k];
        for(uint n=lane;n<=bins-dur;n+=32) {
            ulong yi=s64(wy[(n+dur)*P],wy[n*P]), wi=s64(ww[(n+dur)*P],ww[n*P]);
            ulong yo=s64(sy,yi), wo=s64(sw,wi);
            if(lt64(wi,EPS64)||lt64(wo,EPS64)) continue;
            yi=d64(yi,wi); yo=d64(yo,wo);
            if(lt64(yo,yi)) continue;
            ulong depth=s64(yo,yi);
            ulong variance=a64(d64(ONE64,wi),d64(ONE64,wo));
            if(!likelihood && gt64(best,0UL)) {
                ulong lhs=m64(depth,depth), rhs=m64(m64(best,best),variance);
                if((lhs>>52)<0x7ff && (rhs>>52)<0x7ff && gt64(lhs,MIN64) && gt64(rhs,MIN64)
                    && lt64(lhs,m64(rhs,GUARD64))) continue;
            }
            ulong err=0,snr=0,loglike=0;
            if(likelihood) loglike=m64(m64(m64(HALF64,wi),depth),depth);
            else { err=__softfloat64_fsqrt(variance,0); snr=d64(depth,err); }
            ulong objective=likelihood ? loglike : snr;
            if(gt64(objective,best)) {
                if(likelihood) { err=__softfloat64_fsqrt(variance,0); snr=d64(depth,err); }
                else loglike=m64(m64(m64(HALF64,wi),depth),depth);
                best=objective; values[lane]=best; values[32+lane]=depth; values[64+lane]=err;
                values[96+lane]=m64(i64(dur),bin); values[128+lane]=n;
                values[160+lane]=snr; values[192+lane]=loglike;
                indices[lane]=k*(bins+1)+n;
            }
        }
    }
    values[lane]=best;
    threadgroup_barrier(mem_flags::mem_threadgroup);
    if(lane==0) {
        uint winner=0;
        for(uint j=1;j<32;j++) {
            if(gt64(values[j],values[winner]) ||
                (__softfloat64_feq(values[j],values[winner]) && indices[j]<indices[winner])) winner=j;
        }
        for(uint k=0;k<7;k++) out[k*P+p]=values[k*32+winner];
    }
}
'''


def identity():
    return hashlib.sha256((HOST_SOURCE + METAL_SOURCE + FLOAT64_SOURCE + platform.machine()).encode()).hexdigest()


class MetalKernel:
    def __init__(self):
        if sys.platform != 'darwin' or platform.machine() != 'arm64':
            raise MetalUnavailable('Apple Silicon is required')
        import ctypes
        from .archive import root
        from .network import file_lock
        cache = root() / 'cache' / 'bls-metal'
        cache.mkdir(parents=True, exist_ok=True)
        destination = cache / (identity() + '.dylib')
        with file_lock('bls-metal-build', timeout=60):
            if not destination.exists():
                with tempfile.TemporaryDirectory(dir=cache) as temp:
                    path = Path(temp)
                    (path/'bridge.m').write_text(HOST_SOURCE)
                    subprocess.run(['/usr/bin/clang', '-arch', 'arm64', '-O3', '-ffp-contract=off',
                                    '-fobjc-arc', '-dynamiclib', '-framework', 'Foundation', '-framework', 'Metal',
                                    str(path/'bridge.m'), '-o', str(path/'bridge.dylib')],
                                   check=True, capture_output=True, timeout=60)
                    os.replace(path/'bridge.dylib', destination)
        self.library = ctypes.CDLL(str(destination))
        self.library.bls_metal_init.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_int]
        self.library.bls_metal_device.restype = ctypes.c_char_p
        self.function = self.library.bls_metal_run
        pointer = ctypes.POINTER(ctypes.c_double)
        self.function.argtypes = [ctypes.c_int,pointer,pointer,pointer,ctypes.c_int,pointer,
                                 ctypes.c_int,pointer,ctypes.c_int,ctypes.c_int,ctypes.c_int,
                                 ctypes.c_int,pointer,ctypes.c_char_p,ctypes.c_int]
        self.function.restype = ctypes.c_int
        error = ctypes.create_string_buffer(4096)
        if self.library.bls_metal_init((FLOAT64_SOURCE + METAL_SOURCE).encode(), error, len(error)):
            raise MetalUnavailable(error.value.decode(errors='replace'))
        self.device = self.library.bls_metal_device().decode()
        self.fused = 0
        self.tile = 4096
        self.lock = threading.Lock()

    def __call__(self, t, y, ivar, periods, durations, oversample, likelihood):
        import ctypes
        arrays = [np.ascontiguousarray(a, dtype=np.float64) for a in (t,y,ivar,periods,durations)]
        t,y,ivar,periods,durations = arrays
        if (any(a.ndim != 1 or not len(a) or not np.isfinite(a).all() for a in arrays)
                or len(t) != len(y) or len(t) != len(ivar) or len(t)>150000
                or len(periods)>1000000 or len(durations)>32 or not 1<=oversample<=100
                or np.any(np.diff(t)<0) or np.any(ivar<=0) or min(durations)<1e-6
                or min(periods)<=max(durations) or np.ptp(t)/min(periods)>1e9
                or max(periods)/(min(durations)/oversample)>65536):
            raise MetalUnavailable('Input exceeds the bounded Metal BLS domain')
        out = np.zeros((7,len(periods)), dtype=np.float64)
        pointer = ctypes.POINTER(ctypes.c_double)
        ptr = lambda a: a.ctypes.data_as(pointer)
        error = ctypes.create_string_buffer(4096)
        with self.lock:
            status = self.function(len(t),ptr(t),ptr(y),ptr(ivar),len(periods),ptr(periods),
                                   len(durations),ptr(durations),oversample,likelihood,self.fused,
                                   self.tile,ptr(out),error,len(error))
        if status:
            raise MetalUnavailable(f'Metal BLS failed ({status}): {error.value.decode(errors="replace")}')
        return tuple(out)


@lru_cache(maxsize=1)
def kernel():
    """Build and validate against this host's exact pinned Astropy arithmetic."""
    from .bls import UPSTREAM_MATCHES, _verify
    if not UPSTREAM_MATCHES:
        return None
    try:
        run = MetalKernel()
        for fused in (0,1):
            run.fused = fused
            if _verify(run):
                return run
    except (OSError, ValueError, MetalUnavailable, subprocess.SubprocessError):
        return None
    return None


def profile_identity():
    """Invalidate a speed qualification after code, Python, or OS changes."""
    from .search_cache import implementation
    return hashlib.sha256((identity()+implementation()+platform.platform()+platform.node()).encode()).hexdigest()


def profile_path():
    from .archive import root
    return root() / 'cache' / 'bls-metal' / 'qualification.json'


@lru_cache(maxsize=1)
def qualification():
    try:
        result=json.loads(profile_path().read_text())
        if (isinstance(result,dict) and result.get('schema')==1
                and result.get('identity')==profile_identity() and result.get('exact_outputs') is True
                and result.get('enabled') is True and result.get('gpu_exercised') is True
                and type(result.get('repeats')) is int and result['repeats']>=2
                and result.get('paired_wins')==result['repeats']
                and isinstance(result.get('device'),str) and result['device']
                and np.isfinite(result.get('pool_speedup',0)) and result.get('pool_speedup',0)>=1.05):
            return result
    except (OSError,ValueError,TypeError):
        pass
    return None


_failed = False
_diagnostics = {'gpu_calls':0,'gpu_periods':0,'gpu_wall_seconds':0.,'busy_fallbacks':0,'error_fallbacks':0}


def diagnostics(reset=False):
    result=dict(_diagnostics)
    if reset:
        for key in _diagnostics: _diagnostics[key]=0. if key.endswith('seconds') else 0
    return result


def try_run(t,y,ivar,periods,durations,oversample,likelihood):
    """One host GPU user; other CPU workers continue without waiting for it.

    `metal` is the explicit benchmark override. Automatic use requires a matching
    full-pool qualification, not a synthetic single-kernel speed claim.
    """
    global _failed
    mode=os.environ.get('EXOPLANET_WORLD_DISCOVERY_BLS_BACKEND','auto').lower()
    if mode not in {'auto','metal'} or sys.platform!='darwin' or platform.machine()!='arm64' or _failed:
        return None
    qualified=qualification() if mode=='auto' else None
    if mode=='auto' and qualified is None:
        return None
    # Small dispatches/refinements and oversized phase tables favor the CPU.
    bins=int(np.ceil(max(periods)/(min(durations)/oversample)))+oversample
    if len(periods)<2048 or bins>8192 or len(t)>150000 or len(durations)>32:
        return None
    from .archive import root, ArchiveError
    from .network import file_lock
    try:
        # Nonblocking: filling the GPU's queue would starve our CPU pool.
        with file_lock('bls-metal-device', timeout=0):
            run=kernel()
            if run is None:
                _failed=True
                _diagnostics['error_fallbacks']+=1
                return None
            if qualified and qualified.get('device')!=run.device:
                return None
            start=time.perf_counter()
            output=run(t,y,ivar,periods,durations,oversample,likelihood)
            if not np.isfinite(output[0]).all():
                return None  # Undefined empty windows use the upstream behavior.
            _diagnostics['gpu_calls']+=1
            _diagnostics['gpu_periods']+=len(periods)
            _diagnostics['gpu_wall_seconds']+=time.perf_counter()-start
            return output
    except ArchiveError:
        _diagnostics['busy_fallbacks']+=1
    except (OSError,ValueError,MetalUnavailable,subprocess.SubprocessError):
        _failed=True
        _diagnostics['error_fallbacks']+=1
        logging.warning('Metal BLS unavailable; retaining the exact CPU search',exc_info=True)
    return None
