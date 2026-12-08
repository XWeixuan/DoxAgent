"""Host-owned builds, component releases and retryable resource retirement.

Use the same reconcile-resources command after deploy and from the host timer.
Private state includes the selected Compose environment needed for rollback;
printed build/reconcile/status receipts omit that environment.
"""
from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import tempfile
import time
from datetime import datetime
from pathlib import Path,PurePosixPath

DEFAULT_ROOT = Path('/var/lib/doxagent/releases')
REPOSITORIES = {'backend':'doxagent-v2','site':'doxagent-site-access',
                'supervisor':'doxagent-chrome-supervisor','web':'doxagent-v2-web',
                'guardian':'doxagent-initialization-guardian','repair-agent':'doxagent-initialization-repair-agent'}


def run(args, **kwargs):
    return subprocess.check_output(args, text=True, **kwargs).strip()


def atomic(path, value):
    path = Path(path); path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix+'.tmp')
    with tmp.open('w', encoding='utf-8') as f:
        if os.name=='posix':os.fchmod(f.fileno(),0o600)
        json.dump(value,f,ensure_ascii=False,indent=2); f.write('\n'); f.flush(); os.fsync(f.fileno())
    tmp.replace(path)


@contextlib.contextmanager
def lock(root):
    import fcntl
    root.mkdir(parents=True,exist_ok=True)
    with (root/'release.lock').open('a') as stream:
        fcntl.flock(stream,fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def inspect_images():
    ids = run(['docker','image','ls','-aq','--no-trunc']).splitlines()
    return json.loads(run(['docker','image','inspect',*sorted(set(ids))])) if ids else []


def inspect_containers():
    ids = run(['docker','ps','-aq','--no-trunc']).splitlines()
    return json.loads(run(['docker','inspect',*ids])) if ids else []


def image_index(images):
    return {name:image['Id'] for image in images for name in
            [image['Id'],*(image.get('RepoTags') or []),*(image.get('RepoDigests') or [])]}


def template_references(container, images):
    index=image_index(images);references=set()
    def visit(value):
        if isinstance(value,str) and value in index:references.add(index[value])
        elif isinstance(value,dict):
            for item in value.values():visit(item)
        elif isinstance(value,list):
            for item in value:visit(item)
    for entry in container.get('Config',{}).get('Env') or []:
        key,_,value=entry.partition('=')
        # Compose interpolation metadata is inherited by every service but is
        # not a runtime image dependency. Only actual creator/template inputs pin.
        if 'TEMPLATE' not in key and key not in {'AGENT','DOXAGENT_INITIALIZATION_REPAIR_AGENT_IMAGE'}:continue
        try:visit(json.loads(value))
        except ValueError:visit(value)
    return references


def record_live_references(state, images, containers):
    for container in containers:
        component = (container.get('Config',{}).get('Labels') or {}).get('com.docker.compose.service')
        current = state.get('components',{}).get(component,{}).get('current')
        if not current or current['image'] != container['Image']:continue
        current['references'] = sorted(template_references(container,images))


def record_repair_references(state, containers):
    import sqlite3
    references=set()
    for container in containers:
        if (container.get('Config',{}).get('Labels') or {}).get('com.docker.compose.service')!='initialization-guardian':continue
        command=container['Config'].get('Cmd') or []
        if '--initialization-db' not in command:continue
        target=command[command.index('--initialization-db')+1]
        mount=next((m for m in container.get('Mounts',[]) if target.startswith(m['Destination'].rstrip('/')+'/')),None)
        if mount is None:raise ValueError('Guardian repair DB mount could not be resolved')
        path=Path(mount['Source'])/target[len(mount['Destination']):].lstrip('/')
        with sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True,timeout=5) as db:
            for image, in db.execute("SELECT json_extract(payload,'$.source_image_id') FROM initialization_repair_incidents WHERE status IN ('ACTIVE','HUMAN_REQUIRED') UNION SELECT json_extract(r.payload,'$.image_id') FROM initialization_repair_rounds r JOIN initialization_repair_incidents i ON i.id=r.incident_id WHERE i.status IN ('ACTIVE','HUMAN_REQUIRED')"):
                if image:references.add(image)
    state['repair_images']=sorted(references)


def capacity_snapshot(root,containers,*,now=None):
    """Rotate independent directory groups; keep last complete values on timeout."""
    if os.name != 'posix':return
    now=now or time.time();directory=root/'capacity';directory.mkdir(exist_ok=True)
    destination=directory/(datetime.fromtimestamp(now).strftime('%Y-%m-%d')+'.json')
    mounts={m['Source'] for c in containers for m in c.get('Mounts',[]) if m.get('Type')=='volume'}
    targets={str(root),'/var/lib/containerd','/var/log'}
    for mount in mounts:
        path=Path(mount)
        if path.is_dir():
            children=[p for p in path.iterdir() if p.is_dir() and not p.is_symlink()]
            targets.update(map(str,children)) if children else targets.add(mount)
    targets=sorted(targets)
    progress=directory/'scan-progress.json'
    prior=json.loads(progress.read_text()) if progress.exists() else {}
    cursor=prior.get('cursor','')
    page=[p for p in targets if p>cursor][:2]
    if not page:page=targets[:2]
    previous_days=sorted(directory.glob('????-??-??.json'))
    prior_day=previous_days[-1] if previous_days else None
    value=json.loads(destination.read_text()) if destination.exists() else json.loads(prior_day.read_text()) if prior_day else {'volumes':[]}
    samples={v['path']:v for v in value.get('volumes',[])}
    for target in page:
        if not Path(target).exists():continue
        try:
            result=subprocess.run(['du','-x','-B1','-d1',target],capture_output=True,text=True,timeout=25)
            error=result.stderr[:500] or None
            stdout=result.stdout
        except subprocess.TimeoutExpired as exc:
            stdout=exc.stdout or ''
            if isinstance(stdout,bytes):stdout=stdout.decode(errors='replace')
            error='incomplete: directory group scan time budget reached'
        entry=dict(path=target,at=now,entries=[dict(bytes=int(row.split('\t',1)[0]),path=row.split('\t',1)[1])
                   for row in stdout.splitlines() if '\t' in row],error=error)
        if error and target in samples and not samples[target].get('error'):
            samples[target]['latest_incomplete']={'at':now,'error':error}
        else:samples[target]=entry
    value.update(at=now,root=dict(zip(('total','used','free'),shutil.disk_usage('/'))),
                 volumes=list(samples.values()),owners=owner_status(containers),
                 directory_groups=targets,scan_cursor=page[-1] if page else '',
                 incomplete_groups=[p for p in targets if p not in samples or samples[p].get('error')],
                 group_totals_are_not_additive=True)
    free=value['root']['free']
    value['capacity_risk']='CRITICAL' if free<20*1024**3 else 'LOW_HEADROOM' if free<40*1024**3 else 'OK'
    atomic(destination,value)
    atomic(progress,dict(cursor=page[-1] if page else '',at=now))
    for path in directory.glob('????-??-??.json'):
        if now-path.stat().st_mtime>30*86400:path.unlink()


def owner_status(containers):
    """Read existing owner ledgers; never scan payloads or invent reclaim bytes."""
    import sqlite3
    result={}
    mounts={m['Source'] for c in containers for m in c.get('Mounts',[]) if m.get('Destination')=='/data' and m.get('Type')=='volume'}
    for root in sorted(mounts):
        base=Path(root)
        read_path=base/'read/v2.sqlite3'
        alias=base/'read/active.json'
        if alias.is_file():
            try:
                target=PurePosixPath(json.loads(alias.read_text())['path'])
                read_path=base.joinpath(*target.relative_to('/data').parts) if target.is_absolute() else alias.parent.joinpath(*target.parts)
                if not read_path.resolve().is_relative_to((base/'read').resolve()):raise ValueError('read alias escaped its volume')
            except (ValueError,KeyError,OSError) as exc:result['read_alias']={'error':str(exc)};read_path=base/'read/.invalid-alias'
        for name,relative in [('read','read/v2.sqlite3'),('research','research/research.sqlite3'),('initialization','initialization/control.sqlite3'),('bus','bus/bus.sqlite3'),('runtime','runtime/runtime.sqlite3'),('acquisition','bus/acquisition.sqlite3'),('worker','workspaces/worker-jobs.sqlite3')]:
            path=read_path if name=='read' else base/relative
            if not path.is_file():continue
            path=path.resolve()
            entry=dict(database_bytes=path.stat().st_size,wal_bytes=Path(str(path)+'-wal').stat().st_size if Path(str(path)+'-wal').exists() else 0)
            if name=='read' and Path(str(path)+'.gc.json').is_file():
                entry['gc']=json.loads(Path(str(path)+'.gc.json').read_text())
            try:
                with contextlib.closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True,timeout=2)) as db:
                    deadline=time.monotonic()+3;db.set_progress_handler(lambda:time.monotonic()>deadline,10000)
                    entry['reusable_page_bytes']=db.execute('PRAGMA freelist_count').fetchone()[0]*db.execute('PRAGMA page_size').fetchone()[0]
                    tables={r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                    if name=='read':
                        entry['current_objects']=dict(db.execute('SELECT kind,count(*) FROM object_current GROUP BY kind'))
                        entry['checkpoints']=list(db.execute('SELECT * FROM checkpoints'))
                        entry['gaps']=db.execute('SELECT count(*) FROM gaps').fetchone()[0]
                        entry['short_history_rows']=db.execute('SELECT count(*) FROM object_history').fetchone()[0]
                        entry['generation']=db.execute('SELECT id FROM generation').fetchone()[0]
                    elif 'v2_source_state' in tables:
                        entry['state']=list(db.execute('SELECT * FROM v2_source_state'))
                        entry['consumers']=list(db.execute('SELECT * FROM v2_source_consumers'))
                        entry['legacy_pins']=list(db.execute('SELECT * FROM v2_source_pins'))
                        if 'v2_source_exception_pins' in tables:entry['exception_pins']=list(db.execute('SELECT consumer,count(*) FROM v2_source_exception_pins GROUP BY consumer'))
                        if 'v2_transport_gc_state' in tables:entry['transport_exit']=list(db.execute('SELECT * FROM v2_transport_gc_state'))
                        if 'v2_native_ref_scan' in tables:entry['native_refs_pending']=list(db.execute('SELECT owner,cursor FROM v2_native_ref_scan WHERE done=0'))
                    if name=='acquisition':
                        entry['retention']=db.execute("SELECT value FROM meta WHERE key='retention'").fetchone()
                    if name=='worker':
                        entry['retention']=list(db.execute("SELECT key,value FROM metadata WHERE key IN ('resource_retention','session_retention','session_retention_deferred','workspace_exit_cursor')"))
                    db.set_progress_handler(None,0)
            except (OSError,sqlite3.Error) as exc:entry['error']=str(exc)[:200]
            result[name]=entry
        for name,relative in [('event','runtime/runtime_artifacts/last-resource-exit.json')]:
            path=base/relative
            if path.is_file():
                value=json.loads(path.read_text());result[name]=dict(at=value.get('at'),retired=len(value.get('retired',[])),compacted=len(value.get('compacted',[])),skipped=value.get('skipped',[]))
    return result


def protected_images(state, images, containers, *, now=None):
    now = now or time.time(); index = image_index(images)
    protected = {c['Image'] for c in containers}
    protected.update(state.get('repair_images',[]))
    for component in state.get('components',{}).values():
        # An old but still sole valid rollback never expires by calendar alone.
        for key in ('current','previous'):
            if component.get(key):
                protected.add(index.get(component[key]['image'],component[key]['image']))
                protected.update(component[key].get('references',[]))
    for deps in state.get('dependencies',{}).values():
        protected.add(index.get(deps['image'],deps['image']))
    for hold in state.get('holds',[]):
        if hold.get('component') and hold.get('release_image') not in {v.get('image') for k,v in state.get('components',{}).get(hold['component'],{}).items() if k in ('current','previous')}:
            continue
        if hold.get('until') is None or hold['until'] > now:
            protected.add(index.get(hold['image'],hold['image']))
    for candidate in state.get('candidates',[]):
        if candidate['expires'] > now:
            protected.add(index.get(candidate['image'],candidate['image']))
    # Guardian/template images can be dormant. Resolve actual live environment,
    # including structured templates, without persisting or printing its values.
    for container in containers:
        protected.update(template_references(container,images))
    for configured in state.get('configured_images',[]):
        if configured in index: protected.add(index[configured])
    return protected


def promote(state, component, image, *, commit, schema=None, at=None):
    at = at or time.time(); entry = state.setdefault('components',{}).setdefault(component,{})
    current = entry.get('current')
    if current and current['image'] == image:
        return
    if current:
        entry['previous'] = current
    entry['current'] = dict(image=image,commit=commit,accepted_at=at,schema=schema)
    state['candidates'] = [c for c in state.get('candidates',[]) if c['image'] != image]


def reclamation_pressure():
    import re
    result={}
    for name in ('cpu','io','memory'):
        try:
            value=re.search(r'avg60=([\d.]+)',Path('/proc/pressure',name).read_text())
            if value:result[name]=float(value[1])
        except OSError:pass
    return result


def reconcile(root, state):
    if state.get('format') != 'doxagent.component-releases.1' or not state.get('components'):
        raise ValueError('bootstrap the audited component rollback inventory before retirement')
    pressure=reclamation_pressure()
    # The hourly host owner already runs at low CPU/IO priority. Sustained CPU
    # pressure must not permanently suppress retirement or capacity receipts.
    images, containers = inspect_images(), inspect_containers()
    record_live_references(state,images,containers)
    record_repair_references(state,containers)
    before = shutil.disk_usage('/').free
    report = dict(at=time.time(),available_before=before,retired=[],errors=[],pressure=pressure)
    processes=run(['ps','-eo','args'])
    import re
    if any(re.match(r'^(?:\S*/)?docker\s+(?:build\s|buildx\s+build\s)',p.strip()) for p in processes.splitlines()):
        state['cleanup_pending']=True;atomic(root/'state.json',state)
        return {**report,'deferred':'active host build'}
    # Re-resolve Compose on every pass. Failure is recorded; live container and
    # persisted component references still remain protected during a retry.
    for command in state.get('compose_commands',[]):
        try:
            configuration = json.loads(run([*command,'config','--format','json']))
            state['configured_images'] = sorted({s['image'] for s in configuration['services'].values() if s.get('image')})
        except subprocess.CalledProcessError as exc:
            report['errors'].append('compose reference refresh failed: '+str(exc.returncode))
            state['cleanup_pending'] = True; atomic(root/'state.json',state)
            return report
    protected = protected_images(state,images,containers)
    for image in images:
        tags = image.get('RepoTags') or []
        owned = [t for t in tags if t.split(':',1)[0].startswith('doxagent-') or
                 (t.split(':',1)[0]=='doxagent' and t.partition(':')[2].startswith(('o2-auto-','storage-')))]
        known=image['Id'] in state.get('owned_images',[])
        if image['Id'] in protected or not owned and not (known and not tags):
            continue
        # Another owner (for example Guardian) may have just built its next
        # agent. Bootstrap explicitly takes over older known inventory; new
        # unregistered candidates get the same finite 48h failure window.
        if image['Id'] not in state.get('owned_images',[]) and image.get('Created'):
            created=datetime.fromisoformat(image['Created'].replace('Z','+00:00')).timestamp()
            if time.time()-created < 48*3600:continue
        for tag in owned or [image['Id']]:
            try:
                subprocess.run(['docker','image','rm',tag],check=True,capture_output=True,text=True)
                report['retired'].append(dict(tag=tag,image=image['Id']))
            except subprocess.CalledProcessError as exc:
                report['errors'].append(dict(tag=tag,error=exc.stderr.strip()))
    # The release lock prevents our own builds racing this GC. Docker itself
    # protects other active builders' records and all shared image layers.
    try:
        subprocess.run(['docker','builder','prune','--force','--all','--filter','until=48h',
                        '--max-used-space','6GB','--reserved-space','0'],check=True,capture_output=True,text=True)
        # Low space may require reclaimable younger records as well.
        if shutil.disk_usage('/').free < 20*1024**3:
            subprocess.run(['docker','builder','prune','--force','--all','--max-used-space','6GB',
                            '--reserved-space','0','--min-free-space','20GB'],
                           check=True,capture_output=True,text=True)
    except subprocess.CalledProcessError as exc:
        report['errors'].append(dict(stage='build-cache',error=exc.stderr.strip()))
    staging=root/'staging'
    if staging.exists():
        for path in staging.iterdir():
            if path.is_dir() and not path.is_symlink() and re.fullmatch('[0-9a-f]{12}-.+',path.name) and time.time()-path.stat().st_mtime>48*3600:
                shutil.rmtree(path)
    try:capacity_snapshot(root,containers)
    except (OSError,ValueError,subprocess.SubprocessError) as exc:report['capacity_error']=str(exc)[:250]
    report['available_after'] = shutil.disk_usage('/').free
    state['cleanup_pending'] = bool(report['errors']); state['last_reconcile'] = report
    atomic(root/'state.json',state); atomic(root/'last-reconcile.json',report)
    return report


def guarded_build(args, *, cwd):
    import signal
    if shutil.disk_usage('/').free < 512*1024**2:
        raise OSError('build has less than 512 MiB writable reserve')
    process=subprocess.Popen(args,cwd=cwd,start_new_session=True)
    try:
        while process.poll() is None:
            if shutil.disk_usage('/').free < 512*1024**2:
                os.killpg(process.pid,signal.SIGTERM)
                process.wait(timeout=30)
                raise OSError('build cancelled before consuming the production write reserve')
            time.sleep(.5)
        if process.returncode:raise subprocess.CalledProcessError(process.returncode,args)
    except BaseException:
        if process.poll() is None:
            os.killpg(process.pid,signal.SIGTERM);process.wait(timeout=30)
        raise


def verify_dependency_image(tag, kind, manifests):
    info=json.loads(run(['docker','image','inspect',tag]))[0]
    labels=info.get('Config',{}).get('Labels') or {}
    if labels.get('doxagent.role')!='dependencies' or labels.get('doxagent.owner')!='doxagent':
        return False
    if shutil.disk_usage('/').free < info.get('Size',0)+512*1024**2:
        raise OSError('recovering dependency image needs space for its first runtime unpack')
    code=("import hashlib,importlib.metadata as m,json,pathlib,subprocess,tomllib;"
          "root=pathlib.Path('/app');assert not (root/'src/doxagent').exists();"
          "pin=next(d.split('==')[1] for d in tomllib.loads((root/'pyproject.toml').read_text())['project']['dependencies'] if d.startswith('openai-codex=='));"
          "assert m.version('openai-codex')==pin;"
          "assert m.version('openai-codex-cli-bin')==pin;"
          "assert m.version('playwright')=='1.63.0';"
          "assert m.version('protobuf')=='7.36.2';assert m.version('ibapi')=='1053.1';"
          "print(json.dumps({n:hashlib.sha256((root/n).read_bytes()).hexdigest() "
          "for n in ('pyproject.toml','uv.lock')}))")
    observed=json.loads(run(['docker','run','--rm','--network','none','--entrypoint','python',tag,'-c',code]))
    return observed=={k:manifests[k] for k in ('pyproject.toml','uv.lock')}


def native_sdk_version(context, native):
    import tomllib
    dependencies=tomllib.loads((context/'pyproject.toml').read_text())['project']['dependencies']
    sdk=next(d.split('==')[1] for d in dependencies if d.startswith('openai-codex=='))
    version=native.get('upstream_version','0.159.3')
    if version!=sdk:
        raise ValueError('Native artifact version does not match the pinned Codex SDK')
    return version


def build(repo, commit, root, kinds, *, sdk='doxagent-ibapi:1053.01-900d44ca',
          chrome='doxagent-chrome:approved-cc38be0a', resume_dependencies=False, reuse_dependencies=False):
    commit = run(['git','-C',str(repo),'rev-parse',commit+'^{commit}'])
    state = json.loads((root/'state.json').read_text()) if (root/'state.json').exists() else {}
    receipt = dict(commit=commit,images={},dependencies={},started=time.time())
    allowed = ['Dockerfile.v2','.dockerignore','deploy','src','prompts','pyproject.toml',
               'uv.lock','README.md','dev_plan/workflow_v2/api_contract',
               'scripts/ops/migrate_source_access_scopes.py','scripts/ops/compile_w3_imports.py','frontend/v2']
    probe='scripts/ops/message_bus_lean_acceptance.py'
    if subprocess.run(['git','-C',str(repo),'cat-file','-e',commit+':'+probe],
                      stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL).returncode==0:
        allowed.append(probe)
    staging_root=root/'staging';staging_root.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=commit[:12]+'-',dir=staging_root) as temporary:
        context=Path(temporary)
        archive=subprocess.Popen(['git','-C',str(repo),'archive',commit,*allowed],stdout=subprocess.PIPE)
        try:
            subprocess.run(['tar','-xf','-','-C',str(context)],stdin=archive.stdout,check=True)
        finally:
            archive.stdout.close()
        if archive.wait()!=0:raise ValueError('committed build context unavailable')
        # The optional native runtime is built separately and never committed.
        # Carry only verified runtime files into the immutable source context.
        runtime=repo/'deploy/codex-runtime'
        if 'backend' in kinds and (runtime/'manifest.json').is_file():
            native=json.loads((runtime/'manifest.json').read_text())
            version=native_sdk_version(context,native)
            patch=context/f'deploy/codex-patches/w3-time-awareness-{version}.patch'
            if hashlib.sha256(patch.read_bytes()).hexdigest()!=native['patch_sha256']:
                raise ValueError('native runtime patch does not match selected commit')
            if native.get('storage_log_patch_sha256'):
                storage_patch=context/f'deploy/codex-patches/storage-log-policy-{version}.patch'
                if hashlib.sha256(storage_patch.read_bytes()).hexdigest()!=native['storage_log_patch_sha256']:
                    raise ValueError('native diagnostic policy does not match selected commit')
            expected={'codex':native['binary_sha256'],
                      'codex-code-mode-host':native['companions']['codex-code-mode-host']['sha256']}
            for name,sha in expected.items():
                with (runtime/name).open('rb') as stream:
                    if hashlib.file_digest(stream,'sha256').hexdigest()!=sha:
                        raise ValueError('native runtime hash mismatch: '+name)
                shutil.copy2(runtime/name,context/'deploy/codex-runtime'/name)
            for name in ('manifest.json','LICENSE.codex'):
                shutil.copy2(runtime/name,context/'deploy/codex-runtime'/name)
            receipt['native_runtime']=native
        # Guardian's existing source-identity contract hashes the full committed
        # archive, independently of the smaller application build context.
        archive=subprocess.Popen(['git','-C',str(repo),'archive','--format=tar',commit],stdout=subprocess.PIPE)
        try:source_sha=hashlib.file_digest(archive.stdout,'sha256').hexdigest()
        finally:archive.stdout.close()
        if archive.wait():raise ValueError('committed source identity unavailable')
        index=image_index(inspect_images())
        if sdk not in index or chrome not in index:raise ValueError('approved SDK/Chrome baseline unavailable')
        dependency_inputs={n:hashlib.sha256((context/n).read_bytes()).hexdigest() for n in ('pyproject.toml','uv.lock')}
        catalog_hash=hashlib.sha256()
        for path in sorted((context/'src/cdecr/catalogs').rglob('*')):
            if path.is_file():
                catalog_hash.update(path.relative_to(context/'src').as_posix().encode())
                catalog_hash.update(hashlib.file_digest(path.open('rb'),'sha256').digest())
        dependency_inputs['cdecr_catalogs']=catalog_hash.hexdigest()
        required=set()
        if 'backend' in kinds:required.add('backend')
        if set(kinds)&{'site','supervisor'}:required.update(('backend','site'))
        if 'supervisor' in kinds:required.add('supervisor')
        if set(kinds)&{'guardian','repair-agent'}:required.add('backend')
        required.update(set(kinds)&{'guardian','repair-agent'})
        dependencies={}
        import re
        base_tag=re.search(r'^ARG PYTHON_BASE_IMAGE=(.+)$',(context/'Dockerfile.v2').read_text(),re.M)[1].strip()
        base_pin=state.get('base_pins',{}).get(base_tag)
        if not base_pin and str(state.get('python_base_reference','')).startswith(base_tag+'@'):base_pin=state['python_base_reference']
        if not base_pin:
            import re
            metadata=run(['docker','buildx','imagetools','inspect',base_tag])
            match=re.search(r'^Digest:\s+(sha256:[0-9a-f]{64})',metadata,re.M)
            if not match:raise ValueError('could not resolve Python dependency base digest')
            base_pin=base_tag+'@'+match[1]
            state['python_base_reference']=base_pin
            state.setdefault('base_pins',{})[base_tag]=base_pin
            atomic(root/'state.json',state)
        cli_pin=None
        if 'guardian' in required:
            cli_tag=re.search(r'^ARG DOCKER_CLI_IMAGE=(.+)$',(context/'deploy/Dockerfile.initialization-guardian').read_text(),re.M)[1].strip()
            cli_pin=state.get('base_pins',{}).get(cli_tag)
            if not cli_pin:
                match=re.search(r'^Digest:\s+(sha256:[0-9a-f]{64})',run(['docker','buildx','imagetools','inspect',cli_tag]),re.M)
                if not match:raise ValueError('Docker CLI dependency digest unavailable')
                cli_pin=cli_tag+'@'+match[1];state.setdefault('base_pins',{})[cli_tag]=cli_pin;atomic(root/'state.json',state)
        for kind,dockerfile,target,base in (
            ('backend','Dockerfile.v2','backend-deps',None),
            ('site','deploy/Dockerfile.site-access','site-deps','backend'),
            ('supervisor','deploy/Dockerfile.chrome-supervisor','supervisor-deps','site'),
            ('guardian','deploy/Dockerfile.initialization-guardian','guardian-deps','backend'),
            ('repair-agent','deploy/Dockerfile.initialization-repair-agent','repair-agent-deps','backend'),
        ):
            if kind not in required:continue
            if reuse_dependencies:
                # Explicit baseline rebuild: reuse only recorded source-free dependency
                # stages, never an application/overlay image. The source-release
                # definition aligns the pinned SDK without reinstalling other deps.
                previous=state.get('dependencies',{}).get(kind)
                if not previous:raise ValueError('recorded dependency unavailable: '+kind)
                info=json.loads(run(['docker','image','inspect',previous['image']]))[0]
                labels=info['Config'].get('Labels') or {}
                if labels.get('doxagent.role')!='dependencies' or labels.get('doxagent.owner')!='doxagent':
                    raise ValueError('baseline rebuild requires source-free dependencies')
                check="from pathlib import Path; assert not Path('/app/src/doxagent').exists()"
                subprocess.run(['docker','run','--rm','--network','none','--entrypoint','python',info['Id'],'-c',check],check=True)
                dependencies[kind]=dict(previous,layers=info['RootFS']['Layers'])
                continue
            text=(context/dockerfile).read_text()
            # Everything before the app-stage boundary is a stable dependency.
            boundary={'backend':'FROM backend-deps AS backend','site':'FROM site-deps AS site',
                      'supervisor':'FROM supervisor-deps AS supervisor','guardian':'FROM guardian-deps AS guardian',
                      'repair-agent':'FROM repair-agent-deps AS repair-agent'}[kind]
            if boundary+'\n' not in text:raise ValueError('commit does not declare stable dependency stages: '+dockerfile)
            inputs=dict(manifests=dependency_inputs,dockerfile=text.split(boundary+'\n',1)[0],
                        python_base=base_pin,base=dependencies.get(base))
            if kind=='backend':inputs['sdk']=index[sdk]
            if kind=='supervisor':inputs['chrome']=index[chrome]
            if kind=='guardian':inputs['docker_cli']=cli_pin
            key=hashlib.sha256(json.dumps(inputs,sort_keys=True).encode()).hexdigest()[:20]
            tag='doxagent-deps:'+kind+'-'+key
            args=['docker','build','-f',dockerfile,'--target',target,'-t',tag,
                  '--label','doxagent.owner=doxagent','--label','doxagent.role=dependencies']
            if base:args+=['--build-arg',('DOXAGENT_BASE_IMAGE=' if kind in {'guardian','repair-agent'} else 'BASE_IMAGE=')+dependencies[base]['tag']]
            if kind=='backend':args+=['--build-arg','IBKR_SDK_SOURCE_IMAGE='+sdk]
            if kind=='supervisor':args+=['--build-arg','CHROME_RUNTIME_IMAGE='+chrome]
            if kind=='backend':args+=['--build-arg','PYTHON_BASE_IMAGE='+base_pin]
            if kind=='guardian':args+=['--build-arg','DOCKER_CLI_IMAGE='+cli_pin]
            previous=state.get('dependencies',{}).get(kind)
            known=image_index(inspect_images())
            recorded=previous and previous.get('key')==key and known.get(tag)==previous['image']
            recovered=not recorded and tag in known and verify_dependency_image(tag,kind,dependency_inputs)
            if not recorded and not recovered:
                if shutil.disk_usage('/').free<10*1024**3 and not resume_dependencies:
                    raise OSError('less than 10 GiB available; defer a fresh large dependency build')
                minimum=(1 if resume_dependencies else 8)*1024**3
                if kind=='backend' and shutil.disk_usage('/').free < minimum:
                    raise OSError('insufficient dependency staging space; fresh build needs 8 GiB, explicit cached resume needs 1 GiB')
                guarded_build([*args,'.'],cwd=context)
            image=json.loads(run(['docker','image','inspect',tag]))[0]
            dependencies[kind]=dict(image=image['Id'],tag=tag,layers=image['RootFS']['Layers'],key=key)
            subprocess.run(['docker','tag',image['Id'],'doxagent-deps:'+kind],check=True)
            state.setdefault('dependencies',{})[kind]=dependencies[kind]
            atomic(root/'state.json',state)
        receipt['dependencies']=dependencies
        state.setdefault('dependencies',{}).update(dependencies)
        atomic(root/'state.json',state)
        # Source files come only from the selected commit. Move stable catalogs
        # out of the app COPY so a Python edit does not add another 185 MiB layer.
        catalog=context/'src/cdecr/catalogs'
        catalog.rename(context/'catalog-input')
        for kind in kinds:
            tag=REPOSITORIES[kind]+':storage-'+commit[:12]
            if kind=='web':
                args=['docker','build','-f','frontend/v2/Dockerfile','-t',tag,
                      '--build-arg','DOXAGENT_BUILD_COMMIT='+commit,'.']
            else:
                args=['docker','build','-f','deploy/Dockerfile.source-release','--target',kind,
                      '-t',tag,'--build-arg','DOXAGENT_BUILD_COMMIT='+commit,
                      '--build-arg','DOXAGENT_SOURCE_SHA256='+source_sha]
                for dep,arg in (('backend','BACKEND_BASE'),('site','SITE_BASE'),('supervisor','SUPERVISOR_BASE'),('guardian','GUARDIAN_BASE'),('repair-agent','REPAIR_AGENT_BASE')):
                    selected=dependencies.get(dep) or state['dependencies'].get(dep) or dependencies['backend']
                    args+=['--build-arg',arg+'='+selected['tag']]
                args+=['.']
            guarded_build(args,cwd=context)
            image=json.loads(run(['docker','image','inspect',tag]))[0]
            deps=dependencies.get(kind)
            if deps and image['RootFS']['Layers'][:len(deps['layers'])] != deps['layers']:
                raise ValueError('application did not inherit the exact stable dependency layers')
            receipt['images'][kind]=dict(tag=tag,image=image['Id'],layers=image['RootFS']['Layers'])
            if image['Id'] not in state.setdefault('owned_images',[]):state['owned_images'].append(image['Id'])
            state.setdefault('candidates',[]).append(dict(image=image['Id'],expires=time.time()+48*3600))
            atomic(root/'state.json',state)
            atomic(root/(commit+'.build.json'),receipt)
    receipt.update(finished=time.time(),source_archive_sha256=source_sha)
    atomic(root/(commit+'.build.json'),receipt)
    return receipt


def stop_idle_scheduler(container='doxagent-v2-v2-scheduler-1', *, seconds=30,
                        call=subprocess.check_output, clock=time.monotonic, sleep=time.sleep):
    def inspect():
        return json.loads(call(['docker', 'inspect', container], text=True))[0]

    original = inspect()
    if not original['State']['Running']:
        return {'already_stopped': True}
    # No signal is sent to an unsupported image: SIGUSR1 defaults to termination.
    call(['docker', 'exec', original['Id'], 'python', '-c',
          'from doxagent.runtime_scheduler.v2 import V2Scheduler; '
          'assert hasattr(V2Scheduler,"stop_if_idle"),"legacy Scheduler requires reviewed drain"'], text=True)
    policy = original.get('HostConfig', {}).get('RestartPolicy', {})
    name = policy.get('Name') or 'no'
    restart = name + (':' + str(policy['MaximumRetryCount']) if name == 'on-failure' and policy.get('MaximumRetryCount') else '')
    receipt = dict(container=original['Id'], restart_policy=restart,
                   requested_at=datetime.now().astimezone().isoformat())
    # A cooperative normal exit must not immediately restart under unless-stopped.
    # Restore policy on a busy/error exit; a successful cutover owns its restoration.
    call(['docker', 'update', '--restart=no', original['Id']], text=True)
    try:
        deadline = clock() + seconds
        while clock() < deadline:
            current = inspect()
            if current['Id'] != original['Id']:
                raise RuntimeError('Scheduler changed during release; review current owner')
            if not current['State']['Running']:
                return dict(receipt, stopped_at=datetime.now().astimezone().isoformat())
            try:
                call(['docker', 'kill', '--signal=USR1', original['Id']], text=True)
            except subprocess.CalledProcessError:
                # The preceding cooperative request may finish between inspect
                # and signal. Accept only that same owner's completed exit.
                current = inspect()
                if current['Id'] == original['Id'] and not current['State']['Running']:
                    return dict(receipt, stopped_at=datetime.now().astimezone().isoformat())
                raise
            sleep(min(1, max(0, deadline-clock())))
        current = inspect()
        if current['Id'] != original['Id']:
            raise RuntimeError('Scheduler changed during release; review current owner')
        if not current['State']['Running']:
            return dict(receipt, stopped_at=datetime.now().astimezone().isoformat())
        raise RuntimeError('Scheduler remains busy; keep serving and retry release, no forced stop')
    except BaseException:
        # Also cancels a late cooperative acceptance after the timeout. Start is
        # idempotent for a running owner; never start a different container ID.
        resume_scheduler(receipt, call=call)
        raise


def resume_scheduler(receipt, *, call=subprocess.check_output):
    if not receipt or receipt.get('already_stopped'):
        return
    identity = receipt['container']
    call(['docker', 'start', identity], text=True)
    call(['docker', 'update', '--restart='+receipt['restart_policy'], identity], text=True)



def stop_worker_for_release(*, call=subprocess.check_output, stop_worker=None, stop_scheduler=None):
    """Keep ingestion alive until Worker and Scheduler can actually cut over.

    A raced non-W3 Job aborts the cutover and restores the old Scheduler. Never
    hold the Worker writer while asking a busy Scheduler to finish its round.
    """
    worker = json.loads(call(['docker', 'inspect', 'doxagent-v2-codex-worker-1'], text=True))[0]
    if not worker['State']['Running']:
        return None
    data = next((Path(m['Source']) for m in worker['Mounts'] if m['Destination'] == '/data'), None)
    if data is None:
        raise RuntimeError('Worker data mount unavailable; keep serving')
    jobs = data / 'workspaces/worker-jobs.sqlite3'
    with contextlib.closing(sqlite3.connect(jobs.resolve().as_uri()+'?mode=ro', uri=True, timeout=.2)) as db:
        if db.execute("SELECT 1 FROM jobs WHERE status IN ('queued','running') LIMIT 1").fetchone():
            raise RuntimeError('Worker has accepted Jobs; keep serving and retry release')
    scheduler = json.loads(call(['docker', 'inspect', 'doxagent-v2-v2-scheduler-1'], text=True))[0]
    receipt = (stop_scheduler or stop_idle_scheduler)(call=call) if scheduler['State']['Running'] else None
    try:
        if stop_worker is None:
            stop_worker = stop_idle_worker
        stop_worker(jobs, data/'runtime/runtime.sqlite3', worker['Id'])
    except BaseException:
        resume_scheduler(receipt, call=call)
        raise
    return receipt


def stop_idle_worker(database, runtime_database, worker_id):
    # Existing Worker queued/running writer fence, held only during idle stop.
    with contextlib.closing(sqlite3.connect(database, timeout=.2, isolation_level=None)) as db:
        try:
            db.execute('BEGIN IMMEDIATE')
            if db.execute("SELECT 1 FROM jobs WHERE status IN ('queued','running') LIMIT 1").fetchone():
                raise ValueError('Worker has accepted work; keep serving')
            subprocess.run(['docker','stop','-t','15',worker_id], check=True, timeout=30)
        finally:
            db.rollback()


def guard_lean_backend_image(component, image):
    """Release-only check: irreversible data handoff forbids legacy binaries."""
    roles = {'v2-message-collector','v2-message-bus','v2-content-enrichment',
             'v2-scheduler','v2-api','v2-projector','v2-initialization','v2-control',
             'v2-site-access','v2-chrome-supervisor','v2-transport-maintenance'}
    if component not in roles:
        return
    containers = inspect_containers()
    container = next((c for c in containers if c.get('Name') == '/doxagent-v2-'+component+'-1'), None)
    if not container:
        return
    site = component in {'v2-site-access','v2-chrome-supervisor'}
    destination = '/site-data' if site else '/data'
    mount = next((Path(m['Source']) for m in container.get('Mounts', []) if m.get('Destination') == destination), None)
    if mount is None:
        return
    required = []
    registry = mount / 'registry/site_strategy.sqlite3'
    if site and registry.is_file():
        with contextlib.closing(sqlite3.connect(registry.resolve().as_uri()+'?mode=ro',uri=True,timeout=.2)) as db:
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='owned_temporary_deadline'").fetchone():
                if component == 'v2-site-access':
                    required.append("from doxagent.site_strategy.governance_models import OwnedBrowserTarget; assert 'temporary_deadline_at' in OwnedBrowserTarget.model_fields")
                else:
                    required.append("import inspect; from doxagent.site_strategy.chrome_supervisor import ChromeSupervisor; assert {'force','expected_instance_id'} <= inspect.signature(ChromeSupervisor.stop).parameters.keys()")
    acquisition = mount / 'bus/acquisition.sqlite3'
    if acquisition.is_file():
        with contextlib.closing(sqlite3.connect(acquisition.resolve().as_uri()+'?mode=ro',uri=True,timeout=.2)) as db:
            table = db.execute("SELECT 1 FROM sqlite_master WHERE name='meta'").fetchone()
            row = db.execute("SELECT value FROM meta WHERE key='schema'").fetchone() if table else None
            if row and json.loads(row[0]).get('version') == 3:
                required.append("from doxagent.message_bus_v2.collection_plane.store import consumer_store; from doxagent.message_bus_v2.collection_plane.lean_store import AcquisitionStore; assert AcquisitionStore.schema_version == 3")
    bus = mount / 'bus/bus.sqlite3'
    if bus.is_file():
        with contextlib.closing(sqlite3.connect(bus.resolve().as_uri()+'?mode=ro',uri=True,timeout=.2)) as db:
            table = db.execute("SELECT 1 FROM sqlite_master WHERE name='live_migrations'").fetchone()
            if table and db.execute("SELECT 1 FROM live_migrations WHERE name='compact-targets-active'").fetchone():
                required.append("from doxagent.message_bus_v2.dispatch_store import DispatchStore; from doxagent.content_enrichment.schema import EnrichmentJob; assert 'first_task_at' in EnrichmentJob.model_fields")
    runtime = mount / 'runtime/runtime.sqlite3'
    if component in {'v2-scheduler','v2-initialization','v2-transport-maintenance'} and runtime.is_file():
        with contextlib.closing(sqlite3.connect(runtime.resolve().as_uri()+'?mode=ro',uri=True,timeout=.2)) as db:
            columns={row[1] for row in db.execute('PRAGMA table_info(runtime_v2_candidates)')}
        if 'o2_disposition' in columns:
            required.append("from doxagent.event_library.repository import EVENT_LIBRARY_SCHEMA_VERSION; from doxagent.event_library.contracts import DeltaResolution,DeltaItem; assert EVENT_LIBRARY_SCHEMA_VERSION>=6 and 'KEEP_PENDING' not in DeltaResolution.__members__ and 'attempt_no' in DeltaItem.model_fields")
    if required:
        subprocess.run(['docker','run','--rm','--network','none','--entrypoint','python',image,'-c','; '.join(required)],check=True)


def guard_w3_native_image(component, image):
    """Release-only capability/integrity check, before stopping a live owner."""
    if component not in {'codex-worker', 'v2-scheduler'}:
        return
    check = ('import hashlib,json,pathlib,importlib.metadata as m;'
             'from doxagent.codex_worker.w3_harness import require_native;'
             'r=pathlib.Path("/opt/doxagent/codex-runtime");require_native(r/"codex");'
             'v=json.loads((r/"manifest.json").read_text());'
             'assert v["upstream_version"]==m.version("openai-codex")==m.version("openai-codex-cli-bin");'
             'assert hashlib.sha256((r/"codex").read_bytes()).hexdigest()==v["binary_sha256"];'
             'assert hashlib.sha256((r/"codex-code-mode-host").read_bytes()).hexdigest()=='
             'v["companions"]["codex-code-mode-host"]["sha256"]')
    run(['docker', 'run', '--rm', '--network', 'none', '--entrypoint', 'python', image, '-c', check])


def deploy(root, state, manifest):
    """Manifest supplies the actual Compose command, per-service candidate and checks."""
    base_command=manifest['compose_command'];commit=manifest['commit']
    if base_command[:2] != ['docker','compose']:raise ValueError('deploy requires Docker Compose')
    override=root/'compose.current.json'
    configuration=json.loads(override.read_text()) if override.exists() else {'services':{}}
    command=[*base_command,'-f',str(override)]
    state['compose_commands']=[command]
    state['compose_base_command']=base_command
    # Keep the consumer alive through unrelated role replacements/health checks.
    order = {'codex-worker': 1, 'v2-scheduler': 2}
    components = sorted(manifest['components'].items(), key=lambda pair: order.get(pair[0], 0))
    scheduler_stopped = None
    try:
        for component, candidate in components:
            identity=run(['docker','image','inspect','--format','{{.Id}}',candidate['image']])
            guard_lean_backend_image(component, identity)
            guard_w3_native_image(component, identity)
            state.setdefault('candidates',[]).append(dict(image=identity,expires=time.time()+48*3600))
            atomic(root/'state.json',state)
            previous=configuration['services'].get(component)
            if previous is None:
                old=state.get('components',{}).get(component,{}).get('current')
                previous={'image':old['image']} if old else None
            new={k:v for k,v in candidate.items() if k in ('environment','command','entrypoint','mem_limit','memswap_limit')}
            new['image']=identity
            if component == 'codex-worker' and previous != new:
                scheduler_stopped = stop_worker_for_release()
            if component == 'v2-scheduler' and previous != new:
                receipt = stop_idle_scheduler()
                if not receipt.get('already_stopped'):
                    scheduler_stopped = receipt
                atomic(root/(commit+'.scheduler-cutover.json'), receipt)
            configuration['services'][component]=new
            atomic(override,configuration)
            try:
                if component=='v2-message-collector' and previous!=new:
                    # Acquisition-only index migration. Bus/BODY/Runtime keep
                    # serving; never put its table scan into collector startup.
                    subprocess.run([*command,'stop',component],check=True)
                    migration=("import sqlite3;from doxagent.settings import DoxAgentSettings;"
                        "from doxagent.message_bus_v2.collection_plane.store import path_for;"
                        "p=path_for(DoxAgentSettings().message_bus_v2_sqlite_path);"
                        "d=sqlite3.connect(p,timeout=1);"
                        "d.execute(\"CREATE INDEX IF NOT EXISTS cycles_success_exit ON cycles(dispatch_at,run_id) WHERE status='CAPTURED'\") "
                        "if d.execute(\"SELECT 1 FROM sqlite_master WHERE name='cycles'\").fetchone() else None;"
                        "d.commit();d.close();print('Acquisition expiry schema checked')")
                    subprocess.run([*command,'run','--rm','--no-deps','--entrypoint','python',component,'-c',migration],check=True)
                if component in {'v2-api','v2-projector','v2-maintenance'}:
                    # Production CLI skips startup mutation; install compatible DDL before readers.
                    migration = (
                        "import os;from doxagent.v2_read.repository import ReadStore;"
                        "s=ReadStore(os.environ['DOXAGENT_V2_READ_SQLITE_PATH']);"
                        "s.migrate();print('Read schema ready:',s.path)"
                    )
                    subprocess.run([*command,'run','--rm','--no-deps','--entrypoint','python',component,'-c',migration],check=True)
                subprocess.run([*command,'up','-d','--no-deps','--no-build',component],check=True)
                started=time.monotonic();deadline=started+candidate.get('health_seconds',90)
                while True:
                    container=run([*command,'ps','-q',component])
                    if container:
                        info=json.loads(run(['docker','inspect',container]))[0]
                        if info['Image'] != identity:raise ValueError('Compose selected a different image')
                        health=info['State'].get('Health',{}).get('Status')
                        if info['State']['Running'] and (health=='healthy' or health is None and time.monotonic()-started>=5):break
                    if time.monotonic()>deadline:raise TimeoutError('candidate health failed: '+component)
                    time.sleep(2)
                for check in candidate.get('checks',[]):subprocess.run(check,check=True)
            except BaseException:
                if previous is not None:
                    guard_lean_backend_image(component, previous['image'])
                    configuration['services'][component]=previous;atomic(override,configuration)
                    subprocess.run([*command,'up','-d','--no-deps','--no-build',component],check=True)
                    if component == 'v2-scheduler' and previous != new:
                        scheduler_stopped = None  # Compose restored the previous role/policy under a new ID.
                if scheduler_stopped:
                    resume_scheduler(scheduler_stopped)
                    scheduler_stopped = None
                state['cleanup_pending']=True;atomic(root/'state.json',state)
                raise
            if scheduler_stopped and component == 'v2-scheduler':
                if previous == new:
                    resume_scheduler(scheduler_stopped)
                scheduler_stopped = None  # Healthy replacement owns its Compose restart policy.
            promote(state,component,identity,commit=commit,schema=candidate.get('schema'))
            record_live_references(state,inspect_images(),inspect_containers())
            state['components'][component]['current']['compose']=new
            if scheduler_stopped and (component == 'v2-scheduler' or 'v2-scheduler' not in manifest['components']):
                if component != 'v2-scheduler':
                    resume_scheduler(scheduler_stopped)
                scheduler_stopped = None
            # This write is the recovery boundary: a crash before cleanup retains
            # both accepted versions and the timer can complete retirement later.
            atomic(root/'state.json',state)
    finally:
        if scheduler_stopped:
            resume_scheduler(scheduler_stopped)
    return reconcile(root,state)


def prepare_inputs(root, state):
    """Reduce approved donors to their exact consumed trees, preserving bytes/modes."""
    import tarfile
    receipt=[]
    inputs=(('ibapi','doxagent-ibapi:1053.01-900d44ca',
             ['/app/.venv/lib/python3.11/site-packages/ibapi','/app/.venv/lib/python3.11/site-packages/ibapi-1053.1.dist-info']),
            ('chrome','doxagent-chrome:approved-cc38be0a',['/opt/google/chrome']))
    def manifest(container,path):
        process=subprocess.Popen(['docker','cp',container+':'+path,'-'],stdout=subprocess.PIPE)
        rows=[]
        try:
            with tarfile.open(fileobj=process.stdout,mode='r|') as archive:
                for member in archive:
                    digest=None
                    if member.isfile():
                        with archive.extractfile(member) as stream:digest=hashlib.file_digest(stream,'sha256').hexdigest()
                    rows.append((member.name,member.type.decode(),member.mode,member.linkname,digest))
        finally:process.stdout.close()
        if process.wait():raise ValueError('approved donor content could not be read')
        return sorted(rows)
    for name,tag,paths in inputs:
        old=json.loads(run(['docker','image','inspect',tag]))[0]
        if (old['Config'].get('Labels') or {}).get('doxagent.role')=='approved-input':continue
        candidate='doxagent-approved-inputs:'+name+'-'+old['Id'][7:19]
        recipe='FROM '+tag+' AS donor\nFROM scratch\n'+''.join('COPY --from=donor '+p+' '+p+'\n' for p in paths)
        with tempfile.TemporaryDirectory(prefix='approved-input-',dir=root) as temporary:
            context=Path(temporary);(context/'Dockerfile').write_text(recipe)
            guarded_build(['docker','build','-t',candidate,'--label','doxagent.owner=doxagent','--label','doxagent.role=approved-input','.'],cwd=context)
        new=json.loads(run(['docker','image','inspect',candidate]))[0];containers=[]
        try:
            for image in (old['Id'],new['Id']):
                containers.append(run(['docker','create','--label','doxagent.owner=doxagent','--label','doxagent.temporary=true',image,'/unexecuted']))
            proof=[]
            for path in paths:
                original=manifest(containers[0],path);selected=manifest(containers[1],path)
                if original!=selected:raise ValueError('minimal approved input differs: '+path)
                proof.append(dict(path=path,entries=len(original),sha256=hashlib.sha256(json.dumps(original).encode()).hexdigest()))
        finally:
            for container in containers:subprocess.run(['docker','rm',container],check=True,capture_output=True)
        item=dict(kind=name,old=old['Id'],image=new['Id'],proof=proof,at=time.time())
        receipt.append(item);atomic(root/('approved-'+name+'.json'),item)
        subprocess.run(['docker','tag',new['Id'],tag],check=True)
        for hold in state.get('holds',[]):
            if hold['image']==old['Id']:hold['image']=new['Id']
        for identity in (old['Id'],new['Id']):
            if identity not in state.setdefault('owned_images',[]):state['owned_images'].append(identity)
        atomic(root/'state.json',state)
    return receipt


def release_components(root, state, repo, commit, components, *, collection_migration=False):
    if not components:raise ValueError('release requires explicit --component selections')
    collection_cutover=('v2-message-collector' in components and 'v2-message-collector' not in state.get('components',{}))
    if collection_migration and not {'v2-message-collector','v2-message-bus','v2-content-enrichment'}.issubset(components):
        raise ValueError('collection schema upgrade requires Collector, Bus and BODY owners')
    if collection_cutover and not {'v2-message-bus','v2-content-enrichment'}.issubset(components):
        raise ValueError('initial collection cutover must include Bus and BODY owners')
    unknown=set(components)-set(state.get('components',{}))
    # This is a permanent Compose role, registered only after its first healthy
    # deployment. All other unknown role names remain errors.
    unknown.discard('v2-message-collector')
    if unknown:raise ValueError('unregistered components: '+','.join(sorted(unknown)))
    kinds={'v2-site-access':'site','v2-chrome-supervisor':'supervisor','v2-web':'web','initialization-guardian':'guardian'}
    selected={c:kinds.get(c,'backend') for c in components}
    build_kinds=set(selected.values())
    if 'guardian' in build_kinds:build_kinds.add('repair-agent')
    built=build(repo,commit,root,sorted(build_kinds))
    state=json.loads((root/'state.json').read_text())
    base=state.get('compose_base_command')
    if not base:
        base=list(state['compose_commands'][0]);override=str(root/'compose.current.json')
        if override in base:
            i=base.index(override)
            if i and base[i-1]=='-f':del base[i-1:i+1]
    manifest=dict(compose_command=base,commit=built['commit'],components={})
    for component,kind in selected.items():
        current=state.get('components',{}).get(component,{}).get('current',{})
        import copy
        candidate={**copy.deepcopy(current.get('compose',{})),'image':built['images'][kind]['image']}
        if 'v2-message-collector' in components:
            candidate.setdefault('environment',{})['DOXAGENT_MESSAGE_BUS_V2_COLLECTION_PLANE_ENABLED']='true'
        if kind=='guardian':candidate.setdefault('environment',{})['DOXAGENT_INITIALIZATION_REPAIR_AGENT_IMAGE']=built['images']['repair-agent']['tag']
        # Compose may retain an old value that shadows the immutable image ENV.
        candidate.setdefault('environment',{})['DOXAGENT_BUILD_COMMIT']=built['commit']
        candidate['environment']['DOXAGENT_SOURCE_SHA256']=built['source_archive_sha256']
        candidate['schema']=current.get('schema');manifest['components'][component]=candidate
    if collection_cutover or collection_migration:
        # Cut over acquisition ownership once. Use the existing formal migration
        # service, never a one-off temporary runtime or an in-container code patch.
        override=root/'compose.current.json'
        configuration=json.loads(override.read_text()) if override.exists() else {'services':{}}
        configuration['services']['v2-migrate']={'image':built['images']['backend']['image'],
            'command':['python','-m','doxagent.message_bus_v2.collection_plane.install'],
            'environment':{'DOXAGENT_MESSAGE_BUS_V2_COLLECTION_PLANE_ENABLED':'true'}}
        atomic(override,configuration)
        command=[*base,'-f',str(override)]
        stop=['v2-message-bus','v2-content-enrichment']
        if not collection_cutover:stop.insert(0,'v2-message-collector')
        stop += [c for c in ('v2-projector','v2-api') if c in components]
        subprocess.run([*command,'stop',*stop],check=True)
        subprocess.run([*command,'up','-d','--no-deps','--no-build','--force-recreate','v2-migrate'],check=True)
        container=run([*command,'ps','-a','-q','v2-migrate'])
        exit_code=run(['docker','wait',container])
        if exit_code.strip()!='0':raise RuntimeError('collection migration failed; acquisition remains stopped, inspect v2-migrate logs')
        manifest['migration']={'container':container,'exit_code':exit_code.strip()}
        # Restore the normal explicit provisioning command for the next release.
        configuration['services']['v2-migrate']={'image':built['images']['backend']['image'],
            'command':['python','-m','doxagent.production_v2','migrate']}
        atomic(override,configuration)
    atomic(root/(built['commit']+'.release.json'),manifest)
    return deploy(root,state,manifest)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command',choices=('build','deploy','release','prepare-inputs','reconcile-resources','bootstrap','storage-status'))
    parser.add_argument('--root',type=Path,default=DEFAULT_ROOT)
    parser.add_argument('--repo',type=Path,default=Path.cwd())
    parser.add_argument('--commit')
    parser.add_argument('--kind',action='append',choices=tuple(REPOSITORIES))
    parser.add_argument('--component',action='append')
    parser.add_argument('--collection-migration',action='store_true',
                        help='explicit bounded collection/lean schema upgrade before replacing the three message owners')
    parser.add_argument('--manifest',type=Path)
    parser.add_argument('--resume-dependencies',action='store_true',
                        help='resume a completed/cancelled dependency build from BuildKit cache; the write reserve still applies')
    parser.add_argument('--reuse-dependencies',action='store_true',
                        help='baseline rebuild from recorded source-free dependency images; align SDK in source-release')
    args=parser.parse_args()
    if args.command=='storage-status':
        path=args.root/'state.json';state=json.loads(path.read_text()) if path.exists() else {}
        print(json.dumps(dict(available_bytes=shutil.disk_usage('/').free,owners=owner_status(inspect_containers()),release=state.get('last_reconcile'),capacity_samples=str(args.root/'capacity')),ensure_ascii=False))
        return  # Atomic state + read-only SQL do not need the deploy writer lock.
    with lock(args.root):
        path=args.root/'state.json'
        state=json.loads(path.read_text()) if path.exists() else {}
        if args.command=='build':
            if not args.commit:parser.error('build requires an exact commit')
            result=build(args.repo,args.commit,args.root,args.kind or ['backend','site','supervisor'],resume_dependencies=args.resume_dependencies,reuse_dependencies=args.reuse_dependencies)
        elif args.command=='release':
            if not args.commit:parser.error('release requires an exact commit')
            result=release_components(args.root,state,args.repo,args.commit,args.component,
                                      collection_migration=args.collection_migration)
        elif args.command=='prepare-inputs':result=prepare_inputs(args.root,state)
        elif args.command=='bootstrap':
            if state:raise ValueError('release state already exists')
            state=json.loads(args.manifest.read_text())
            atomic(path,state);result={'bootstrapped':True}
        elif args.command=='deploy':
            result=deploy(args.root,state,json.loads(args.manifest.read_text()))
        else:result=reconcile(args.root,state)
        print(json.dumps(result,ensure_ascii=False))


if __name__=='__main__':main()
