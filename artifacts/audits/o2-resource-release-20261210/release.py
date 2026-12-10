"""Narrow overlays on verified live images, using the standard release Owner."""
import base64,copy,hashlib,importlib.util,json,os,shlex,subprocess,sys,time
from functools import partial
from pathlib import Path
ROOT=Path('/var/lib/doxagent/releases')
def call(args):return subprocess.check_output(args,text=True).strip()
def inventory():
    ids=call(['docker','ps','-aq']).split()
    return {c['Name']:dict(id=c['Id'],image=c['Image'],status=c['State']['Status'],
        memory=c['HostConfig']['Memory'],swap=c['HostConfig']['MemorySwap'])
        for c in json.loads(call(['docker','inspect',*ids]))}
def main():
    os.umask(0o077);payload=json.loads(Path(sys.argv[2]).read_text());commit=payload['commit']
    directory=ROOT/('o2-resource-'+commit[:12]);directory.mkdir(exist_ok=True)
    owner=directory/'owner.py';owner.write_bytes(base64.b64decode(payload['owner']))
    spec=importlib.util.spec_from_file_location('release',owner);release=importlib.util.module_from_spec(spec);spec.loader.exec_module(release)
    with release.lock(ROOT):
        state=json.loads((ROOT/'state.json').read_text())
        if sys.argv[1]=='build':
            config=json.loads((ROOT/'compose.current.json').read_text())
            manifest=dict(commit=commit,compose_command=state['compose_base_command'],components={},baselines={})
            receipts={}
            for role,values in payload['roles'].items():
                container='doxagent-v2-'+role+'-1';info=json.loads(call(['docker','inspect',container]))[0]
                assert info['Image']==values['image']==state['components'][role]['current']['image'],role+' image changed'
                verify='import hashlib,json;from pathlib import Path;names='+repr(list(values['files']))+';print(json.dumps({n:hashlib.sha256(Path("/app",n).read_bytes().replace(b"\\r\\n",b"\\n")).hexdigest() for n in names}))'
                assert json.loads(call(['docker','exec',container,'python','-c',verify]))==values['baseline_hashes'],role+' source drift'
                context=directory/role;context.mkdir(exist_ok=True);hashes={}
                for name,raw in values['files'].items():
                    assert name.startswith('src/doxagent/') and '..' not in Path(name).parts
                    data=base64.b64decode(raw);target=context/name;target.parent.mkdir(parents=True,exist_ok=True);target.write_bytes(data);hashes[name]=hashlib.sha256(data).hexdigest()
                check='import hashlib;expected='+repr(hashes)+';assert all(hashlib.sha256(open("/app/"+p,"rb").read()).hexdigest()==h for p,h in expected.items())'
                if role=='codex-worker':check+=';from doxagent.codex_worker.capsules import CapsuleRuntime;assert CapsuleRuntime.O2_RESIDENT_LIMIT==12'
                base='doxagent-o2-resource:base-'+info['Image'][7:19];subprocess.run(['docker','tag',info['Image'],base],check=True)
                recipe=['FROM '+base,'USER root']+['COPY --chmod=0644 '+p+' /app/'+p for p in hashes]
                recipe+=['RUN python -m compileall -q -f --invalidation-mode checked-hash '+' '.join('/app/'+p for p in hashes),'USER '+(info['Config'].get('User') or 'root'),'RUN python -c '+shlex.quote(check)]
                (context/'Dockerfile').write_text('\n'.join(recipe)+'\n')
                tag='doxagent-o2-resource:'+role+'-'+commit[:12];subprocess.run(['docker','build','-t',tag,str(context)],check=True)
                image=call(['docker','image','inspect','--format','{{.Id}}',tag])
                smoke=subprocess.check_output(['docker','run','--rm','--network','none','--memory=512m','--memory-swap=512m','--cpus=1',
                    '--cgroup-parent='+info['HostConfig']['CgroupParent'],'-v',str(directory/'smoke_linux.py')+':/tmp/smoke.py:ro',
                    '--entrypoint','python',image,'/tmp/smoke.py',role],text=True)
                candidate=copy.deepcopy(config['services'][role]);candidate.update(image=image,checks=[['docker','exec',container,'python','-c',check]])
                candidate.setdefault('environment',{}).update(DOXAGENT_BUILD_COMMIT=commit)
                manifest['components'][role]=candidate;manifest['baselines'][role]=info['Image']
                state.setdefault('owned_images',[]).append(image);state.setdefault('candidates',[]).append(dict(image=image,expires=time.time()+48*3600));release.atomic(ROOT/'state.json',state)
                receipts[role]=dict(image=image,baseline=info['Image'],hashes=hashes,smoke=json.loads(smoke))
            release.atomic(directory/'manifest.private.json',manifest);receipt=dict(commit=commit,roles=receipts)
            release.atomic(directory/'build.json',receipt)
        else:
            manifest=json.loads((directory/'manifest.private.json').read_text());before=inventory()
            assert all(before['/doxagent-v2-'+r+'-1']['image']==i for r,i in manifest['baselines'].items()),'production base changed'
            release.atomic(directory/'before.json',before)
            release.reconcile=lambda *_:dict(deferred='normal resource Owner timer')
            release.stop_idle_scheduler=partial(release.stop_idle_scheduler,seconds=120)
            release.deploy(ROOT,state,manifest)
            after=inventory();changed={'/doxagent-v2-'+r+'-1' for r in manifest['components']}
            assert all(after[n]['id']==v['id'] and after[n]['image']==v['image'] for n,v in before.items() if n not in changed)
            assert all(after[n]['memory']==v['memory'] and after[n]['swap']==v['swap'] for n,v in before.items())
            receipt=dict(commit=commit,roles={n:dict(before=before[n],after=after[n]) for n in changed},
                unrelated_unchanged=len(before)-len(changed),resource_limits_unchanged=True,at=time.time())
            release.atomic(directory/'deploy.json',receipt)
        print(json.dumps(receipt),flush=True)
if __name__=='__main__':main()
