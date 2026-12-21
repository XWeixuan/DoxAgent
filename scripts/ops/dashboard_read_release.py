"""Narrow dashboard overlay using the live canonical release owner and role bases.

No source tree rebuild, data migration, or replacement of the canonical owner.
The archive contains the accepted frontend dist and the single read-calendar file.
"""
import argparse
import copy
import hashlib
import importlib.util
import json
from pathlib import Path
import subprocess
import tarfile


ROOT = Path('/var/lib/doxagent/releases')
CALENDAR = 'src/doxagent/v2_read/calendar.py'


def output(args):
    return subprocess.check_output(args, text=True).strip()


def inventory():
    return {row['Name']: {'id': row['Id'], 'image': row['Image']} for row in
            json.loads(output(['docker', 'inspect', *output(['docker', 'ps', '-aq']).split()]))
            if row['Name'].startswith('/doxagent-v2-')}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=['build', 'deploy'])
    parser.add_argument('--commit', required=True)
    parser.add_argument('--archive', type=Path)
    parser.add_argument('--component', action='append', choices=['v2-api', 'v2-web'])
    args = parser.parse_args()
    assert len(args.commit) == 40 and all(c in '0123456789abcdef' for c in args.commit)
    spec = importlib.util.spec_from_file_location('live_owner', ROOT / 'storage_release.py')
    owner = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(owner)
    directory = ROOT / ('dashboard-read-' + args.commit[:12])
    directory.mkdir(mode=0o700, exist_ok=True)
    with owner.lock(ROOT):
        state = json.loads((ROOT / 'state.json').read_text())
        if args.action == 'build':
            assert args.archive and args.archive.is_file()
            context = directory / 'inputs'
            context.mkdir(exist_ok=True)
            with tarfile.open(args.archive) as archive:
                for member in archive.getmembers():
                    assert not member.issym() and not member.islnk()
                    assert (context / member.name).resolve().is_relative_to(context.resolve())
                archive.extractall(context)
            config = json.loads((ROOT / 'compose.current.json').read_text())
            manifest = dict(commit=args.commit, compose_command=state['compose_base_command'],
                            components={}, baselines={}, hashes={}, before=inventory())
            for role in args.component or ('v2-api', 'v2-web'):
                name = 'doxagent-v2-' + role + '-1'
                info = json.loads(output(['docker', 'inspect', name]))[0]
                assert info['Image'] == state['components'][role]['current']['image']
                manifest['baselines'][role] = info['Image']
                base = 'doxagent-v2:dashboard-base-' + role + '-' + info['Image'][7:19]
                subprocess.run(['docker', 'tag', info['Image'], base], check=True)
                recipe = ['FROM ' + base, 'USER root',
                          'LABEL org.opencontainers.image.revision=' + args.commit]
                if role == 'v2-api':
                    digest = hashlib.sha256((context / CALENDAR).read_bytes()).hexdigest()
                    recipe += ['COPY --chmod=0644 ' + CALENDAR + ' /app/' + CALENDAR,
                               'RUN python -m compileall -q --invalidation-mode checked-hash /app/' + CALENDAR]
                    check_code = ('import hashlib;from datetime import datetime;'
                                  'from doxagent.v2_read.calendar import PageCalendar;'
                                  'assert hashlib.sha256(open("/app/' + CALENDAR + '","rb").read()).hexdigest()=="' + digest + '";'
                                  'assert PageCalendar().period("CURRENT_TRADING_DAY",datetime.fromisoformat("2026-12-07T10:00:00+00:00"))["current"]["trading_days"]==["2026-12-06","2026-12-07"];'
                                  'assert PageCalendar().period("CURRENT_TRADING_DAY",datetime.fromisoformat("2026-12-17T02:41:38+00:00"))["current"]["trading_days"]==["2026-12-16"]')
                    checks = [['docker', 'exec', name, 'python', '-c', check_code]]
                    manifest['hashes'][role] = {CALENDAR: digest}
                else:
                    recipe += ['COPY dist/ /usr/share/nginx/html/',
                               'RUN find /usr/share/nginx/html -type d -exec chmod 755 {} + && find /usr/share/nginx/html -type f -exec chmod 644 {} +']
                    checks = [['docker', 'exec', name, '/usr/local/bin/doxagent-web-healthcheck']]
                    manifest['hashes'][role] = {str(p.relative_to(context / 'dist')): hashlib.sha256(p.read_bytes()).hexdigest()
                                                for p in (context / 'dist').rglob('*') if p.is_file()}
                recipe += ['USER ' + (info['Config'].get('User') or 'root')]
                dockerfile = directory / (role + '.Dockerfile')
                dockerfile.write_text('\n'.join(recipe) + '\n')
                tag = 'doxagent-v2:dashboard-read-' + args.commit[:12] + '-' + role
                subprocess.run(['docker', 'build', '-f', str(dockerfile), '-t', tag, str(context)], check=True)
                candidate = copy.deepcopy(config['services'][role])
                candidate.update(image=output(['docker', 'image', 'inspect', '--format', '{{.Id}}', tag]), checks=checks,
                                 schema=state['components'][role]['current'].get('schema'))
                manifest['components'][role] = candidate
            owner.atomic(directory / 'manifest.private.json', manifest)
            print(json.dumps(dict(commit=args.commit, images={k: v['image'] for k, v in manifest['components'].items()})))
        else:
            manifest = json.loads((directory / 'manifest.private.json').read_text())
            for role, baseline in manifest['baselines'].items():
                actual = json.loads(output(['docker', 'inspect', 'doxagent-v2-' + role + '-1']))[0]['Image']
                assert actual in {baseline, manifest['components'][role]['image']}, 'base changed: ' + role
            for name in ('state.json', 'compose.current.json'):
                (directory / (name + '.before.private')).write_bytes((ROOT / name).read_bytes())
            # Unrelated retirement remains owned by its existing host maintenance.
            owner.reconcile = lambda *_: {'deferred': 'unrelated host maintenance'}
            owner.deploy(ROOT, state, manifest)
            receipt = dict(commit=args.commit, before=manifest['before'], after=inventory(), hashes=manifest['hashes'])
            owner.atomic(directory / 'deployed.json', receipt)
            print(json.dumps(dict(commit=args.commit, changed=[k for k, v in receipt['after'].items()
                             if k in receipt['before'] and receipt['before'][k] != v])))


if __name__ == '__main__':
    main()
