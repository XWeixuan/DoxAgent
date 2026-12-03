"""Overlay only the W1 provider swap onto accepted API/Scheduler images."""
import argparse
import copy
import hashlib
import importlib.util
import io
import json
import os
import shlex
import subprocess
import tarfile
import time
from pathlib import Path

ROOT = Path('/var/lib/doxagent/releases')
REPO = Path('/home/ubuntu/doxagent')
FILES = ['src/doxagent/settings.py', 'src/doxagent/persistent_runtime_v2/factory.py',
         'src/doxagent/persistent_runtime_v2/openrouter.py']
ROLES = ['v2-api', 'v2-scheduler']


def call(*args):
    return subprocess.check_output(args)


def git(*args):
    return call('sudo', '-u', 'ubuntu', 'git', '-C', str(REPO), *args)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['build', 'deploy'])
    parser.add_argument('commit')
    args = parser.parse_args(); os.umask(0o077)
    directory = ROOT / ('w1-haiku-' + args.commit[:12]); directory.mkdir(exist_ok=True)
    owner = directory / 'owner.py'; owner.write_bytes(git('show', args.commit + ':scripts/ops/storage_release.py'))
    spec = importlib.util.spec_from_file_location('owner', owner)
    release = importlib.util.module_from_spec(spec); spec.loader.exec_module(release)
    with release.lock(ROOT):
        state = json.loads((ROOT / 'state.json').read_bytes())
        config = json.loads((ROOT / 'compose.current.json').read_bytes())
        if args.action == 'build':
            patch = git('diff', args.commit + '^', args.commit, '--', *FILES)
            assert patch, 'missing reviewed source patch'
            manifest = dict(commit=args.commit, compose_command=state['compose_base_command'], components={}, baseline={})
            receipt = dict(commit=args.commit, roles={})
            for role in ROLES:
                container = 'doxagent-v2-' + role + '-1'
                info = json.loads(call('docker', 'inspect', container))[0]
                assert info['Image'] == state['components'][role]['current']['image']
                context = directory / role; context.mkdir(exist_ok=True)
                for path in FILES:
                    raw = call('docker', 'cp', container + ':/app/' + path, '-')
                    with tarfile.open(fileobj=io.BytesIO(raw)) as archive:
                        content = archive.extractfile(archive.getmembers()[0]).read()
                    target = context / path; target.parent.mkdir(parents=True, exist_ok=True); target.write_bytes(content)
                (context / 'change.patch').write_bytes(patch)
                subprocess.run(['git', 'apply', '--check', 'change.patch'], cwd=context, check=True)
                subprocess.run(['git', 'apply', 'change.patch'], cwd=context, check=True)
                hashes = {p: hashlib.sha256((context / p).read_bytes()).hexdigest() for p in FILES}
                check = 'import hashlib;expected=' + repr(hashes) + ';assert all(hashlib.sha256(open("/app/"+p,"rb").read()).hexdigest()==h for p,h in expected.items())'
                base = 'doxagent-w1-haiku:base-' + info['Image'][7:19]
                subprocess.run(['docker', 'tag', info['Image'], base], check=True)
                recipe = ['FROM ' + base, 'USER root'] + ['COPY --chmod=0644 ' + p + ' /app/' + p for p in FILES]
                recipe += ['RUN python -m compileall -q --invalidation-mode checked-hash ' + ' '.join('/app/' + p for p in FILES),
                           'USER ' + (info['Config'].get('User') or 'root'), 'RUN python -c ' + shlex.quote(check)]
                (context / 'Dockerfile').write_text('\n'.join(recipe) + '\n')
                tag = 'doxagent-w1-haiku:' + args.commit[:12] + '-' + role
                subprocess.run(['docker', 'build', '-t', tag, str(context)], check=True)
                image = call('docker', 'image', 'inspect', '--format', '{{.Id}}', tag).decode().strip()
                candidate = copy.deepcopy(config['services'][role]); candidate['image'] = image
                candidate.setdefault('environment', {})['DOXAGENT_PERSISTENT_RUNTIME_V2_W1_HAIKU_PRIMARY'] = 'true'
                candidate['checks'] = [['docker', 'exec', container, 'python', '-c', check]]
                manifest['components'][role] = candidate; manifest['baseline'][role] = info['Image']
                receipt['roles'][role] = dict(image=image, base=info['Image'], hashes=hashes)
                state.setdefault('owned_images', []).append(image)
                state.setdefault('candidates', []).append(dict(image=image, expires=time.time()+48*3600))
            release.atomic(ROOT / 'state.json', state)
            release.atomic(directory / 'manifest.private.json', manifest)
            release.atomic(directory / 'build.json', receipt)
        else:
            manifest = json.loads((directory / 'manifest.private.json').read_bytes())
            for role, base in manifest['baseline'].items():
                assert json.loads(call('docker', 'inspect', 'doxagent-v2-' + role + '-1'))[0]['Image'] == base, 'role changed during build'
            for name in ('state.json', 'compose.current.json'):
                (directory / (name + '.before.private')).write_bytes((ROOT / name).read_bytes())
            # Let the normal resource timer perform unrelated retirement.
            release.reconcile = lambda *_: {'deferred': 'normal resource timer'}
            release.deploy(ROOT, state, manifest)
            receipt = dict(commit=args.commit, roles=ROLES, at=time.time())
            release.atomic(directory / 'deploy.json', receipt)
        print(json.dumps(receipt), flush=True)


if __name__ == '__main__':
    main()
