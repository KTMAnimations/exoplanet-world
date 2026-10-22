"""Line-oriented persistent child. Parent owns scheduling and all work leases."""
from contextlib import redirect_stderr, redirect_stdout
import json
import os
from pathlib import Path
import sys
import signal
import time
import traceback


def serve():
    import resource
    if hasattr(os, 'nice'): os.nice(10)
    if sys.platform == 'linux':
        import ctypes
        ctypes.CDLL(None).prctl(1, signal.SIGKILL)  # PR_SET_PDEATHSIG; no orphan work after supervisor failure.
        if os.getppid() != int(os.environ.get('EXOPLANET_WORLD_DISCOVERY_PARENT_PID',os.environ.get('EXORELAY_DISCOVERY_PARENT_PID',os.getppid()))): return
        memory = int(os.environ.get('EXOPLANET_WORLD_DISCOVERY_WORKER_MEMORY_BYTES',os.environ.get('EXORELAY_DISCOVERY_WORKER_MEMORY_BYTES',str(3 * 1024**3))))
        resource.setrlimit(resource.RLIMIT_AS, (memory,memory))
        from .limits import FILE_BYTES
        file_limit = FILE_BYTES
        resource.setrlimit(resource.RLIMIT_FSIZE, (file_limit,file_limit))
    for line in sys.stdin:
        command = json.loads(line)
        directory = Path(command['directory'])
        os.environ['EXOPLANET_WORLD_DISCOVERY_CURRENT_JOB']=str(command['job'])
        os.environ['EXORELAY_DISCOVERY_CURRENT_JOB']=str(command['job'])
        started = time.monotonic()
        if sys.platform == 'linux':
            usage = resource.getrusage(resource.RUSAGE_SELF)
            cpu_limit = max(1,int(os.environ.get('EXOPLANET_WORLD_DISCOVERY_CPU_SECONDS',os.environ.get('EXORELAY_DISCOVERY_CPU_SECONDS','900'))))
            # Soft CPU budget is relative to accumulated CPU in this persistent
            # process. The hard limit stays unchanged so the next job can reset it.
            _, hard = resource.getrlimit(resource.RLIMIT_CPU)
            resource.setrlimit(resource.RLIMIT_CPU,(int(usage.ru_utime+usage.ru_stime)+cpu_limit,hard))
        with (directory/'process.log').open('a') as log, redirect_stdout(log), redirect_stderr(log):
            try:
                from .process import main
                main(directory)
            except BaseException:
                traceback.print_exc()
        rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        if sys.platform != 'darwin': rss *= 1024
        print(json.dumps({'job': command['job'], 'seconds': time.monotonic()-started, 'rss_bytes':rss}), flush=True)


if __name__ == '__main__':
    serve()
