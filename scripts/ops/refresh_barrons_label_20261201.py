"""Refresh only the source label through the existing control-plane service."""
import argparse
import json
import os
from pathlib import Path

from doxagent.settings import DoxAgentSettings
from doxagent.message_bus_v2.repository import MessageBusV2Repository
from doxagent.message_bus_v2.service import MessageBusV2Service
from doxagent.message_bus_v2.schema import UpdateActor

if __name__ == '__main__':
    p=argparse.ArgumentParser();p.add_argument('--apply',action='store_true');p.add_argument('--receipt',type=Path,required=True);a=p.parse_args()
    repo=MessageBusV2Repository(DoxAgentSettings().message_bus_v2_sqlite_path,initialize=False)
    bus=MessageBusV2Service(repo)
    name="Barron's ticker news, Other Dow Jones and Press Releases (excluding IBD)"
    with repo.atomic_intake():
        old=repo.get_source('barrons_ticker_news')
        if a.apply and old.display_name!=name:
            os.umask(0o077);a.receipt.parent.mkdir(parents=True,exist_ok=True)
            if a.receipt.exists():raise RuntimeError('existing receipt; inspect instead of overwriting')
            a.receipt.write_text(json.dumps(old.model_dump(mode='json'),indent=2))
            new=bus.update_source(old.source_id,{'display_name':name},actor=UpdateActor.AGENT,
                                  reason='Include the verified native Press Releases channel')
            assert new.default_polling_config==old.default_polling_config
            assert new.scheduler_constraints==old.scheduler_constraints
        print(json.dumps({'source_id':old.source_id,'applied':a.apply,'display_name':repo.get_source(old.source_id).display_name}))
