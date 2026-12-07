import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest


spec=importlib.util.spec_from_file_location('storage_release',Path(__file__).parents[1]/'scripts/ops/storage_release.py')
release=importlib.util.module_from_spec(spec);spec.loader.exec_module(release)


@pytest.mark.parametrize('sdk,native,valid',[
    ('0.159.3',{},True),
    ('0.172.0',{'upstream_version':'0.172.0'},True),
    ('0.172.0',{},False),
])
def test_native_artifact_must_match_pinned_sdk(tmp_path,sdk,native,valid):
    (tmp_path/'pyproject.toml').write_text('[project]\ndependencies=["openai-codex=='+sdk+'"]\n')
    if valid:assert release.native_sdk_version(tmp_path,native)==sdk
    else:
        with pytest.raises(ValueError,match='does not match'):release.native_sdk_version(tmp_path,native)


def test_owner_capacity_uses_active_read_generation_and_keeps_gc_receipt(tmp_path):
    from doxagent.v2_read.repository import ReadStore
    path=tmp_path/'read/serving/v2.sqlite3';path.parent.mkdir(parents=True)
    ReadStore(path).migrate()
    (tmp_path/'read/active.json').write_text(json.dumps({'path':'/data/read/serving/v2.sqlite3'}))
    Path(str(path)+'.gc.json').write_text(json.dumps({'deleted':{'object_history':500}}))
    result=release.owner_status([{'Mounts':[{'Destination':'/data','Type':'volume','Source':str(tmp_path)}]}])
    assert result['read']['database_bytes']==path.stat().st_size
    assert result['read']['gc']['deleted']['object_history']==500


def test_capacity_keeps_last_complete_group_sample_across_midnight(tmp_path,monkeypatch):
    from datetime import datetime
    import os
    now=__import__('time').time();folder=tmp_path/'capacity';folder.mkdir()
    old={'path':str(tmp_path),'at':now-86400,'entries':[{'path':str(tmp_path),'bytes':1234}],'error':None}
    (folder/(datetime.fromtimestamp(now-86400).strftime('%Y-%m-%d')+'.json')).write_text(json.dumps({'volumes':[old]}))
    monkeypatch.setattr(release,'os',SimpleNamespace(name='posix',fchmod=lambda *a:None,fsync=os.fsync))
    monkeypatch.setattr(release.shutil,'disk_usage',lambda _:(1000,400,600))
    def timeout(*a,**k):raise subprocess.TimeoutExpired('du',25)
    monkeypatch.setattr(release.subprocess,'run',timeout)
    release.capacity_snapshot(tmp_path,[],now=now)
    result=json.loads((folder/(datetime.fromtimestamp(now).strftime('%Y-%m-%d')+'.json')).read_text())
    sample=next(r for r in result['volumes'] if r['path']==str(tmp_path))
    assert sample['entries']==old['entries'] and sample['at']==old['at']


def test_status_remains_readable_during_a_deploy_writer_lock(tmp_path,monkeypatch,capsys):
    def writer_lock(*args):raise AssertionError('read-only status acquired the deploy lock')
    monkeypatch.setattr(release,'lock',writer_lock)
    monkeypatch.setattr(release,'inspect_containers',lambda:[])
    monkeypatch.setattr(sys,'argv',['storage-release','storage-status','--root',str(tmp_path)])
    release.main()
    assert json.loads(capsys.readouterr().out)['owners']=={}


def image(identity,tag):
    return {'Id':identity,'RepoTags':[tag]}


def test_per_component_rollback_and_live_dynamic_templates():
    state={'components':{},'dependencies':{'backend':{'image':'deps'}}}
    release.promote(state,'api','a',commit='a')
    release.promote(state,'worker','a',commit='a')
    release.promote(state,'api','b',commit='b')
    release.promote(state,'api','c',commit='c')
    images=[image('agent','doxagent-repair:old'),image('deps','doxagent-deps:stable')]
    containers=[{'Image':'guardian','Config':{'Env':['TEMPLATE={"image":"doxagent-repair:old"}']}}]
    assert release.protected_images(state,images,containers)=={'a','b','c','deps','guardian','agent'}
    release.promote(state,'worker','d',commit='d')
    release.promote(state,'worker','e',commit='e')
    assert 'a' not in release.protected_images(state,images,containers)


def test_reconcile_retries_after_acceptance_without_retiring_shared_or_foreign_resources(tmp_path,monkeypatch):
    state={'format':'doxagent.component-releases.1','components':{}}
    release.promote(state,'api','b',commit='b')
    release.promote(state,'api','c',commit='c')
    release.atomic(tmp_path/'state.json',state)
    images=[image('a','doxagent-v2:old'),image('b','doxagent-v2:previous'),
            image('c','doxagent-v2:current'),image('foreign','unrelated:old')]
    monkeypatch.setattr(release,'inspect_images',lambda:images)
    monkeypatch.setattr(release,'inspect_containers',lambda:[{'Image':'c','Config':{'Env':[]}}])
    monkeypatch.setattr(release,'run',lambda args,**kwargs:'')
    monkeypatch.setattr(release.shutil,'disk_usage',lambda _:SimpleNamespace(free=30*1024**3))
    calls=[]
    def execute(command,**kwargs):
        calls.append(command)
        if command[:3]==['docker','image','rm'] and sum(c[:3]==command[:3] for c in calls)==1:
            raise subprocess.CalledProcessError(1,command,stderr='temporary engine error')
    monkeypatch.setattr(release.subprocess,'run',execute)
    assert release.reconcile(tmp_path,state)['errors']
    assert state['cleanup_pending']
    assert not release.reconcile(tmp_path,state)['errors']
    assert not state['cleanup_pending']
    removed=[c[3] for c in calls if c[:3]==['docker','image','rm']]
    assert removed==['doxagent-v2:old','doxagent-v2:old']


def test_partial_deploy_keeps_accepted_component_and_rolls_back_failed_component(tmp_path,monkeypatch):
    state={'format':'doxagent.component-releases.1','components':{}}
    for component in ('api','worker'):release.promote(state,component,'a',commit='a')
    manifest={'compose_command':['docker','compose','-f','base.yml'],'commit':'new',
              'components':{'api':{'image':'b'},'worker':{'image':'c'}}}
    up=[]
    def execute(command,**kwargs):
        component=command[-1];up.append(component)
        if component=='worker' and up.count('worker')==1:
            raise subprocess.CalledProcessError(1,command)
    def output(command,**kwargs):
        if command[:3]==['docker','image','inspect']:return command[-1]
        if command[-3:-1]==['ps','-q']:return command[-1]+'-container'
        if command[:2]==['docker','inspect']:
            return json.dumps([{'Image':'b','State':{'Running':True,'Health':{'Status':'healthy'}}}])
        raise AssertionError(command)
    monkeypatch.setattr(release.subprocess,'run',execute)
    monkeypatch.setattr(release,'run',output)
    monkeypatch.setattr(release,'inspect_images',lambda:[])
    monkeypatch.setattr(release,'inspect_containers',lambda:[])
    with pytest.raises(subprocess.CalledProcessError):release.deploy(tmp_path,state,manifest)
    saved=json.loads((tmp_path/'state.json').read_text())
    assert saved['components']['api']['current']['image']=='b'
    assert saved['components']['api']['previous']['image']=='a'
    assert saved['components']['worker']['current']['image']=='a'
    assert json.loads((tmp_path/'compose.current.json').read_text())['services']['worker']['image']=='a'
    assert up==['api','worker','worker']
    assert saved['cleanup_pending']


def test_retirement_requires_bootstrapped_rollback_inventory(tmp_path):
    with pytest.raises(ValueError,match='bootstrap'):release.reconcile(tmp_path,{})


def test_hourly_exit_owner_is_not_permanently_starved_by_cpu_pressure(tmp_path,monkeypatch):
    state={'format':'doxagent.component-releases.1','components':{'bus':{'current':{'image':'live'}}}}
    monkeypatch.setattr(release,'reclamation_pressure',lambda:{'io':80})
    monkeypatch.setattr(release.shutil,'disk_usage',lambda _:SimpleNamespace(free=30*1024**3))
    monkeypatch.setattr(release,'inspect_images',lambda:[image('old','doxagent-v2:old'),image('live','doxagent-v2:live')])
    monkeypatch.setattr(release,'inspect_containers',lambda:[])
    monkeypatch.setattr(release,'run',lambda *a,**k:'')
    monkeypatch.setattr(release.subprocess,'run',lambda *a,**k:None)
    monkeypatch.setattr(release,'capacity_snapshot',lambda *a:None)
    result=release.reconcile(tmp_path,state)
    assert result['retired']==[{'tag':'doxagent-v2:old','image':'old'}]
    assert result['pressure']=={'io':80} and not state['cleanup_pending']


def test_companion_exits_with_its_guardian_and_live_reference_survives_promotion():
    state={'components':{'guardian':{'current':{'image':'g2'},'previous':{'image':'g1'}}},
           'holds':[{'image':'a1','component':'guardian','release_image':'g1'}]}
    images=[image('a2','doxagent-agent:current')]
    containers=[{'Image':'g2','Config':{'Labels':{'com.docker.compose.service':'guardian'},'Env':['AGENT=doxagent-agent:current']}}]
    release.record_live_references(state,images,containers)
    release.promote(state,'guardian','g3',commit='g3')
    protected=release.protected_images(state,images,[])
    assert 'a2' in protected
    assert 'a1' not in protected


def test_compose_interpolation_metadata_does_not_create_permanent_runtime_pins():
    images=[image('old','doxagent-v2:old'),image('agent','doxagent-agent:current')]
    container={'Image':'current','Config':{'Env':['DOXAGENT_V2_IMAGE=doxagent-v2:old','DOXAGENT_INITIALIZATION_REPAIR_AGENT_IMAGE=doxagent-agent:current']}}
    assert release.protected_images({},images,[container])=={'current','agent'}


def test_actual_unfinished_repair_image_refs_exit_after_incident_closes(tmp_path):
    import sqlite3
    path=tmp_path/'control.db'
    with sqlite3.connect(path) as db:
        db.executescript('CREATE TABLE initialization_repair_incidents(id,status,payload);CREATE TABLE initialization_repair_rounds(incident_id,payload);')
        db.execute('INSERT INTO initialization_repair_incidents VALUES(?,?,?)',('repair','HUMAN_REQUIRED',json.dumps(dict(source_image_id='source'))))
        db.execute('INSERT INTO initialization_repair_rounds VALUES(?,?)',('repair',json.dumps(dict(image_id='candidate'))))
    container={'Config':{'Labels':{'com.docker.compose.service':'initialization-guardian'},'Cmd':['guardian','--initialization-db','/data/control.db']},'Mounts':[{'Source':str(tmp_path),'Destination':'/data'}]}
    state={};release.record_repair_references(state,[container]);assert state['repair_images']==['candidate','source']
    with sqlite3.connect(path) as db:db.execute("UPDATE initialization_repair_incidents SET status='SUCCEEDED'")
    release.record_repair_references(state,[container]);assert not state['repair_images']


def test_one_command_release_builds_and_retargets_companion_without_mutating_previous(tmp_path,monkeypatch):
    state={'compose_base_command':['docker','compose','-f','base.yml'],'components':{'initialization-guardian':{'current':{'image':'old','compose':{'environment':{'DOXAGENT_INITIALIZATION_REPAIR_AGENT_IMAGE':'old-agent','DOXAGENT_BUILD_COMMIT':'stale','DOXAGENT_SOURCE_SHA256':'old-source'}}}}}}
    release.atomic(tmp_path/'state.json',state)
    def build(repo,commit,root,kinds):
        assert set(kinds)=={'guardian','repair-agent'}
        return {'commit':'new','source_archive_sha256':'new-source','images':{'guardian':{'image':'new'},'repair-agent':{'tag':'new-agent'}}}
    def deploy(root,s,manifest):
        assert s['components']['initialization-guardian']['current']['compose']['environment']['DOXAGENT_INITIALIZATION_REPAIR_AGENT_IMAGE']=='old-agent'
        assert manifest['components']['initialization-guardian']['environment']['DOXAGENT_INITIALIZATION_REPAIR_AGENT_IMAGE']=='new-agent'
        assert manifest['components']['initialization-guardian']['environment']['DOXAGENT_BUILD_COMMIT']=='new'
        assert manifest['components']['initialization-guardian']['environment']['DOXAGENT_SOURCE_SHA256']=='new-source'
        assert s['components']['initialization-guardian']['current']['compose']['environment']['DOXAGENT_SOURCE_SHA256']=='old-source'
        assert s['components']['initialization-guardian']['current']['compose']['environment']['DOXAGENT_BUILD_COMMIT']=='stale'
        return {'accepted':True}
    monkeypatch.setattr(release,'build',build);monkeypatch.setattr(release,'deploy',deploy)
    assert release.release_components(tmp_path,state,tmp_path,'new',['initialization-guardian'])=={'accepted':True}


def test_collector_registration_uses_formal_migration_and_stops_old_acquisition(tmp_path,monkeypatch):
    state={'compose_base_command':['docker','compose','-f','base.yml'],'components':{
        'v2-message-bus':{'current':{'image':'old','compose':{}}},
        'v2-content-enrichment':{'current':{'image':'old','compose':{}}}}}
    release.atomic(tmp_path/'state.json',state)
    calls=[]
    monkeypatch.setattr(release,'build',lambda *a:{'commit':'new','source_archive_sha256':'new-source','images':{'backend':{'image':'new-backend'}}})
    monkeypatch.setattr(release.subprocess,'run',lambda c,**kw:calls.append(c))
    monkeypatch.setattr(release,'run',lambda c,**kw:'0' if c[:2]==['docker','wait'] else 'formal-migration-id')
    def deployed(root,current,manifest):
        assert manifest['migration']['exit_code']=='0'
        assert manifest['components']['v2-message-collector']['image']=='new-backend'
        assert manifest['components']['v2-message-bus']['environment']['DOXAGENT_MESSAGE_BUS_V2_COLLECTION_PLANE_ENABLED']=='true'
        return True
    monkeypatch.setattr(release,'deploy',deployed)
    assert release.release_components(tmp_path,state,tmp_path,'new',['v2-message-bus','v2-content-enrichment','v2-message-collector'])
    assert any(c[-3:]==['stop','v2-message-bus','v2-content-enrichment'] for c in calls)
    assert any(c[-1]=='v2-migrate' and '--force-recreate' in c for c in calls)
    assert not any('run' in c for c in calls)


def test_registered_collection_schema_upgrade_stops_all_three_owners(tmp_path,monkeypatch):
    components=['v2-message-bus','v2-content-enrichment','v2-message-collector']
    state={'compose_base_command':['docker','compose','-f','base.yml'],
           'components':{c:{'current':{'image':'old','compose':{}}} for c in components}}
    release.atomic(tmp_path/'state.json',state)
    calls=[]
    monkeypatch.setattr(release,'build',lambda *a:{'commit':'new','source_archive_sha256':'new-source','images':{'backend':{'image':'new-backend'}}})
    monkeypatch.setattr(release.subprocess,'run',lambda c,**kw:calls.append(c))
    monkeypatch.setattr(release,'run',lambda c,**kw:'0' if c[:2]==['docker','wait'] else 'formal-migration-id')
    monkeypatch.setattr(release,'deploy',lambda *a:True)
    assert release.release_components(tmp_path,state,tmp_path,'new',components,collection_migration=True)
    assert any(c[-4:]==['stop','v2-message-collector','v2-message-bus','v2-content-enrichment'] for c in calls)
    assert not any('run' in c for c in calls)


def test_finite_schema_guard_is_release_only_and_rejects_old_image(tmp_path,monkeypatch):
    from doxagent.persistent_runtime_v2.repository import SQLitePersistentRuntimeV2Repository
    path=tmp_path/'runtime/runtime.sqlite3';path.parent.mkdir()
    SQLitePersistentRuntimeV2Repository(path)
    container={'Name':'/doxagent-v2-v2-scheduler-1','Mounts':[{'Destination':'/data','Source':str(tmp_path)}]}
    monkeypatch.setattr(release,'inspect_containers',lambda:[container])
    checks=[]
    def run(args,**kw):checks.append(args)
    monkeypatch.setattr(release.subprocess,'run',run)
    release.guard_lean_backend_image('v2-scheduler','new-image')
    assert len(checks)==1 and 'EVENT_LIBRARY_SCHEMA_VERSION>=6' in checks[0][-1]
    assert checks[0][2:6]==['--rm','--network','none','--entrypoint']
