"""Build/deploy reviewed Runtime files on the exact live Scheduler base."""
import copy
import hashlib
import importlib.util
import json
import shlex
import subprocess
import sys
import time
from pathlib import Path

root = Path('/var/lib/doxagent/releases')
source = Path('/tmp/doxagent-runtime-clock-20261207')
plan = json.loads((source / 'plan.json').read_text())
spec = importlib.util.spec_from_file_location('owner', root / 'storage_release.py')
owner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(owner)
with owner.lock(root):
    state = json.loads((root / 'state.json').read_text())
    directory = root / ('runtime-clock-' + plan['commit'][:12])
    directory.mkdir(exist_ok=True)
    base = state['components']['v2-scheduler']['current']['image']
    if '--deploy' in sys.argv:
        manifest = json.loads((directory / 'manifest.private.json').read_text())
        assert base == manifest['baseline'], 'Scheduler changed after candidate build'
        owner.reconcile = lambda *_: {'deferred': 'existing owner timer handles cleanup'}
        result = owner.deploy(root, state, manifest)
        owner.atomic(directory / 'deployed.json', dict(at=time.time(), result=result))
    else:
        before = 'import hashlib,json,pathlib;p=' + repr(list(plan['hashes'])) + ';print(json.dumps({s:hashlib.sha256((pathlib.Path("/app")/s).read_bytes().replace(bytes([13,10]),bytes([10]))).hexdigest() for s in p}))'
        observed = json.loads(owner.run(['docker', 'run', '--rm', '--network', 'none', '--entrypoint', 'python', base, '-c', before]))
        assert observed == plan['before'], 'unreviewed source drift'
        subprocess.run(['docker', 'tag', base, 'doxagent-runtime-clock:base'], check=True)
        check = 'import hashlib;from doxagent.codex_worker.w3_harness import require_native;require_native("/opt/doxagent/codex-runtime/codex");h=' + repr(plan['hashes']) + ';assert all(hashlib.sha256(open("/app/"+p,"rb").read()).hexdigest()==s for p,s in h.items())'
        recipe = ['FROM doxagent-runtime-clock:base', 'USER root']
        for path, digest in plan['hashes'].items():
            assert hashlib.sha256((source / path).read_bytes()).hexdigest() == digest
            recipe.append('COPY --chmod=0644 ' + path + ' /app/' + path)
        recipe += ['RUN python -m compileall -q --invalidation-mode checked-hash ' + ' '.join(shlex.quote('/app/' + path) for path in plan['hashes']), 'RUN python -c ' + shlex.quote(check)]
        (source / 'Dockerfile').write_text('\n'.join(recipe) + '\n')
        tag = 'doxagent-runtime-clock:' + plan['commit'][:12]
        owner.guarded_build(['docker', 'build', '-t', tag, str(source)], cwd=source)
        image = owner.run(['docker', 'image', 'inspect', '--format', '{{.Id}}', tag])
        state.setdefault('owned_images', []).append(image)
        state.setdefault('candidates', []).append(dict(image=image, expires=time.time() + 48 * 3600))
        candidate = copy.deepcopy(json.loads((root / 'compose.current.json').read_text())['services']['v2-scheduler'])
        candidate['image'] = image
        candidate.setdefault('environment', {})['DOXAGENT_BUILD_COMMIT'] = plan['commit']
        candidate['checks'] = [['docker', 'exec', 'doxagent-v2-v2-scheduler-1', 'python', '-c', check]]
        manifest = dict(commit=plan['commit'], baseline=base, compose_command=state['compose_base_command'], components={'v2-scheduler': candidate})
        owner.atomic(root / 'state.json', state)
        owner.atomic(directory / 'manifest.private.json', manifest)
        owner.atomic(directory / 'build.json', dict(baseline=base, image=image, hashes=plan['hashes']))
    print(json.dumps(dict(directory=str(directory))), flush=True)
