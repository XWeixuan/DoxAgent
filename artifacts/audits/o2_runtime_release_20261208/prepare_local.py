"""Upload the exact reviewed overlay, without copying production configuration."""
import base64,json,pathlib,subprocess

ROOT=pathlib.Path(__file__).resolve().parents[3]
HERE=pathlib.Path(__file__).resolve().parent
def run(args,**kw):return subprocess.check_output(args,text=True,**kw).strip()
commit=run(['git','rev-parse','HEAD'],cwd=ROOT)
old=json.loads((HERE/'baseline-hashes.json').read_text())
deps=json.loads((HERE/'dependency-hashes.json').read_text())
names=list(old['v2-scheduler'])+list(deps['v2-scheduler'])
files={p:base64.b64encode((ROOT/p).read_bytes()).decode() for p in names}
expected={'v2-scheduler':'c0f7948456f9','v2-initialization':'c5c8bffcc00f','v2-transport-maintenance':'ad598d0ac9bb'}
infos=json.loads(run(['ssh','doxagent-sg','sudo docker inspect '+' '.join('doxagent-v2-'+r+'-1' for r in expected)]))
roles={}
for role,info in zip(expected,infos):
    assert info['Image'][7:].startswith(expected[role])
    roles[role]=dict(image=info['Image'],hashes={**old[role],**deps[role]})
smoke='''import importlib,tempfile,sqlite3
from pathlib import Path
for name in MODULES: importlib.import_module(name)
from doxagent.event_library.repository import EventLibraryRepository,EVENT_LIBRARY_SCHEMA_VERSION
from doxagent.event_library.contracts import DeltaResolution,ResidualDeltaResolution,DeltaItem
from doxagent.persistent_runtime_v2.repository import SQLitePersistentRuntimeV2Repository
assert EVENT_LIBRARY_SCHEMA_VERSION==6 and 'KEEP_PENDING' not in DeltaResolution.__members__
assert ResidualDeltaResolution(delta_id='D1',resolution='KEEP_PENDING').resolution.value=='DROP_INVALID'
with tempfile.TemporaryDirectory() as directory:
    root=Path(directory)
    native=EventLibraryRepository(root/'events.sqlite3')
    runtime=SQLitePersistentRuntimeV2Repository(root/'runtime.sqlite3')
    with native._read() as db:
        assert db.execute('PRAGMA user_version').fetchone()[0]==6
        assert 'attempt_no' in {r[1] for r in db.execute('PRAGMA table_info(delta_items)')}
    with runtime._connect() as db:
        assert {'o2_disposition','o2_retry_period_id'} <= {r[1] for r in db.execute('PRAGMA table_info(runtime_v2_candidates)')}
print('O2 imports, compatibility and isolated schema smoke passed')
'''.replace('MODULES',repr([p.removeprefix('src/').removesuffix('.py').replace('/','.') for p in names]))
payload=dict(commit=commit,files=files,roles=roles,owner=base64.b64encode((ROOT/'scripts/ops/storage_release.py').read_bytes()).decode(),smoke='exec('+repr(smoke)+')')
encoded={name:base64.b64encode(data).decode() for name,data in {
    'release.py':(HERE/'release.py').read_bytes(),
    'payload.private.json':json.dumps(payload).encode(),
    'cleanup.py':(ROOT/'scripts/ops/o2_finite_cleanup.py').read_bytes(),
    'storage_release.py':(ROOT/'scripts/ops/storage_release.py').read_bytes(),
}.items()}
directory='/var/lib/doxagent/releases/o2-finite-'+commit[:12]
upload='import base64,json,os,sys;from pathlib import Path;os.umask(0o077);p=Path('+repr(directory)+');p.mkdir(exist_ok=True);d=json.load(sys.stdin);[(p/n).write_bytes(base64.b64decode(v)) for n,v in d.items()];print(p)'
print(run(['ssh','doxagent-sg','sudo python3 -c '+__import__('shlex').quote(upload)],input=json.dumps(encoded)))
(HERE/'release-root.txt').write_text(directory+'\n')
