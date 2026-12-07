"""Narrow Scheduler overlay through the existing production release owner."""
import base64,copy,hashlib,importlib.util,json,os,shlex,subprocess,sys,time
from pathlib import Path
ROOT=Path('/var/lib/doxagent/releases')
ROLE='v2-scheduler';CONTAINER='doxagent-v2-v2-scheduler-1'

def call(args):return subprocess.check_output(args,text=True).strip()
def inspect():return json.loads(call(['docker','inspect',CONTAINER]))[0]
def inventory():
    ids=call(['docker','ps','-aq']).splitlines()
    return {c['Name']:dict(id=c['Id'],image=c['Image'],status=c['State']['Status']) for c in json.loads(call(['docker','inspect',*ids]))}

def main():
    os.umask(0o077)
    payload=json.loads(Path(sys.argv[2]).read_text());commit=payload['commit']
    directory=ROOT/('runtime-lean-'+commit[:12]);directory.mkdir(exist_ok=True)
    owner=directory/'owner.py';owner.write_bytes(base64.b64decode(payload['owner']))
    spec=importlib.util.spec_from_file_location('release',owner);release=importlib.util.module_from_spec(spec);spec.loader.exec_module(release)
    with release.lock(ROOT):
        state=json.loads((ROOT/'state.json').read_text());info=inspect()
        if sys.argv[1]=='build':
            assert info['Image']==payload['expected_image']==state['components'][ROLE]['current']['image']
            baseline_check='import hashlib,json;paths='+repr(list(payload['files']))+';print(json.dumps({p:hashlib.sha256(open("/app/"+p,"rb").read()).hexdigest() for p in paths}))'
            assert json.loads(call(['docker','exec',CONTAINER,'python','-c',baseline_check]))==payload['baseline_hashes'],'production source changed'
            context=directory/'build';context.mkdir(exist_ok=True);hashes={}
            for name,raw in payload['files'].items():
                assert name.startswith('src/doxagent/') and '..' not in Path(name).parts
                data=base64.b64decode(raw);target=context/name;target.parent.mkdir(parents=True,exist_ok=True);target.write_bytes(data);hashes[name]=hashlib.sha256(data).hexdigest()
            check='import hashlib;expected='+repr(hashes)+';assert all(hashlib.sha256(open("/app/"+p,"rb").read()).hexdigest()==h for p,h in expected.items());from doxagent.ticker_initialization.runtime_inputs import ActivatedRuntimeInputs;assert hasattr(ActivatedRuntimeInputs,"identity_pin")'
            base='doxagent-runtime-lean:base-'+info['Image'][7:19];subprocess.run(['docker','tag',info['Image'],base],check=True)
            recipe=['FROM '+base,'USER root']+['COPY --chmod=0644 '+p+' /app/'+p for p in hashes]
            recipe+=['RUN python -m compileall -q --invalidation-mode checked-hash '+' '.join('/app/'+p for p in hashes),'USER '+(info['Config'].get('User') or 'root'),'RUN python -c '+shlex.quote(check)]
            (context/'Dockerfile').write_text('\n'.join(recipe)+'\n')
            tag='doxagent-runtime-lean:'+commit[:12];subprocess.run(['docker','build','-t',tag,str(context)],check=True)
            image=call(['docker','image','inspect','--format','{{.Id}}',tag]);config=json.loads((ROOT/'compose.current.json').read_text())
            candidate=copy.deepcopy(config['services'][ROLE]);candidate.update(image=image,checks=[['docker','exec',CONTAINER,'python','-c',check]])
            candidate.setdefault('environment',{}).update(DOXAGENT_BUILD_COMMIT=commit)
            manifest=dict(commit=commit,compose_command=state['compose_base_command'],components={ROLE:candidate},baseline=info['Image'])
            release.atomic(directory/'manifest.private.json',manifest)
            state.setdefault('owned_images',[]).append(image);state.setdefault('candidates',[]).append(dict(image=image,expires=time.time()+48*3600));release.atomic(ROOT/'state.json',state)
            receipt=dict(commit=commit,image=image,baseline=info['Image'],hashes=hashes)
            release.atomic(directory/'build.json',receipt)
        else:
            manifest=json.loads((directory/'manifest.private.json').read_text());assert info['Image']==manifest['baseline'],'production image changed'
            before=inventory();release.atomic(directory/'before.json',before)
            # Resource retirement remains with the normal host timer.
            release.reconcile=lambda *_:dict(deferred='normal host timer')
            from functools import partial
            release.stop_idle_scheduler=partial(release.stop_idle_scheduler,seconds=120)
            release.deploy(ROOT,state,manifest)
            after=inventory();unchanged=[name for name in before if name!='/'+CONTAINER]
            assert all(after[name]['id']==before[name]['id'] and after[name]['image']==before[name]['image'] for name in unchanged),'unrelated role changed'
            receipt=dict(commit=commit,before=before['/'+CONTAINER],after=after['/'+CONTAINER],other_roles_unchanged=len(unchanged),at=time.time())
            release.atomic(directory/'deploy.json',receipt)
        print(json.dumps(receipt),flush=True)

if __name__=='__main__':main()
