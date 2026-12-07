"""Replace the flapping JP route with an existing independently verified exit."""
import argparse
import copy
import json
import os
from pathlib import Path

SID='barrons_ticker_news'
ROUTES=['sg-standard-1','de-standard-1','tr-standard-1']

def main():
    from doxagent.settings import DoxAgentSettings
    from doxagent.message_bus_v2.repository import MessageBusV2Repository
    from doxagent.message_bus_v2.service import MessageBusV2Service
    from doxagent.message_bus_v2.schema import UpdateActor
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--apply',action='store_true');p.add_argument('--expected-version',type=int,required=True)
    p.add_argument('--receipt',type=Path);a=p.parse_args();os.umask(0o077)
    class Repo(MessageBusV2Repository):
        def _save_source_tx(self, db, source):
            row=db.execute('SELECT version FROM source_definitions WHERE source_id=?',(SID,)).fetchone()
            if source.source_id!=SID or row[0]!=a.expected_version:raise RuntimeError('source changed')
            return super()._save_source_tx(db,source)
    repo=Repo(DoxAgentSettings().message_bus_v2_sqlite_path,initialize=False)
    source=repo.get_source(SID)
    if source.version!=a.expected_version:raise RuntimeError('inspect new source version before applying')
    schema=copy.deepcopy(source.parameter_schema)
    allowed=schema['properties']['http_exit_routes']['items']['enum']
    if 'tr-standard-1' not in allowed:allowed.append('tr-standard-1')
    params={**source.default_parameters,'http_exit_routes':ROUTES}
    if a.apply:
        if not a.receipt:raise ValueError('--receipt required')
        a.receipt.parent.mkdir(parents=True,exist_ok=True)
        with a.receipt.open('x',encoding='utf-8') as f:json.dump(source.model_dump(mode='json'),f)
        source=MessageBusV2Service(repo).update_source(SID,
            {'parameter_schema':schema,'default_parameters':params},actor=UpdateActor.AGENT,
            reason='Approved source reliability repair: replace recurrent JP refusal with verified independent TR; same three exits and request budget')
    print(json.dumps({'applied':a.apply,'source_id':SID,'version':source.version,'routes':params['http_exit_routes']}))

if __name__=='__main__':main()
