"""One lock, one stopped Scheduler, fixed cleanup boundary and idempotence check."""
import importlib.util,json,subprocess,sys
from datetime import UTC,datetime
from pathlib import Path
HERE=Path(__file__).resolve().parent;ROOT=HERE.parent
spec=importlib.util.spec_from_file_location('release',HERE/'owner.py');release=importlib.util.module_from_spec(spec);spec.loader.exec_module(release)
CONTAINER='doxagent-v2-v2-scheduler-1'
def run(args,**kwargs):return subprocess.check_output(args,text=True,**kwargs)
with release.lock(ROOT):
    stopped=None
    try:
        stopped=release.stop_idle_scheduler(seconds=120)
        release.atomic(HERE/'cleanup-stop.json',stopped)
        info=json.loads(run(['docker','inspect',CONTAINER]))[0]
        built=json.loads((HERE/'build.json').read_text())
        assert info['Image']==built['roles']['v2-scheduler']['image'] and not info['State']['Running']
        command=['docker','run','--rm','--network','none','--volumes-from',CONTAINER,'--entrypoint','python',info['Image']]
        def inspect():return json.loads(run(command[:3]+['-i']+command[3:]+['-'],input=(HERE/'inspect_o2.py').read_text()))
        before=inspect();release.atomic(HERE/'cleanup-before.json',before)
        assert before['finite_columns']
        at=datetime.now(UTC).isoformat()
        preview=json.loads(run(command+['-m','doxagent.persistent_runtime_v2.o2_cleanup','--at',at]))
        release.atomic(HERE/'cleanup-preview.json',preview)
        assert not any(row.get('possible_result_recovery') for row in preview['tickers'])
        fixed=['-m','doxagent.persistent_runtime_v2.o2_cleanup','--at',at,'--highwater',str(preview['highwater'])]
        applied=json.loads(run(command+fixed+['--apply']));release.atomic(HERE/'cleanup-applied.json',applied)
        repeated=json.loads(run(command+fixed+['--apply']));release.atomic(HERE/'cleanup-repeated.json',repeated)
        assert sum(r['drop']+r['retired_tasks'] for r in repeated['tickers'])==0,'cleanup was not idempotent'
        after=inspect();release.atomic(HERE/'cleanup-after.json',after)
        assert all(before['libraries'][t]['canonical']==after['libraries'][t]['canonical'] and before['libraries'][t]['active_version']==after['libraries'][t]['active_version'] for t in before['libraries']),'formal facts or active Reference changed'
        assert all(v['schema']==6 and not any(d=='KEEP_PENDING' and n for d,n in v['mappings']) for v in after['libraries'].values())
        print(json.dumps(dict(at=at,highwater=preview['highwater'],drop=sum(r['drop'] for r in applied['tickers']),fresh=sum(r['fresh'] for r in applied['tickers']),final=sum(len(r['legacy_final_ids']) for r in applied['tickers']),retired_tasks=sum(r['retired_tasks'] for r in applied['tickers']),formal_unchanged=True,idempotent=True)),flush=True)
    finally:
        if stopped:release.resume_scheduler(stopped)
