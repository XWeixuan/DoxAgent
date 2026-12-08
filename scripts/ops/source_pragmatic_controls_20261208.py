"""Narrow owner-authorized source repair/removal, with version guards and private before-image."""
import argparse,json,os
from pathlib import Path
FROZEN={'eu_council_space','telecoms_satellite','via_satellite'}
ACTIVE={'fly_commercial_newsrooms','hims_related_press_releases'}
TARGETS=FROZEN|ACTIVE
REASON='2026-12-08 pragmatic HTTP-only source repair/removal authorized by owner'

def inspect(repo):
    return [{'source':sid,'version':repo.get_source(sid).version,'enabled':repo.get_source(sid).enabled,
             'bindings':[{'ticker':b.ticker,'binding':b.binding_id,'buffer':len(repo.list_buffer(b.binding_id))} for b in repo.list_bindings(source_id=sid)]} for sid in sorted(TARGETS)]

def apply(repo,service,receipt):
    from doxagent.message_bus_v2.fly_sources import initial_sources as fly
    from doxagent.message_bus_v2.hims_sources import initial_sources as hims
    from doxagent.message_bus_v2.schema import UpdateActor
    before=inspect(repo)
    if all(repo.get_source(sid).updated_reason==REASON for sid in TARGETS):
        assert all(not repo.get_source(sid).enabled and not repo.list_bindings(source_id=sid) for sid in FROZEN)
        return {'already_applied':True,'sources':before}
    if any(x['version']!=1 for x in before):raise RuntimeError('Source changed; re-inspect expected version before mutation')
    if any(b['buffer'] for x in before if x['source'] in FROZEN for b in x['bindings']):raise RuntimeError('Buffered messages exist; do not discard or force publish')
    snapshot={'sources':[repo.get_source(sid).model_dump(mode='json') for sid in sorted(TARGETS)],
              'bindings':[b.model_dump(mode='json') for sid in sorted(TARGETS) for b in repo.list_bindings(source_id=sid)]}
    receipt.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
    with receipt.open('x',encoding='utf8') as f:json.dump(snapshot,f)
    definitions={s.source_id:s for s in [*fly(),*hims()]}
    for sid in sorted(ACTIVE):
        desired=definitions[sid]
        service.update_source(sid,{'display_name':desired.display_name,'entry_url':desired.entry_url},actor=UpdateActor.USER,reason=REASON)
    removed=[]
    for sid in sorted(FROZEN):
        service.disable_source(sid,actor=UpdateActor.USER,reason=REASON)
        for b in repo.list_bindings(source_id=sid):
            service.delete_binding(b.binding_id,actor=UpdateActor.USER,reason=REASON);removed.append(b.binding_id)
    assert all(not repo.get_source(sid).enabled and not repo.list_bindings(source_id=sid) for sid in FROZEN)
    return {'sources':inspect(repo),'unbound':removed}

def main():
    from doxagent.settings import DoxAgentSettings
    from doxagent.message_bus_v2.repository import MessageBusV2Repository
    from doxagent.message_bus_v2.service import MessageBusV2Service
    p=argparse.ArgumentParser();p.add_argument('--apply',action='store_true');p.add_argument('--receipt',type=Path);a=p.parse_args();os.umask(0o077)
    class GuardedRepository(MessageBusV2Repository):
        def _save_source_tx(self,connection,source):
            row=connection.execute('SELECT version FROM source_definitions WHERE source_id=?',(source.source_id,)).fetchone()
            if source.source_id not in TARGETS or row is None or row[0]!=1:raise RuntimeError('Concurrent source mutation detected')
            super()._save_source_tx(connection,source)
    repo=GuardedRepository(DoxAgentSettings().message_bus_v2_sqlite_path,initialize=False)
    if not a.apply:print(json.dumps({'apply':False,'sources':inspect(repo)}));return
    if not a.receipt:raise ValueError('--receipt required')
    print(json.dumps(apply(repo,MessageBusV2Service(repo),a.receipt)))
if __name__=='__main__':main()
