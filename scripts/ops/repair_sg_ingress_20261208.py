"""Revalidate and remove the expired SG ingress pin; no application restart."""
import argparse
import copy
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


def write(raw):
    # The container binds this inode, so an atomic rename is inappropriate.
    with CONFIG.open('r+b') as f:
        f.write(raw); f.truncate(); f.flush(); os.fsync(f.fileno())


def reload_config(pid):
    code = """import json,urllib.request,yaml
c=yaml.safe_load(open('/opt/doxagent-egress-clash/config.yaml'))
r=urllib.request.Request('http://127.0.0.1:9090/configs?force=true',
 data=json.dumps({'path':'/root/.config/mihomo/config.yaml'}).encode(),method='PUT',
 headers={'Authorization':'Bearer '+c.get('secret',''),'Content-Type':'application/json'})
with urllib.request.urlopen(r,timeout=15) as v: assert v.status==204
"""
    subprocess.run(['nsenter', '-t', str(pid), '-n', 'python3', '-c', code], check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    os.umask(0o077)
    before = CONFIG.read_bytes(); original = yaml.safe_load(before)
    candidate = copy.deepcopy(original)
    target = next(p for p in candidate['proxies'] if p['name']=='doxagent-http-ssrdog-sg1')
    node = next(p for p in original['proxies'] if 'SSRDOG / ' in p['name'] and 'Singapore' in p['name'] and '01' in p['name'])
    assert all(target.get(k)==node.get(k) for k in set(target)|set(node) if k not in {'name','server'})
    old = target['server']; target['server'] = node['server']
    if old == target['server']:
        print(json.dumps({'applied':False,'already_current':True})); return
    assert candidate['listeners']==original['listeners'] and candidate['sub-rules']==original['sub-rules']
    with socket.create_connection((node['server'],int(node['port'])),timeout=4): pass
    with tempfile.TemporaryDirectory(prefix='doxagent-sg-preflight-') as td:
        root=Path(td); binary=root/'mihomo'
        subprocess.run(['docker','cp','doxagent-egress-clash:/mihomo',str(binary)],check=True,capture_output=True)
        binary.chmod(0o700)
        with socket.socket() as sock:
            sock.bind(('127.0.0.1',0)); port=sock.getsockname()[1]
        mini={'mixed-port':port,'allow-lan':False,'bind-address':'127.0.0.1','mode':'rule',
              'ipv6':False,'log-level':'warning','proxies':[target],'rules':['MATCH,'+target['name']]}
        path=root/'test.yaml';path.write_text(yaml.safe_dump(mini,allow_unicode=True))
        with (root/'test.log').open('wb') as log:
            process=subprocess.Popen([str(binary),'-d',str(root/'data'),'-f',str(path)],stdout=log,stderr=log)
            try:
                for _ in range(40):
                    assert process.poll() is None, 'preflight exited'
                    try:
                        with socket.create_connection(('127.0.0.1',port),timeout=.1): break
                    except OSError:time.sleep(.1)
                opener=urllib.request.build_opener(urllib.request.ProxyHandler({'https':f'http://127.0.0.1:{port}'}))
                for _ in range(3):
                    with opener.open('https://www.gstatic.com/generate_204',timeout=10) as response:assert response.status==204
                with opener.open('https://api.ipify.org',timeout=10) as response:exit_ip=response.read(64).decode()
            finally:
                process.terminate()
                try:process.wait(timeout=3)
                except subprocess.TimeoutExpired:process.kill();process.wait(timeout=3)
    raw=yaml.safe_dump(candidate,allow_unicode=True,sort_keys=False).encode()
    subprocess.run(['docker','exec','-i','doxagent-egress-clash','/mihomo','-t','-f','/dev/stdin'],input=raw,check=True,capture_output=True)
    receipt={'before_sha256':hashlib.sha256(before).hexdigest(),'after_sha256':hashlib.sha256(raw).hexdigest(),
             'old_ingress':old,'new_ingress':target['server'],'exit_ip':exit_ip,'https_204_count':3,'applied':False}
    if args.apply:
        directory=Path('/var/lib/doxagent/releases/sg-ingress-repair-20261208');directory.mkdir(mode=0o700,exist_ok=True)
        backup=directory/'config.before.private.yaml'
        if backup.exists():raise RuntimeError('existing receipt: inspect before another mutation')
        backup.write_bytes(before)
        assert CONFIG.read_bytes()==before,'configuration changed concurrently'
        pid=json.loads(subprocess.check_output(['docker','inspect','doxagent-egress-clash']))[0]['State']['Pid']
        try:write(raw);reload_config(pid)
        except BaseException:write(before);reload_config(pid);raise
        receipt['applied']=True
        (directory/'receipt.json').write_text(json.dumps(receipt,indent=2))
    print(json.dumps(receipt))


if __name__=='__main__':main()
