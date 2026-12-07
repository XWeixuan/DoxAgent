"""Reuse NewswireRSSAdapter's existing fixed-route option; preserve subscriptions."""
import argparse
import copy
import json
import os
from pathlib import Path

SID='ionq_nautilus_rss'

def main():
    from doxagent.settings import DoxAgentSettings
    from doxagent.message_bus_v2.repository import MessageBusV2Repository
    from doxagent.message_bus_v2.service import MessageBusV2Service
    from doxagent.message_bus_v2.http_routes import HTTP_EGRESSES
    from doxagent.message_bus_v2.schema import UpdateActor
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--apply',action='store_true');p.add_argument('--expected-version',type=int,required=True)
    p.add_argument('--receipt',type=Path);args=p.parse_args();os.umask(0o077)
    binding_versions={}
    class Repo(MessageBusV2Repository):
        def _save_source_tx(self,db,source):
            row=db.execute('SELECT version FROM source_definitions WHERE source_id=?',(SID,)).fetchone()
            if source.source_id!=SID or row[0]!=args.expected_version:raise RuntimeError('source changed')
            return super()._save_source_tx(db,source)
        def _save_binding_tx(self,db,binding):
            row=db.execute('SELECT version FROM ticker_source_bindings WHERE binding_id=?',(binding.binding_id,)).fetchone()
            if not row or row[0]!=binding_versions.get(binding.binding_id):raise RuntimeError('binding changed')
            return super()._save_binding_tx(db,binding)
    repo=Repo(DoxAgentSettings().message_bus_v2_sqlite_path,initialize=False)
    source=repo.get_source(SID);bindings=repo.list_bindings(source_id=SID)
    if source.version!=args.expected_version or source.adapter_ref!='builtin:newswire_rss':raise RuntimeError('inspect current source before applying')
    binding_versions.update({b.binding_id:b.version for b in bindings})
    schema=copy.deepcopy(source.parameter_schema)
    schema['properties']['http_routes']={'type':'array','minItems':1,'maxItems':2,
        'items':{'type':'string','enum':list(HTTP_EGRESSES)}}
    patch={'parameter_schema':schema,'default_parameters':{**source.default_parameters,'http_routes':['sg-standard-1']}}
    patches={b.binding_id:{'source_parameters':{**b.source_parameters,'http_routes':['sg-standard-1']}} for b in bindings}
    if args.apply:
        if not args.receipt:raise ValueError('--receipt required')
        args.receipt.parent.mkdir(parents=True,exist_ok=True)
        with args.receipt.open('x',encoding='utf-8') as f:
            json.dump({'source':source.model_dump(mode='json'),'bindings':[b.model_dump(mode='json') for b in bindings]},f)
        source=MessageBusV2Service(repo).update_source(SID,patch,binding_patches=patches,
            actor=UpdateActor.AGENT,reason='Approved reliability repair: use verified SG RSS route; preserve original URLs, ticker bindings, cadence and BODY')
        assert all(b.source_parameters.get('http_routes')==['sg-standard-1'] for b in repo.list_bindings(source_id=SID))
    print(json.dumps({'applied':args.apply,'source':SID,'version':source.version,'tickers':[b.ticker for b in bindings],'routes':['sg-standard-1']}))

if __name__=='__main__':main()
