"""Three-role O2 overlay; preserve each actual production image and Owner."""
import base64,copy,hashlib,importlib.util,json,os,shlex,subprocess,sys,time
from functools import partial
from pathlib import Path

ROOT=Path('/var/lib/doxagent/releases')

def call(args):return subprocess.check_output(args,text=True).strip()
def inventory():
    ids=call(['docker','ps','-aq']).splitlines()
    return {c['Name']:dict(id=c['Id'],image=c['Image'],status=c['State']['Status']) for c in json.loads(call(['docker','inspect',*ids]))}

def main():
    os.umask(0o077)
    payload=json.loads(Path(sys.argv[2]).read_text());commit=payload['commit']
    directory=ROOT/('o2-finite-'+commit[:12]);directory.mkdir(exist_ok=True)
    owner=directory/'owner.py';owner.write_bytes(base64.b64decode(payload['owner']))
    spec=importlib.util.spec_from_file_location('release',owner);release=importlib.util.module_from_spec(spec);spec.loader.exec_module(release)
    with release.lock(ROOT):
        state=json.loads((ROOT/'state.json').read_text())
        if sys.argv[1]=='build':
            config=json.loads((ROOT/'compose.current.json').read_text())
            manifest=json.loads((directory/'manifest.private.json').read_text()) if (directory/'manifest.private.json').exists() else dict(commit=commit,compose_command=state['compose_base_command'],components={},baselines={})
            receipts=json.loads((directory/'build.json').read_text())['roles'] if (directory/'build.json').exists() else {}
            for role,baseline in payload['roles'].items():
                container='doxagent-v2-'+role+'-1';info=json.loads(call(['docker','inspect',container]))[0]
                assert info['Image']==baseline['image']==state['components'][role]['current']['image'],role+' image changed'
                verify='import hashlib,json;from pathlib import Path;paths='+repr(list(payload['files']))+';print(json.dumps({p:hashlib.sha256(Path("/app",p).read_bytes()).hexdigest() if Path("/app",p).exists() else None for p in paths}))'
                assert json.loads(call(['docker','exec',container,'python','-c',verify]))==baseline['hashes'],role+' source changed'
                context=directory/role;context.mkdir(exist_ok=True);hashes={}
                for name,raw in payload['files'].items():
                    assert name.startswith('src/doxagent/') and '..' not in Path(name).parts
                    data=base64.b64decode(raw);target=context/name;target.parent.mkdir(parents=True,exist_ok=True);target.write_bytes(data);hashes[name]=hashlib.sha256(data).hexdigest()
                check='import hashlib;expected='+repr(hashes)+';assert all(hashlib.sha256(open("/app/"+p,"rb").read()).hexdigest()==h for p,h in expected.items());'+payload['smoke']
                build_base=baseline.get('build_base',info['Image'])
                base='doxagent-o2-finite:base-'+build_base[7:19];subprocess.run(['docker','tag',build_base,base],check=True)
                recipe=['FROM '+base,'USER root']+['COPY --chmod=0644 '+p+' /app/'+p for p in hashes]
                recipe+=['RUN python -m compileall -q --invalidation-mode checked-hash '+' '.join('/app/'+p for p in hashes),'USER '+(info['Config'].get('User') or 'root'),'RUN python -c '+shlex.quote(check)]
                (context/'Dockerfile').write_text('\n'.join(recipe)+'\n')
                tag='doxagent-o2-finite:'+role+'-'+commit[:12];subprocess.run(['docker','build','-t',tag,str(context)],check=True)
                image=call(['docker','image','inspect','--format','{{.Id}}',tag])
                candidate=copy.deepcopy(config['services'][role]);candidate.update(image=image,checks=[['docker','exec',container,'python','-c',check]])
                candidate.setdefault('environment',{}).update(DOXAGENT_BUILD_COMMIT=commit)
                manifest['components'][role]=candidate;manifest['baselines'][role]=info['Image']
                state.setdefault('owned_images',[]).append(image);state.setdefault('candidates',[]).append(dict(image=image,expires=time.time()+48*3600));release.atomic(ROOT/'state.json',state)
                receipts[role]=dict(image=image,baseline=info['Image'],build_base=build_base,hashes=hashes)
            release.atomic(directory/'manifest.private.json',manifest)
            receipt=dict(commit=commit,roles=receipts);release.atomic(directory/'build.json',receipt)
        else:
            manifest=json.loads((directory/'manifest.private.json').read_text());before=inventory()
            assert all(before['/doxagent-v2-'+r+'-1']['image'] in {i,manifest['components'][r]['image']} for r,i in manifest['baselines'].items()),'production images changed'
            if not (directory/'before.json').exists():release.atomic(directory/'before.json',before)
            release.reconcile=lambda *_:dict(deferred='normal host timer')
            release.stop_idle_scheduler=partial(release.stop_idle_scheduler,seconds=120)
            release.deploy(ROOT,state,manifest)
            after=inventory();changed={'/doxagent-v2-'+r+'-1' for r in manifest['components']}
            unchanged=[n for n in before if n not in changed]
            assert all(after[n]['id']==before[n]['id'] and after[n]['image']==before[n]['image'] for n in unchanged),'unrelated role changed'
            receipt=dict(commit=commit,roles={n:dict(before=before[n],after=after[n]) for n in changed},other_roles_unchanged=len(unchanged),at=time.time())
            release.atomic(directory/'deploy.json',receipt)
        print(json.dumps(receipt),flush=True)

if __name__=='__main__':main()
