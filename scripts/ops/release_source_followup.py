"""Thin source-followup overlays, using the installed canonical Owner."""
import argparse
import copy
import hashlib
import importlib.util
import json
import shlex
import subprocess
import tarfile
import time
from pathlib import Path

ROOT=Path('/var/lib/doxagent/releases')
REPO=Path('/home/ubuntu/doxagent')
ROLES=('v2-message-bus','v2-content-enrichment','v2-site-access','v2-message-collector')

def run(args):
    return subprocess.check_output(args,text=True).strip()

def git(commit,path):
    return subprocess.check_output(['sudo','-u','ubuntu','git','-C',str(REPO),'show',commit+':'+path])

def role_files(commit,role):
    paths=run(['sudo','-u','ubuntu','git','-C',str(REPO),'diff','--name-only','312cc95b9',commit]).splitlines()
    paths=[p for p in paths if p.startswith('src/')]
    if role=='v2-site-access':return [p for p in paths if '/site_strategy/' in p]
    if role=='v2-message-collector':
        return [p for p in paths if ('/collection_plane/' in p and not p.endswith('/bridge.py'))
            or p.endswith(('/publisher_http.py','/technology_sources.py','/storage_lane.py','/barrons_listing.py'))]
    return [p for p in paths if '/message_bus_v2/' in p and
            ('/collection_plane/' not in p or p.endswith('/bridge.py'))]


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action',choices=['build','deploy'])
    parser.add_argument('--commit',required=True)
    parser.add_argument('--web-archive',type=Path)
    parser.add_argument('--phase',choices=['site','bus','body','collector'])
    parser.add_argument('--role',choices=ROLES,help='Build just one correction on its actual current image')
    args=parser.parse_args()
    commit=run(['sudo','-u','ubuntu','git','-C',str(REPO),'rev-parse',args.commit])
    directory=ROOT/('source-followup-'+commit[:12]);directory.mkdir(mode=0o700,exist_ok=True)
    owner_path=ROOT/'storage_release.py'
    owner_sha=hashlib.sha256(owner_path.read_bytes()).hexdigest()
    spec=importlib.util.spec_from_file_location('efficiency_owner',owner_path)
    owner=importlib.util.module_from_spec(spec);spec.loader.exec_module(owner)
    with owner.lock(ROOT):
        state=json.loads((ROOT/'state.json').read_text())
        config=json.loads((ROOT/'compose.current.json').read_text())
        if args.action=='build':
            roles=(args.role,) if args.role else ROLES
            if 'v2-web' in roles:assert args.web_archive and args.web_archive.is_file()
            manifest={'commit':commit,'owner_sha':owner_sha,'compose_command':state['compose_base_command'],
                      'baselines':{},'components':{},'hashes':{}}
            for role in roles:
                info=json.loads(run(['docker','inspect','doxagent-v2-'+role+'-1']))[0]
                assert state['components'][role]['current']['image']==info['Image']
                manifest['baselines'][role]=info['Image']
                context=directory/role;context.mkdir(exist_ok=True)
                base='doxagent-v2:efficiency-base-'+role+'-'+info['Image'][7:19]
                subprocess.run(['docker','tag',info['Image'],base],check=True)
                recipe=['FROM '+base,'USER root','LABEL org.opencontainers.image.revision='+commit]
                hashes={}
                if role=='v2-web':
                    html=context/'html';html.mkdir(exist_ok=True)
                    with tarfile.open(args.web_archive) as archive:
                        archive.extractall(html,filter='data')
                    recipe+=['COPY html/ /usr/share/nginx/html/']
                    check=['docker','exec','doxagent-v2-'+role+'-1','wget','-q','-T','3','--spider','http://127.0.0.1/index.html']
                else:
                    for path in role_files(commit,role):
                        data=git(commit,path);target=context/path;target.parent.mkdir(parents=True,exist_ok=True);target.write_bytes(data)
                        hashes[path]=hashlib.sha256(data).hexdigest()
                        recipe+=['COPY --chmod=0644 '+path+' /app/'+path]
                    directories=sorted({str(Path('/app')/Path(p).parent) for p in hashes if p.endswith('.py')})
                    recipe+=['RUN umask 022 && python -m compileall -q --invalidation-mode checked-hash '+' '.join(shlex.quote(p) for p in directories)]
                    code='import hashlib; expected='+repr(hashes)+'; assert all(hashlib.sha256(open("/app/"+p,"rb").read()).hexdigest()==h for p,h in expected.items())'
                    recipe+=['RUN python -c '+shlex.quote(code)]
                    check=['docker','exec','doxagent-v2-'+role+'-1','python','-c',code]
                recipe+=['USER '+(info['Config'].get('User') or 'root')]
                (context/'Dockerfile').write_text('\n'.join(recipe)+'\n')
                tag='doxagent-v2:source-followup-'+commit[:12]+'-'+role
                subprocess.run(['docker','build','-t',tag,str(context)],check=True)
                image=run(['docker','image','inspect','--format','{{.Id}}',tag])
                candidate=copy.deepcopy(config['services'][role]);candidate.update(image=image,checks=[check])
                manifest['components'][role]=candidate;manifest['hashes'][role]=hashes
                state.setdefault('owned_images',[]).append(image)
                state.setdefault('candidates',[]).append({'image':image,'expires':time.time()+48*3600})
            owner.atomic(ROOT/'state.json',state);owner.atomic(directory/'manifest.private.json',manifest)
            print(json.dumps({'directory':str(directory),'images':{k:v['image'] for k,v in manifest['components'].items()}}))
            return
        assert args.phase
        manifest=json.loads((directory/'manifest.private.json').read_text())
        assert manifest['owner_sha']==owner_sha,'Owner changed; inspect before continuing'
        phases={'site':['v2-site-access'],'bus':['v2-message-bus'],
                'body':['v2-content-enrichment'],'collector':['v2-message-collector']}
        selected=[role for role in phases[args.phase] if role in manifest['components']]
        assert selected,'Manifest has no selected phase component'
        infos={role:json.loads(run(['docker','inspect','doxagent-v2-'+role+'-1']))[0] for role in selected}
        for role,info in infos.items():
            assert info['Image'] in {manifest['baselines'][role],manifest['components'][role]['image']},'Concurrent role release'
        for name in ['state.json','compose.current.json']:
            backup=directory/(name+'.'+args.phase+'.before.private')
            if not backup.exists():backup.write_bytes((ROOT/name).read_bytes());backup.chmod(0o600)
        stopped=[]
        try:
            if args.phase in {'bus','collector'}:
                from datetime import datetime,timezone,timedelta
                role='v2-message-bus' if args.phase=='bus' else 'v2-message-collector'
                component=manifest['components'][role]
                component.setdefault('environment',{})['DOXAGENT_SOURCE_ACCEPTANCE_UNTIL']=(datetime.now(timezone.utc)+timedelta(minutes=30 if args.phase=='bus' else 21)).isoformat()
            owner.reconcile=lambda *_:{'deferred':'normal resource timer owns unrelated cleanup'}
            for role in selected:
                owner.deploy(ROOT,state,{**manifest,'components':{role:manifest['components'][role]}})
        except BaseException:
            # Resume only the exact old owner if it still exists under that ID.
            # Canonical deploy handles replacement rollback itself.
            for container in stopped:
                existing=subprocess.run(['docker','inspect',container],capture_output=True,text=True)
                if existing.returncode==0:
                    info=json.loads(existing.stdout)[0]
                    if not info['State']['Running']:subprocess.run(['docker','start',container],check=True)
            raise
        receipt={'commit':commit,'phase':args.phase,'at':time.time(),'roles':{}}
        for role in selected:
            i=json.loads(run(['docker','inspect','doxagent-v2-'+role+'-1']))[0]
            receipt['roles'][role]={'id':i['Id'],'image':i['Image'],'started':i['State']['StartedAt']}
        owner.atomic(directory/(args.phase+'.deployed.json'),receipt);print(json.dumps(receipt))

if __name__=='__main__':main()
