"""Reviewed story-contract overlays over actual roles, canonical release owner."""
import hashlib,importlib.util,subprocess,sys,tempfile
from pathlib import Path
import dynamic_ownership_release as release

OWNER=Path('/var/lib/doxagent/releases/storage_release.py')
OWNER_SHA='dad70241b26fb1e95818141f68d0c0a81ef6e4d2d232aab48d0d7ee978ac70fb'
BASE='87f64dad1414153d6dac67607cc69dc98edbe275'
PREVIOUS='75b4e6c7d1d4ac3ba655830de9b03c198799f29f'
SHARED=['src/doxagent/message_bus_v2/'+p for p in (
    'ibkr_identity.py','wire_stories.py','live_repository.py','repository.py','live.py','deduplication.py')]
SHARED+=['src/doxagent/content_enrichment/native.py']

if __name__=='__main__':
    assert hashlib.sha256(OWNER.read_bytes()).hexdigest()==OWNER_SHA
    original=release.git
    release.git=lambda c,p:OWNER.read_bytes() if p=='scripts/ops/storage_release.py' else original(c,p)
    p0_only='--p0-only' in sys.argv
    if p0_only:sys.argv.remove('--p0-only')
    release.ROLES=['v2-content-enrichment','v2-message-bus']+([] if p0_only else ['codex-worker'])
    release.FILES_BY_ROLE={r:SHARED for r in release.ROLES[:2]}
    release.FILES_BY_ROLE['v2-message-bus']=[*SHARED,'src/doxagent/message_bus_v2/collection_plane/bridge.py']
    release.FILES_BY_ROLE['codex-worker']=['src/doxagent/codex_worker/w3_ready.py']
    commit=sys.argv[sys.argv.index('--commit')+1]
    receipt=release.ROOT/('ibkr-story-'+commit[:12]);receipt.mkdir(exist_ok=True,mode=0o700)

    def transform(role,path,candidate):
        result=subprocess.run(['docker','exec','doxagent-v2-'+role+'-1','cat','/app/'+path],capture_output=True)
        if result.returncode:
            assert path.endswith('/wire_stories.py') and b'No such file' in result.stderr
            return candidate
        actual=result.stdout.replace(b'\r\n',b'\n')
        candidate=candidate.replace(b'\r\n',b'\n')
        if path.endswith('/wire_stories.py'):
            assert actual in (original(PREVIOUS,path).replace(b'\r\n',b'\n'),candidate)
            return candidate
        base=original(BASE,path).replace(b'\r\n',b'\n')
        folder=receipt/role/path;folder.parent.mkdir(parents=True,exist_ok=True)
        folder.with_suffix('.actual.py').write_bytes(actual)
        if path.endswith('/collection_plane/bridge.py'):
            # This accepted role predates the optional diagnostic/read-scope
            # wrapper in BASE. Apply only the reviewed admission retry delta.
            import ast
            old=(b'            prepared = await self.bus.storage.prepare(self.prepare, row)\n'
                 b'            await self.bus.storage.call(self.commit, row, prepared, _lane_priority=0)\n')
            start=candidate.index(b'            # Concurrent members')
            end=candidate.index(b'            await asyncio.to_thread(self.store.acknowledge',start)
            if actual.count(old)==1:
                merged=actual.replace(old,candidate[start:end])
            else:
                assert candidate[start:end] in actual
                merged=actual
            def without_deliver(raw):
                tree=ast.parse(raw)
                for node in ast.walk(tree):
                    if isinstance(node,ast.ClassDef) and node.name=='CaptureBridge':
                        node.body=[v for v in node.body if getattr(v,'name',None)!='deliver']
                return ast.dump(tree)
            assert without_deliver(actual)==without_deliver(merged)
            folder.write_bytes(merged)
            return merged
        with tempfile.TemporaryDirectory(dir=receipt) as temporary:
            paths=[Path(temporary)/name for name in ('candidate','base','actual')]
            for target,data in zip(paths,(candidate,base,actual)):target.write_bytes(data)
            merged=subprocess.run(['git','merge-file','-p',*map(str,paths)],capture_output=True)
            assert merged.returncode==0,role+':'+path+' has an unreviewed merge conflict'
        folder.write_bytes(merged.stdout)
        return merged.stdout
    release.SOURCE_TRANSFORM=transform
    if sys.argv[1]=='deploy':
        import json
        directory=release.ROOT/('dynamic-ownership-'+commit[:12])
        manifest=json.loads((directory/'manifest.private.json').read_text())
        spec=importlib.util.spec_from_file_location('canonical_owner',OWNER)
        owner=importlib.util.module_from_spec(spec);spec.loader.exec_module(owner)
        with owner.lock(release.ROOT):
            # The new, empty table and its Native reference triggers only. No
            # scan/backfill, historical Case replay or runtime startup DDL.
            code=("import sqlite3;from doxagent.message_bus_v2.wire_stories import WireStories;"
                  "d=sqlite3.connect('/data/bus/bus.sqlite3',timeout=1,isolation_level=None);"
                  "d.execute('BEGIN IMMEDIATE');WireStories.migrate(d);d.commit();"
                  "print('wire schema ready')")
            subprocess.run(['docker','run','--rm','--network','none','--cpus','.5','--memory','512m',
                '--volumes-from','doxagent-v2-v2-message-bus-1','--entrypoint','python',
                manifest['components']['v2-message-bus']['image'],'-c',code],check=True,timeout=30)
    release.main()
    assert hashlib.sha256(OWNER.read_bytes()).hexdigest()==OWNER_SHA
