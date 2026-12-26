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
         '--read-only','--cpus','1','--memory','2g','--pids-limit','1024','--tmpfs','/tmp:rw,size=128m',
         '--mount',f'type=bind,src={ROOT}/data,dst=/data',
         '--mount',f'type=bind,src={ROOT}/input.json,dst=/input.json,readonly',
         '--mount',f'type=bind,src={ROOT}/probe.py,dst=/probe.py,readonly',
         '-e','CODEX_HOME=/data/codex-home','-e','DOXAGENT_CODEX_CONTAINER_ISOLATION=true',
         '-e','DOXAGENT_CODEX_RUNTIME_BIN=/opt/doxagent/codex-runtime/codex',
         '-e','DOXAGENT_CODEX_CAPABILITY_SECRET=isolated-benchmark-only-no-production-capability',
         '--entrypoint','python',image,'/probe.py','--container']
    if '--inventory' in sys.argv:
        candidate=Path('/tmp/ibkr-candidate-w3-ready.py')
        assert candidate.is_file()
        cmd[2:2]=['--mount',f'type=bind,src={candidate},dst=/app/src/doxagent/codex_worker/w3_ready.py,readonly']
        cmd.append('--inventory')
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
    if '--inventory' in sys.argv:
        return await inventory(input)
    seeded=False
    for n in (2,4,8):
        processes=[];before=resources();started=time.monotonic()
        async def reply(proc,kind):
            while True:
                line=await asyncio.wait_for(proc.stdout.readline(),45)
                if not line:
                    logs='\n'.join(p.read_text(errors='replace')[-1500:] for p in Path('/data').glob('capsule-*.err'))
                    raise RuntimeError('capsule EOF: '+logs[-3000:])
                value=json.loads(line)
                if value['type']=='error':raise RuntimeError(str(value))
                if value['type']==kind:return value
        async def boot():
            log=open('/data/capsule-'+str(len(processes))+'.err','w')
            proc=await asyncio.create_subprocess_exec(sys.executable,'-m','doxagent.codex_worker.capsule_child',
                stdin=-1,stdout=-1,stderr=log,
                env={**os.environ,'DOXAGENT_CAPSULE_W3':'1'})
            log.close()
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

async def inventory(input):
    from types import SimpleNamespace
    from contextlib import closing
    from doxagent.codex_worker.capsules import CapsuleRuntime
    from doxagent.codex_worker.job_store import JobStore
    from doxagent.codex_worker.workspace_store import LocalWorkspaceStore
    from doxagent.codex_worker.thread_lifecycle import WorkerThreadLifecycle
    from doxagent.codex_worker.w3_ready import W3ReadySlots
    results=[]
    for target in (1,2):
        root=Path('/data')/('inventory-'+str(target)+'-'+str(time.time_ns()))
        workspace=LocalWorkspaceStore(root);runtime=CapsuleRuntime(root)
        jobs=SimpleNamespace(store=JobStore(root),_runtime=runtime,_startup=asyncio.Semaphore(3),
            _active_lanes={'remote_wait':'realtime'},_processes_recovered=True,generation='isolated-probe')
        jobs.thread_lifecycle=WorkerThreadLifecycle(jobs,workspace)
        settings=SimpleNamespace(w3_ready_sol=6,w3_ready_luna=6,w3_prepare_timeout_seconds=180)
        class Slots(W3ReadySlots):
            def target(self,config):
                if config['profile'].get('inventory_group') in ('fast_sol','fast_deepseek'):
                    return target
                return super().target(config)
        slots=Slots(jobs,workspace,settings,SimpleNamespace(ready={}))
        configs=json.loads(json.dumps(input['configs']))
        for config in configs:config['profile']['research_assets_mcp_enabled']='false'
        ordinary=json.loads(json.dumps(next(c for c in configs if c['profile']['inventory_group']=='fast_sol')))
        ordinary['profile'].pop('inventory_group');configs.append(ordinary)
        with closing(jobs.store.connect()) as db,db:
            for parent in {c['parent_thread_id'] for c in configs}:
                db.execute("INSERT OR IGNORE INTO w3_thread_registry VALUES(?,'TEMPLATE',NULL,?,'ACTIVE')",(parent,parent))
        async def settled():
            until=time.monotonic()+90
            while slots.tasks:
                assert time.monotonic()<until,'stock did not converge'
                await asyncio.sleep(.1)
            with closing(jobs.store.connect()) as db:
                errors=db.execute("SELECT error FROM w3_ready_slots WHERE error IS NOT NULL").fetchall()
            assert not errors,errors
        try:
            start=time.monotonic();before=resources()
            for config in configs:await slots.configure(config)
            await settled();warm=resources();warm_s=time.monotonic()-start
            with closing(jobs.store.connect()) as db:
                counts=db.execute("SELECT coalesce(json_extract(config,'$.profile.inventory_group'),'ordinary'),count(*) FROM w3_ready_slots WHERE state='READY' AND case_id IS NULL GROUP BY 1").fetchall()
            assert sorted(counts)==[('fast_deepseek',target),('fast_sol',target),('ordinary',6)]
            claims=[];start=time.monotonic()
            # Four independent materials, two branches each; remote jobs remain
            # active throughout so the old starvation check cannot mask refill.
            for case in range(4):
                for config in configs[:2]:
                    began=time.monotonic()
                    value=await slots.claim(dict(case_id='case'+str(case),record_id=config['profile']['inventory_group'],
                        parent_thread_id=config['parent_thread_id'],profile=config['profile'],
                        w3_entry_version=config['w3_entry_version']))
                    claims.append(dict(ms=(time.monotonic()-began)*1000,**value))
            began=time.monotonic()
            ordinary_claim=await slots.claim(dict(case_id='ordinary-control',record_id='ordinary',
                parent_thread_id=ordinary['parent_thread_id'],profile=ordinary['profile'],
                w3_entry_version=ordinary['w3_entry_version']))
            ordinary_claim['ms']=(time.monotonic()-began)*1000
            assert ordinary_claim['claim_kind']=='POOL_HIT'
            from doxagent.codex_worker.schema import WorkerRunRequest
            from doxagent.codex_worker.startup_admission import startup_scope
            o2=WorkerRunRequest(run_id='o2-startup-control',ticker='GLOBAL',node='event_library_o2_maintain',
                agent_role='o2_event_library_maintainer',attempt_id='probe',prompt='',output_schema={},
                model=ordinary['profile']['model'],effort=ordinary['profile']['effort'],
                read_only=True,data_mcp_enabled=False,research_assets_mcp_enabled=False,web_search_mode='disabled')
            cwd=root/'o2-startup-control';cwd.mkdir()
            began=time.monotonic()
            with startup_scope(key='o2-startup-control',priority=0,o2=True):
                o2_thread=await runtime.prepare_fork(o2,cwd,ordinary['parent_thread_id'])
            o2_startup_s=time.monotonic()-began
            await settled();refill_s=time.monotonic()-start;peak=resources()
            with closing(jobs.store.connect()) as db:
                recovered=db.execute("SELECT coalesce(json_extract(config,'$.profile.inventory_group'),'ordinary'),count(*) FROM w3_ready_slots WHERE state='READY' AND case_id IS NULL GROUP BY 1").fetchall()
                bound=[r[0] for r in db.execute("SELECT thread_id FROM w3_ready_slots WHERE case_id IS NOT NULL")]
            assert sorted(recovered)==sorted(counts)
            for thread in bound:await runtime.release_thread(thread)
            await runtime.release_thread(o2_thread)
            results.append(dict(target=target,before=before,warm=warm,warm_s=warm_s,counts=counts,
                claims=claims,refill_s=refill_s,recovered=recovered,peak=peak,released_bound=resources()))
            results[-1].update(ordinary_claim=ordinary_claim,o2_startup_s=o2_startup_s)
        finally:
            await slots.close();await jobs.thread_lifecycle.close();await runtime.close()
        results[-1]['after_close']=resources()
    print(json.dumps(dict(method='actual candidate ReadySlots/CapsuleRuntime, ordinary stock6, frozen templates, active realtime job flag, no model/production effects; 1CPU 2GiB',results=results)))

if __name__=='__main__':
    if '--container' in sys.argv:asyncio.run(container())
    else:host()
