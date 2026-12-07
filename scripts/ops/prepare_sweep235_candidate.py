"""Build reviewed 23h overlays on each actual role base; never deploy or restart."""

import argparse
import copy
import hashlib
import importlib.util
import json
import shlex
import shutil
import subprocess
import time
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--input', type=Path, required=True)
    parser.add_argument('--root', type=Path, default=Path('/var/lib/doxagent/releases'))
    args = parser.parse_args()
    source = args.input.resolve(strict=True)
    plan = json.loads((source / 'candidate-build-input.json').read_text())
    spec = importlib.util.spec_from_file_location('owner', args.root / 'storage_release.py')
    owner = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(owner)
    with owner.lock(args.root):
        state = json.loads((args.root / 'state.json').read_text())
        config = json.loads((args.root / 'compose.current.json').read_text())
        directory = args.root / ('sweep235-candidate-' + plan['commit'][:12])
        directory.mkdir(exist_ok=True)
        manifest = dict(commit=plan['commit'], compose_command=state['compose_base_command'],
                        components={}, baselines={}, prepared_only=True)
        receipt = dict(commit=plan['commit'], deployed=False, roles={}, created_at=time.time())
        images = {}
        for role, paths in plan['roles'].items():
            container = 'doxagent-v2-' + role + '-1'
            info = json.loads(owner.run(['docker', 'inspect', container]))[0]
            baseline = info['Image']
            assert baseline == state['components'][role]['current']['image'], role + ' owner drift'
            manifest['baselines'][role] = baseline
            context = directory / role
            context.mkdir(exist_ok=True)
            hashes = {}
            if paths:
                # Read-only against the immutable actual image, including stopped Scheduler.
                before = 'import pathlib,json,hashlib;paths=' + repr(paths) + ';print(json.dumps({p:hashlib.sha256((pathlib.Path("/app")/p).read_bytes().replace(bytes([13,10]),bytes([10]))).hexdigest() if (pathlib.Path("/app")/p).is_file() else None for p in paths}))'
                observed = json.loads(owner.run(['docker', 'run', '--rm', '--network', 'none',
                    '--entrypoint', 'python', baseline, '-c', before]))
                drift = {p: sha for p, sha in observed.items() if sha not in plan['allowed_baselines'][p]}
                if drift:
                    raise ValueError('Review actual production source before overwriting: ' + json.dumps(drift))
                for path in paths:
                    raw = (source / path).read_bytes()
                    assert hashlib.sha256(raw).hexdigest() == plan['hashes'][path], path
                    target = context / path
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(raw)
                    hashes[path] = plan['hashes'][path]
            key = (baseline, tuple(paths))
            if key not in images:
                base = 'doxagent-sweep235:base-' + baseline[7:19]
                subprocess.run(['docker', 'tag', baseline, base], check=True)
                recipe = []
                if paths:
                    recipe += ['FROM ' + plan['sdk_image'] + ' AS approved_ibapi']
                recipe += ['FROM ' + base, 'USER root',
                    'LABEL doxagent.owner=doxagent doxagent.role=application',
                    'LABEL org.opencontainers.image.revision=' + plan['commit']]
                if paths:
                    recipe += ['RUN uv pip uninstall --python /app/.venv/bin/python ibapi',
                        'COPY --from=approved_ibapi /app/.venv/lib/python3.11/site-packages/ibapi /app/.venv/lib/python3.11/site-packages/ibapi',
                        'COPY --from=approved_ibapi /app/.venv/lib/python3.11/site-packages/ibapi-1053.1.dist-info /app/.venv/lib/python3.11/site-packages/ibapi-1053.1.dist-info',
                        'RUN uv pip install --python /app/.venv/bin/python protobuf==7.36.2 && uv pip check --python /app/.venv/bin/python']
                    recipe += ['COPY --chmod=0644 ' + p + ' /app/' + p for p in paths]
                    files = [shlex.quote('/app/' + p) for p in paths if p.endswith('.py')]
                    recipe += ['RUN python -m compileall -q --invalidation-mode checked-hash ' + ' '.join(files)]
                    check = 'import hashlib,importlib.metadata as m;from ibapi.order import Order;import doxagent.persistent_runtime_v2.selection;import doxagent.trade_execution.executor;assert hasattr(Order(),"includeEarly");assert m.version("ibapi")=="1053.1";assert m.version("protobuf")=="7.36.2";expected=' + repr(hashes) + ';assert all(hashlib.sha256(open("/app/"+p,"rb").read()).hexdigest()==sha for p,sha in expected.items())'
                    if role in {'codex-worker', 'v2-scheduler'}:
                        check += ';from doxagent.codex_worker.w3_harness import require_native;require_native("/opt/doxagent/codex-runtime/codex")'
                    recipe += ['RUN python -c ' + shlex.quote(check)]
                else:
                    shutil.copytree(source / 'web', context / 'web', dirs_exist_ok=True)
                    recipe += ['COPY --chmod=0755 web/ /usr/share/nginx/html/']
                recipe += ['USER ' + (info['Config'].get('User') or 'root')]
                (context / 'Dockerfile').write_text('\n'.join(recipe) + '\n')
                tag = 'doxagent-sweep235:' + plan['commit'][:12] + '-' + role
                owner.guarded_build(['docker', 'build', '-t', tag, str(context)], cwd=context)
                image = owner.run(['docker', 'image', 'inspect', '--format', '{{.Id}}', tag])
                images[key] = image
                state.setdefault('owned_images', []).append(image)
                state.setdefault('candidates', []).append(dict(image=image, expires=time.time()+48*3600))
                owner.atomic(args.root / 'state.json', state)
            candidate = copy.deepcopy(config['services'][role])
            candidate['image'] = images[key]
            candidate.setdefault('environment', {})['DOXAGENT_BUILD_COMMIT'] = plan['commit']
            manifest['components'][role] = candidate
            receipt['roles'][role] = dict(image=images[key], baseline=baseline, hashes=hashes)
            owner.atomic(directory / 'build.json', receipt)
        owner.atomic(directory / 'manifest.private.json', manifest)
        print(json.dumps(receipt), flush=True)


if __name__ == '__main__':
    main()
