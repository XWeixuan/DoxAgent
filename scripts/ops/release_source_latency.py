"""Thin, role-scoped source latency release using the installed formal Owner."""
import argparse,copy,hashlib,importlib.util,json,shlex,subprocess,time
from pathlib import Path

ROOT=Path('/var/lib/doxagent/releases')
REPO=Path('/home/ubuntu/doxagent')
ROLES=('v2-site-access','v2-message-bus','v2-message-collector','v2-content-enrichment')
ENV={role:{'DOXAGENT_SOURCE_EXECUTION_CAPACITY':'1'} for role in ROLES}
ENV['v2-site-access'].update(DOXAGENT_SITE_ACCESS_BROWSER_MAX_PAGES='16',DOXAGENT_SITE_ACCESS_BROWSER_MAX_PROCESSES='12',
    DOXAGENT_SITE_ACCESS_BODY_BROWSER_MAX_PAGES='8',DOXAGENT_SITE_ACCESS_BODY_BROWSER_BORROW='true')
ENV['v2-content-enrichment']['DOXAGENT_CONTENT_ENRICHMENT_MAX_CONCURRENCY']='64'
ENV['v2-message-collector']['IBKR_NEWS_ARTICLE_CONCURRENCY']='12'
ENV['v2-message-collector']['DOXAGENT_SOURCE_BARRONS_HTTP_ROUTES']='de-standard-1,tr-standard-1,jp-standard-6'

def run(args):return subprocess.check_output(args,text=True).strip()
def git(commit,path):return subprocess.check_output(['sudo','-u','ubuntu','git','-C',str(REPO),'show',commit+':'+path])
def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('action',choices=['build','deploy']);p.add_argument('--commit',required=True);p.add_argument('--role',choices=ROLES);a=p.parse_args()
    commit=run(['sudo','-u','ubuntu','git','-C',str(REPO),'rev-parse',a.commit]);assert len(commit)==40
    directory=ROOT/('source-latency-'+commit[:12]);directory.mkdir(mode=0o700,exist_ok=True)
    owner_path=ROOT/'storage_release.py'
    owner_sha=hashlib.sha256(owner_path.read_bytes()).hexdigest()
    spec=importlib.util.spec_from_file_location('source_release_owner',owner_path);owner=importlib.util.module_from_spec(spec);spec.loader.exec_module(owner)
    with owner.lock(ROOT):
        state=json.loads((ROOT/'state.json').read_text());config=json.loads((ROOT/'compose.current.json').read_text())
        if a.action=='build':
            files=run(['sudo','-u','ubuntu','git','-C',str(REPO),'diff','--name-only','002d34e3926623e3b2699f598de05d3a5d9c9702',commit]).splitlines()
            files=[f for f in files if f.startswith('src/doxagent/') and f.endswith('.py')]
            assert files and 'src/doxagent/message_bus_v2/execution_capacity.py' in files
            manifest={'commit':commit,'owner_sha':owner_sha,'compose_command':state['compose_base_command'],'components':{},'baselines':{},'hashes':{}}
            for role in ((a.role,) if a.role else ROLES):
                role_files=([f for f in files if f.startswith('src/doxagent/site_strategy/') or f in {
                    'src/doxagent/settings.py','src/doxagent/message_bus_v2/execution_capacity.py',
                    'src/doxagent/message_bus_v2/publisher_http.py'}] if role=='v2-site-access' else
                    [f for f in files if not f.startswith('src/doxagent/site_strategy/')])
                info=json.loads(run(['docker','inspect','doxagent-v2-'+role+'-1']))[0]
                assert info['Image']==state['components'][role]['current']['image']
                manifest['baselines'][role]=info['Image']
                context=directory/role;context.mkdir(exist_ok=True)
                base='doxagent-v2:source-latency-base-'+role+'-'+info['Image'][7:19]
                subprocess.run(['docker','tag',info['Image'],base],check=True)
                recipe=['FROM '+base,'USER root','LABEL org.opencontainers.image.revision='+commit];hashes={}
                for path in role_files:
                    data=git(commit,path);target=context/path;target.parent.mkdir(parents=True,exist_ok=True);target.write_bytes(data)
                    hashes[path]=hashlib.sha256(data).hexdigest();recipe+=['COPY --chmod=0644 '+path+' /app/'+path]
                parents=sorted({str(Path('/app')/Path(path).parent) for path in role_files})
                recipe+=['RUN umask 022 && python -m compileall -q --invalidation-mode checked-hash '+' '.join(shlex.quote(p) for p in parents)]
                code='import hashlib; expected='+repr(hashes)+'; assert all(hashlib.sha256(open("/app/"+p,"rb").read()).hexdigest()==h for p,h in expected.items())'
                recipe+=['RUN python -c '+shlex.quote(code),'USER '+(info['Config'].get('User') or 'root')]
                (context/'Dockerfile').write_text('\n'.join(recipe)+'\n')
                tag='doxagent-v2:source-latency-'+commit[:12]+'-'+role
                subprocess.run(['docker','build','-t',tag,str(context)],check=True)
                image=run(['docker','image','inspect','--format','{{.Id}}',tag])
                candidate=copy.deepcopy(config['services'][role]);candidate.update(image=image)
                candidate.setdefault('environment',{}).update(ENV[role])
                candidate['checks']=[['docker','exec','doxagent-v2-'+role+'-1','python','-c',code]]
                # Grow only small old limits, not reservations. Real RSS and
                # host availability are acceptance criteria after deployment.
                if role in {'v2-message-collector','v2-content-enrichment'} and 0 < info['HostConfig'].get('Memory',0) < 4*1024**3:
                    candidate['mem_limit']='4g'
                    if 0 < info['HostConfig'].get('MemorySwap',0) < 4*1024**3:
                        candidate['memswap_limit']='4g'
                manifest['components'][role]=candidate;manifest['hashes'][role]=hashes
                state.setdefault('owned_images',[]).append(image)
                state.setdefault('candidates',[]).append({'image':image,'expires':time.time()+48*3600})
            # Installed Owner deliberately filters per-role candidate keys.
            # Resource limits therefore belong to its ordinary Compose base,
            # not to an ignored manifest key or a replacement Owner script.
            resources={'services':{role:{k:v[k] for k in ('mem_limit','memswap_limit') if k in v}
                                   for role,v in manifest['components'].items()}}
            resources['services']={k:v for k,v in resources['services'].items() if v}
            if resources['services']:
                owner.atomic(directory/'capacity.compose.json',resources)
                manifest['compose_command'] += ['-f',str(directory/'capacity.compose.json')]
            owner.atomic(ROOT/'state.json',state);owner.atomic(directory/'manifest.private.json',manifest)
            print(json.dumps({'commit':commit,'directory':str(directory),'owner_sha':owner_sha,'images':{k:v['image'] for k,v in manifest['components'].items()}}))
        else:
            assert a.role,'Deploy one dependency role at a time'
            manifest=json.loads((directory/'manifest.private.json').read_text())
            assert manifest['owner_sha']==owner_sha,'Owner changed; re-evaluate before release'
            role=a.role;current=json.loads(run(['docker','inspect','doxagent-v2-'+role+'-1']))[0]
            target=manifest['components'][role]
            assert current['Image'] in {manifest['baselines'][role],target['image']},'Concurrent role release; rebuild on the actual base'
            for name in ('state.json','compose.current.json'):
                backup=directory/(name+'.'+role+'.before.private')
                if not backup.exists():backup.write_bytes((ROOT/name).read_bytes());backup.chmod(0o600)
            owner.reconcile=lambda *_:{'deferred':'formal host resource timer retains ownership'}
            owner.deploy(ROOT,state,{**manifest,'components':{role:target}})
            after=json.loads(run(['docker','inspect','doxagent-v2-'+role+'-1']))[0]
            owner.atomic(directory/(role+'.deployed.json'),{'commit':commit,'image':after['Image'],'id':after['Id'],'started':after['State']['StartedAt'],'owner_sha':owner_sha})
            assert hashlib.sha256(owner_path.read_bytes()).hexdigest()==owner_sha
            print(json.dumps({'role':role,'image':after['Image'],'id':after['Id']}))

if __name__=='__main__':main()
