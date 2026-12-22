"""Bounded real-SDK fork benchmark, isolated from production data and network.

Host mode snapshots only two template rollouts and their metadata, never auth.
Container mode accepts only prepare_fork/close (no turn, intent or order).
"""
import asyncio,json,os,shutil,sqlite3,subprocess,sys,time
from pathlib import Path

ROOT=Path('/var/lib/doxagent/releases/ibkr-stock-probe-20261223')
DATA=Path('/var/lib/docker/volumes/doxagent-v2_v2-data/_data')

def freeze():
    ROOT.mkdir(mode=0o700,exist_ok=True)
    assert not (ROOT/'input.json').exists(),'Use a new probe directory for another snapshot'
    c=sqlite3.connect((DATA/'workspaces/worker-jobs.sqlite3').as_uri()+'?mode=ro',uri=True)
    configs={}
    for raw, in c.execute("SELECT config FROM w3_ready_slots WHERE state='READY'"):
        v=json.loads(raw);g=v['profile'].get('inventory_group')
        if g in ('fast_sol','fast_deepseek'):configs[g]=v
    assert len(configs)==2
    home=ROOT/'data/codex-home';home.mkdir(parents=True)
    # Configuration defines provider aliases. No auth.json or production env.
    shutil.copyfile(DATA/'codex-home/config.toml',home/'config.toml')
    d=sqlite3.connect((DATA/'codex-home/state_5.sqlite').as_uri()+'?mode=ro',uri=True)
    d.row_factory=sqlite3.Row;parents=[]
    for config in configs.values():
        row=dict(d.execute('SELECT * FROM threads WHERE id=?',(config['parent_thread_id'],)).fetchone())
        original=Path(row['rollout_path']);relative=original.relative_to('/data')
        origin=DATA/relative
        assert origin.is_file() and origin.stat().st_size<20*1024**2
        target=ROOT/'data'/relative;target.parent.mkdir(parents=True,exist_ok=True)
        shutil.copyfile(origin,target);parents.append(row)
    (ROOT/'input.json').write_text(json.dumps(dict(configs=list(configs.values()),parents=parents)))

def host():
    if not (ROOT/'input.json').exists():
        freeze()
    else:
        assert '--reuse-snapshot' in sys.argv
    shutil.copyfile(__file__,ROOT/'probe.py')
    image=subprocess.check_output(['docker','inspect','--format','{{.Image}}','doxagent-v2-codex-worker-1'],text=True).strip()
    cmd=['docker','run','--rm','--name','doxagent-ibkr-stock-probe-20261223','--network','none',
         '--read-only','--cpus','1','--memory','2g','--pids-limit','160','--tmpfs','/tmp:rw,size=128m',
         '--mount',f'type=bind,src={ROOT}/data,dst=/data',
         '--mount',f'type=bind,src={ROOT}/input.json,dst=/input.json,readonly',
         '--mount',f'type=bind,src={ROOT}/probe.py,dst=/probe.py,readonly',
         '-e','CODEX_HOME=/data/codex-home','-e','DOXAGENT_CODEX_CONTAINER_ISOLATION=true',
         '-e','DOXAGENT_CODEX_RUNTIME_BIN=/opt/doxagent/codex-runtime/codex',
         '-e','DOXAGENT_CODEX_CAPABILITY_SECRET=isolated-benchmark-only-no-production-capability',
         '--entrypoint','python',image,'/probe.py','--container']
    subprocess.run(cmd,check=True,timeout=240)

def resources():
    pss=0
    for p in Path('/proc').iterdir():
        if p.name.isdecimal():
            try:
                pss+=sum(int(x.split()[1]) for x in (p/'smaps_rollup').read_text().splitlines() if x.startswith('Pss:'))
            except OSError:pass
    cpu=int(dict(x.split() for x in Path('/sys/fs/cgroup/cpu.stat').read_text().splitlines())['usage_usec'])
    return dict(pss_kib=pss,memory=int(Path('/sys/fs/cgroup/memory.current').read_text()),cpu_usec=cpu)

async def container():
    input=json.loads(Path('/input.json').read_text());results=[]
    seeded=False
    for n in (2,4,8):
        processes=[];before=resources();started=time.monotonic()
        async def reply(proc,kind):
            while True:
                line=await asyncio.wait_for(proc.stdout.readline(),45)
                if not line:raise RuntimeError('capsule EOF')
                value=json.loads(line)
                if value['type']=='error':raise RuntimeError(str(value))
                if value['type']==kind:return value
        async def boot():
            proc=await asyncio.create_subprocess_exec(sys.executable,'-m','doxagent.codex_worker.capsule_child',
                stdin=-1,stdout=-1,stderr=asyncio.subprocess.DEVNULL,
                env={**os.environ,'DOXAGENT_CAPSULE_W3':'1'})
            processes.append(proc);return proc,await reply(proc,'boot_ready')
        try:
            boots=await asyncio.gather(*(boot() for _ in range(n)))
            init_at=time.monotonic();initialized=resources()
            if not seeded:
                d=sqlite3.connect('/data/codex-home/state_5.sqlite',timeout=10)
                columns={r[1] for r in d.execute('PRAGMA table_info(threads)')}
                for row in input['parents']:
                    row={k:v for k,v in row.items() if k in columns}
                    names=','.join('"'+k+'"' for k in row)
                    d.execute('INSERT OR IGNORE INTO threads('+names+') VALUES('+','.join('?' for _ in row)+')',list(row.values()))
                d.commit();d.close();seeded=True
            async def fork(i,proc):
                config=input['configs'][i%2];profile=config['profile']
                cwd=Path('/data/workspaces')/(f'probe-{n}-{i}');cwd.mkdir(parents=True,exist_ok=True)
                for name,text in config['instructions'].items():
                    p=cwd/name;p.parent.mkdir(parents=True,exist_ok=True);p.write_text(text)
                request=dict(run_id=f'probe-{n}-{i}',ticker='GLOBAL',node='persistent_runtime_w3',
                    agent_role='w3_duty_trading_expert',attempt_id='prepared',prompt='',output_schema={},
                    model=profile['model'],model_provider=profile.get('provider'),effort=profile['effort'],
                    read_only=True,data_mcp_enabled=False,research_assets_mcp_enabled=False,
                    w3_harness_profile=config.get('w3_harness_profile'),w3_entry_version=config.get('w3_entry_version'),
                    web_search_mode='disabled')
                proc.stdin.write((json.dumps(dict(type='prepare_fork',request=request,cwd=str(cwd),
                    parent_thread_id=config['parent_thread_id']))+'\n').encode());await proc.stdin.drain()
                value=await reply(proc,'ready');return dict(i=i,thread=value['thread_id'],after_s=time.monotonic()-init_at)
            # Background replenishment uses one cold owner. Sequential forks;
            # n=8 parallel SDK initialization separately bounds burst pressure.
            forks=[await fork(i,proc) for i,(proc,_) in enumerate(boots)]
            loaded=resources();idle=resources();await asyncio.sleep(2);after=resources()
            results.append(dict(n=n,init_s=init_at-started,total_s=time.monotonic()-started,
                init=initialized,loaded=loaded,before=before,idle_cpu_usec=after['cpu_usec']-idle['cpu_usec'],forks=forks))
        finally:
            for proc in processes:
                if proc.returncode is None:
                    try:proc.stdin.write(b'{"type":"close"}\n');await proc.stdin.drain()
                    except (BrokenPipeError,ConnectionResetError):pass
            for proc in processes:
                try:await asyncio.wait_for(proc.wait(),8)
                except TimeoutError:proc.kill();await proc.wait()
        results[-1]['after_close']=resources()
    print(json.dumps(dict(method='real SDK, frozen production templates, no turn/network/auth/production volume; 1CPU 2GiB',results=results)))

if __name__=='__main__':
    if '--container' in sys.argv:asyncio.run(container())
    else:host()
