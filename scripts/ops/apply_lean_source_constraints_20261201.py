"""Small source-level control-plane updates with exact prior receipts."""
import argparse
import json
import os
from pathlib import Path
from doxagent.settings import DoxAgentSettings
from doxagent.message_bus_v2.repository import MessageBusV2Repository
from doxagent.message_bus_v2.service import MessageBusV2Service
from doxagent.message_bus_v2.schema import UpdateActor

if __name__ == '__main__':
    p=argparse.ArgumentParser();p.add_argument('source',choices=['benzinga_news','ibkr_news']);p.add_argument('--receipt',type=Path,required=True)
    args=p.parse_args();repo=MessageBusV2Repository(DoxAgentSettings().message_bus_v2_sqlite_path,initialize=False)
    old=repo.get_source(args.source)
    constraints={'capacity_mode':'fixed','minimum_request_gap_seconds':.25 if args.source=='benzinga_news' else .1,
                 'max_concurrency':2 if args.source=='benzinga_news' else 24}
    if old.scheduler_constraints.model_dump(mode='json')==constraints:
        print(json.dumps({'source':args.source,'already_applied':True,'version':old.version}));raise SystemExit()
    os.umask(0o077);args.receipt.parent.mkdir(parents=True,exist_ok=True)
    with args.receipt.open('x') as f:json.dump(old.model_dump(mode='json'),f)
    updated=MessageBusV2Service(repo).update_source(args.source,{'scheduler_constraints':constraints},actor=UpdateActor.AGENT,
        reason='Execute approved lean source repair plan: bounded batch/query capacity')
    assert updated.default_polling_config==old.default_polling_config
    print(json.dumps({'source':args.source,'before_version':old.version,'version':updated.version,'constraints':constraints}))
