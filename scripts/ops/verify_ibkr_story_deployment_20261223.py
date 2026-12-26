"""Read-only final receipt; emit hashes and equality results, never private config."""
import hashlib
import json
import sqlite3
import subprocess
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path('/var/lib/doxagent/releases')
COMMITS = {
    'v2-content-enrichment': '66daccb0907c5cdce752ad60cb7a40724d345049',
    'v2-message-bus': '66daccb0907c5cdce752ad60cb7a40724d345049',
    'codex-worker': '75b4e6c7d1d4ac3ba655830de9b03c198799f29f',
}
out = dict(at=datetime.now(timezone.utc).isoformat(), components={})
current = json.loads((ROOT / 'compose.current.json').read_text())
state = json.loads((ROOT / 'state.json').read_text())
for role, commit in COMMITS.items():
    directory = ROOT / ('dynamic-ownership-' + commit[:12])
    manifest = json.loads((directory / 'manifest.private.json').read_text())
    before = json.loads((directory / 'compose.current.json.before.private').read_text())
    container = 'doxagent-v2-' + role + '-1'
    info = json.loads(subprocess.check_output(['docker', 'inspect', container]))[0]
    files = {}
    for path, expected in manifest['hashes'][role].items():
        raw = subprocess.check_output(['docker', 'exec', container, 'cat', '/app/' + path])
        files[path] = hashlib.sha256(raw).hexdigest()
        assert files[path] == expected, (role, path)
    def configuration(value):
        return {k: v for k, v in value.items() if k not in ('image', 'checks')}
    unchanged = configuration(before['services'][role]) == configuration(current['services'][role])
    assert unchanged
    assert info['State']['Running']
    assert info['Image'] == manifest['components'][role]['image'] == state['components'][role]['current']['image']
    out['components'][role] = dict(
        id=info['Id'], image=info['Image'], started=info['State']['StartedAt'],
        health=info['State'].get('Health', {}).get('Status'), accepted_commit=commit,
        files=files, configuration_unchanged=unchanged, baseline=manifest['baselines'][role])
owner_sha = hashlib.sha256((ROOT / 'storage_release.py').read_bytes()).hexdigest()
assert owner_sha == 'dad70241b26fb1e95818141f68d0c0a81ef6e4d2d232aab48d0d7ee978ac70fb'
out['owner_sha'] = owner_sha
data = Path('/var/lib/docker/volumes/doxagent-v2_v2-data/_data')
with sqlite3.connect((data / 'workspaces/worker-jobs.sqlite3').as_uri() + '?mode=ro', uri=True, timeout=.5) as db:
    db.execute('PRAGMA query_only=ON')
    out['public_stock'] = [dict(zip(('group', 'state', 'count'), row)) for row in db.execute(
        "SELECT coalesce(json_extract(config,'$.profile.inventory_group'),'ordinary'),state,count(*) "
        "FROM w3_ready_slots WHERE case_id IS NULL AND state IN ('READY','BUILDING') GROUP BY 1,2")]
with sqlite3.connect((data / 'bus/acquisition.sqlite3').as_uri() + '?mode=ro', uri=True, timeout=.5) as db:
    db.execute('PRAGMA query_only=ON')
    out['capture_pending'] = db.execute('SELECT count(*) FROM capture_inbox').fetchone()[0]
print(json.dumps(out))
