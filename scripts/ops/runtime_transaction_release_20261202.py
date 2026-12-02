"""Reviewed transaction overlays; preserve each component's current SDK and business code."""
import hashlib
import io
import json
import subprocess
import sys
import tarfile
from pathlib import Path

import dynamic_ownership_release as release

BASE = '00ca24cf4'
COMMON = ['control_io.py', 'persistent_runtime_v2/journal.py']
SOURCE = ['persistent_runtime_v2/repository.py', 'v2_read/outbox.py',
          'v2_read/source_lifecycle.py', 'v2_read/source_native_gc.py']
RUNTIME = ['persistent_runtime_v2/'+p+'.py' for p in (
    'coordinator', 'maintenance', 'message_pin', 'policy_watch', 'round_receipt',
    'service', 'w3', 'w3_context', 'w3_execution', 'worker_receipts')]
BUS = ['message_bus_v2/repository.py', 'message_bus_v2/service.py']
ROLE_FILES = {
    'v2-message-bus': BUS + ['v2_read/outbox.py', 'v2_read/source_lifecycle.py', 'v2_read/source_native_gc.py'],
    'v2-projector': COMMON + SOURCE,
    'v2-transport-maintenance': COMMON + SOURCE,
    'v2-maintenance': COMMON + SOURCE,
    'v2-control': COMMON,
    'v2-executor': COMMON,
    'v2-api': COMMON,
    'v2-delivery': COMMON,
    'v2-o4': COMMON,
    'v2-initialization': COMMON + SOURCE,
    'v2-cdecr-executor': COMMON + SOURCE,
    'codex-worker': ['control_io.py'] + ['codex_worker/'+p+'.py' for p in ('app','job_store','jobs')],
    'v2-scheduler': COMMON + SOURCE + RUNTIME + BUS + ['runtime_scheduler/service.py'],
}
release.FILES_BY_ROLE = {role: ['src/doxagent/'+p for p in paths] for role, paths in ROLE_FILES.items()}
release.ROLES = list(ROLE_FILES)


def actual(container, path):
    packet = subprocess.check_output(['docker','cp',container+':/app/'+path,'-'])
    with tarfile.open(fileobj=io.BytesIO(packet)) as archive:
        return archive.extractfile(archive.getmembers()[0]).read()


def main():
    # Refuse to overlay an unreviewed shared-file edit from another release.
    if sys.argv[1] == 'build':
        for role, paths in release.FILES_BY_ROLE.items():
            container = 'doxagent-v2-'+role+'-1'
            for path in paths:
                expected = release.git(BASE, path)
                if hashlib.sha256(actual(container,path)).digest() != hashlib.sha256(expected).digest():
                    raise RuntimeError('review production file drift before overlay: '+role+' '+path)
    if sys.argv[1] == 'migrate':
        commit = release.run(['sudo','-u','ubuntu','git','-C',str(release.REPO),'rev-parse',sys.argv[sys.argv.index('--commit')+1]])
        directory = release.ROOT/('dynamic-ownership-'+commit[:12])
        manifest = json.loads((directory/'manifest.private.json').read_bytes())
        overlay = directory/'migration.private.json'
        release_config = {'services':{'v2-scheduler': {'image':manifest['components']['v2-scheduler']['image']}}}
        overlay.write_text(json.dumps(release_config))
        code = (
            "import json,sqlite3;from doxagent.settings import DoxAgentSettings;"
            "from doxagent.v2_read.outbox import SourceOutbox;"
            "s=SourceOutbox(DoxAgentSettings().persistent_runtime_v2_sqlite_path,'runtime');"
            "c=s.connection();e=c.execute(\"SELECT epoch FROM v2_source_state WHERE source='runtime'\").fetchone()[0];c.close();"
            "s.migrate(tables=('runtime_values',));c=s.connection();"
            "assert e==c.execute(\"SELECT epoch FROM v2_source_state WHERE source='runtime'\").fetchone()[0];"
            "rows=c.execute(\"SELECT sql FROM sqlite_master WHERE type='trigger' AND name LIKE 'v2_capture_runtime_values_%'\").fetchall();"
            "assert len(rows)==3 and all('worker_requests' not in r[0] and 'selection_snapshot' not in r[0] and 'trade_intents' in r[0] for r in rows);"
            "print(json.dumps(dict(epoch_preserved=True,capture_triggers=len(rows),migration='technical-cdc-only')));c.close()"
        )
        subprocess.run([*manifest['compose_command'],'-f',str(release.ROOT/'compose.current.json'),
                        '-f',str(overlay),'run','--rm','--no-deps','--entrypoint','python','v2-scheduler','-c',code],check=True)
        return
    release.main()


if __name__ == '__main__':
    main()
