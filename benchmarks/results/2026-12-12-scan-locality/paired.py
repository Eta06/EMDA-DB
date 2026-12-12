"""Run in the Linux scan lab, after building the candidate. Uses distinct fresh fixtures."""
from pathlib import Path
import hashlib,json,os,subprocess,time
lab=Path.cwd()
if not lab.name.startswith('emda-scanloc-'):
    raise SystemExit('use scan lab')
bin_dir=lab/'bin'
for label in ('baseline','hints'):
    binary=bin_dir/label
    print(label,hashlib.sha256(binary.read_bytes()).hexdigest(),flush=True)

def run(label, phase, program, data, keys):
    for p in data.rglob('*'):
        if p.is_file():
            with p.open('rb') as f:
                os.fsync(f.fileno())
                os.posix_fadvise(f.fileno(),0,0,os.POSIX_FADV_DONTNEED)
    cmd=['docker','run','--rm','--network','none','--cpus=2','-v',f'{data}:/data','-v',f'{bin_dir}:/probe:ro']
    if phase!='prepare':
        cmd+=['--memory=64m','--memory-swap=64m']
    cmd+=['debian:bookworm-slim','sh','-ec','"$@"; cat /sys/fs/cgroup/memory.peak; cat /sys/fs/cgroup/memory.events','sh','/probe/'+program]
    if phase=='scan':
        cmd+=['scan','/data/fixture',str(keys)]
    else:
        cmd+=['economy','/data/fixture',str(keys),phase]
    started=time.monotonic()
    response=subprocess.check_output(cmd,text=True).splitlines()
    print(label,phase,round(time.monotonic()-started,3),response,flush=True)
    if 'oom_kill 0' not in response or 'oom 0' not in response:
        raise RuntimeError('memory event')
    if phase=='scan':
        r=json.loads(response[0])
        if r['scanned']!=keys or r['sha256']!='00b24bcb45cd154b76d0e3a763444996ac05a1591955f3933442cb0338d6afbc':
            raise RuntimeError('model mismatch')

for i,label in enumerate(['hints','baseline','baseline','hints']):
    data=lab/f'pair{i}'
    (data/'fixture').mkdir(parents=True)
    for phase,program in [('prepare','baseline'),('reclaim',label),('scan','scan_locality_probe')]:
        run(label,phase,program,data,1000000)
