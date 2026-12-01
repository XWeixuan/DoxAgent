"""CAS update through Site Access; retain identity, profile, egress and pacing."""
import argparse
import copy
import json
import os
from pathlib import Path
import sqlite3
import httpx
from doxagent.settings import DoxAgentSettings
from doxagent.site_strategy.schema import BrowserIdentitySpec


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--apply', action='store_true')
    p.add_argument('--receipt', type=Path, required=True)
    args = p.parse_args()
    settings = DoxAgentSettings()
    db = sqlite3.connect(f'file:{settings.site_access_sqlite_path}?mode=ro', uri=True)
    raw = db.execute("""select r.spec_json from browser_identity_revisions r join browser_identity_heads h
        on h.identity_id=r.identity_id and h.active_revision=r.revision where h.identity_id='dowjones-main'""").fetchone()
    old = json.loads(raw[0])
    def verify(before, after):
        # Older stored revisions may omit fields whose defaults are now explicit.
        before = BrowserIdentitySpec.model_validate(before).model_dump(mode='json')
        after = BrowserIdentitySpec.model_validate(after).model_dump(mode='json')
        assert {k:v for k,v in before.items() if k not in {'revision','access'}} == {k:v for k,v in after.items() if k not in {'revision','access'}}
        assert after['access'] == {**before['access'], 'max_concurrency': 4}
    if old['access']['max_concurrency'] == 4 and args.receipt.exists():
        verify(json.loads(args.receipt.read_text()), old)
        print(json.dumps({'applied': True, 'verified': True, 'identity': old['identity_id'], 'capacity': 4, 'min_interval_ms': 500}))
        return
    candidate = copy.deepcopy(old)
    if old['access']['max_concurrency'] != 2 or old['access']['min_interval_ms'] != 500:
        raise ValueError('Identity differs from the inspected baseline')
    candidate['access']['max_concurrency'] = 4
    if args.apply:
        os.umask(0o077)
        args.receipt.parent.mkdir(parents=True, exist_ok=True)
        if args.receipt.exists():
            raise RuntimeError('Receipt already exists; inspect first')
        args.receipt.write_text(json.dumps(old, indent=2))
        token = Path(settings.site_access_admin_token_file).read_text().strip() if settings.site_access_admin_token_file else settings.site_access_admin_token
        with httpx.Client(base_url=settings.site_access_url,
                          headers={'Authorization': 'Bearer '+token}, timeout=90) as client:
            r = client.post('/v1/identities:apply', json={'spec': candidate,
                'expected_revision': old['revision'], 'actor': 'source-root-repair-20261201'})
            r.raise_for_status()
        new = json.loads(db.execute("""select r.spec_json from browser_identity_revisions r join browser_identity_heads h
            on h.identity_id=r.identity_id and h.active_revision=r.revision where h.identity_id='dowjones-main'""").fetchone()[0])
        verify(old, new)
    print(json.dumps({'applied': args.apply, 'identity': old['identity_id'],
                      'old_capacity': 2, 'new_capacity': 4, 'min_interval_ms': 500,
                      'global_browser_capacity_unchanged': True}))


if __name__ == '__main__':
    main()
