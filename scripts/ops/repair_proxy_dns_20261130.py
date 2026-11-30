"""Scoped, reversible Mihomo DNS repair; preserves node selection and live Chrome."""
import argparse
import copy
import fcntl
import hashlib
import json
import os
from pathlib import Path
import socket
import subprocess
import tempfile
import time
import urllib.request

import yaml

CONFIG = Path('/opt/doxagent-egress-clash/config.yaml')
RECEIPTS = Path('/var/lib/doxagent/releases/proxy-dns-repair-20261130')
CONTAINER = 'doxagent-egress-clash'
PIN_HOST = '11612bj3-b76c.aws-agent.biz'
PIN_IP = '116.242.224.5'


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def free_port():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


def probe(port, host='127.0.0.1'):
    proxy = f'http://{host}:{port}'
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({'https': proxy}))
    started = time.monotonic()
    with opener.open('https://www.gstatic.com/generate_204', timeout=8) as response:
        assert response.status == 204
    return round(time.monotonic() - started, 3)


def write_in_place(raw):
    # Atomic rename would leave Docker's single-file bind on the old inode.
    with CONFIG.open('r+b') as stream:
        stream.seek(0)
        stream.write(raw)
        stream.truncate()
        stream.flush()
        os.fsync(stream.fileno())


def reload_config(info):
    code = '''import json,urllib.request,yaml
c=yaml.safe_load(open('/opt/doxagent-egress-clash/config.yaml'))
r=urllib.request.Request('http://127.0.0.1:9090/configs?force=true',
 data=json.dumps({'path':'/root/.config/mihomo/config.yaml'}).encode(),method='PUT',
 headers={'Authorization':'Bearer '+c.get('secret',''),'Content-Type':'application/json'})
with urllib.request.urlopen(r,timeout=15) as v: assert v.status==204
print('reload_accepted')'''
    subprocess.run(['nsenter', '-t', str(info['State']['Pid']), '-n', 'python3', '-c', code], check=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    os.umask(0o077)
    RECEIPTS.mkdir(parents=True, exist_ok=True)
    with (RECEIPTS / 'repair.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        before = CONFIG.read_bytes()
        current = yaml.safe_load(before)
        candidate = copy.deepcopy(current)
        candidate['dns']['proxy-server-nameserver'] = [
            'https://dns.alidns.com/dns-query', 'https://dns.pub/dns-query']
        candidate.setdefault('hosts', {})[PIN_HOST] = PIN_IP
        candidate['hosts']['06996bj6-79x5.apt-agent.com'] = PIN_IP
        assert candidate['proxies'] == current['proxies']
        assert candidate['listeners'] == current['listeners']
        assert candidate['sub-rules'] == current['sub-rules']
        info = json.loads(subprocess.check_output(['docker', 'inspect', CONTAINER]))[0]
        with tempfile.TemporaryDirectory(prefix='doxagent-proxy-preflight-') as td:
            root = Path(td)
            binary = root / 'mihomo'
            subprocess.run(['docker', 'cp', CONTAINER + ':/mihomo', str(binary)], check=True, capture_output=True)
            binary.chmod(0o700)
            proofs = []
            for fragment in ['德国标准 IEPL 专线 1', '德国标准 IEPL 专线 2',
                             '土耳其标准 IEPL 专线 1', 'SSRDOG / 🇸🇬 Singapore丨01']:
                node = next(p for p in candidate['proxies'] if fragment in p['name'])
                port, dns_port = free_port(), free_port()
                dns = copy.deepcopy(candidate['dns'])
                dns['listen'] = f'127.0.0.1:{dns_port}'
                mini = {'mixed-port': port, 'bind-address': '127.0.0.1', 'allow-lan': False,
                        'mode': 'rule', 'ipv6': False, 'log-level': 'warning', 'dns': dns,
                        'hosts': candidate['hosts'], 'proxies': [node], 'rules': ['MATCH,' + node['name']]}
                f = root / 'test.yaml'
                f.write_text(yaml.safe_dump(mini, allow_unicode=True))
                with (root / 'test.log').open('wb') as output:
                    process = subprocess.Popen([str(binary), '-d', str(root / 'data'), '-f', str(f)],
                                               stdout=output, stderr=subprocess.STDOUT)
                    try:
                        for _ in range(40):
                            if process.poll() is not None:
                                raise RuntimeError('preflight_process_failed')
                            try:
                                with socket.create_connection(('127.0.0.1', port), timeout=.1):
                                    break
                            except OSError:
                                time.sleep(.1)
                        proofs.append({'node': node['name'], 'https_204_seconds': probe(port)})
                    finally:
                        process.terminate()
                        try:
                            process.wait(timeout=3)
                        except subprocess.TimeoutExpired:
                            process.kill()
                            process.wait(timeout=3)
            raw = yaml.safe_dump(candidate, allow_unicode=True, sort_keys=False).encode()
            receipt = {'before_sha256': digest(before), 'candidate_sha256': digest(raw),
                       'temporary_ingress_pin': {PIN_HOST: PIN_IP},
                       'pin_requires_revalidation': True, 'preflight': proofs, 'applied': False}
            if args.apply:
                backup = RECEIPTS / 'config.before.private.yaml'
                if not backup.exists():
                    backup.write_bytes(before)
                candidate_path = RECEIPTS / 'config.candidate.private.yaml'
                candidate_path.write_bytes(raw)
                checked = subprocess.run(['docker', 'exec', '-i', CONTAINER, '/mihomo',
                                          '-t', '-f', '/dev/stdin'], input=raw, capture_output=True)
                if checked.returncode:
                    raise RuntimeError('candidate_config_validation_failed')
                assert CONFIG.read_bytes() == before, 'configuration_changed_concurrently'
                try:
                    write_in_place(raw)
                    reload_config(info)
                    host = next(iter(info['NetworkSettings']['Networks'].values()))['IPAddress']
                    receipt['listeners'] = [{'port': p, 'https_204_seconds': probe(p, host)}
                                            for p in [18080, 18081, 18082, 18083, 18084, 18085]]
                except BaseException:
                    write_in_place(before)
                    reload_config(info)
                    raise
                receipt['applied'] = True
            (RECEIPTS / 'receipt.json').write_text(json.dumps(receipt, ensure_ascii=False, indent=2))
            print(json.dumps(receipt))


if __name__ == '__main__':
    main()
