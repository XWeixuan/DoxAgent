"""Add one isolated HTTP listener, preserving every existing browser/SSH selector."""
import argparse
import copy
import json
import os
from pathlib import Path
import subprocess
import urllib.request
import yaml


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--apply',action='store_true')
    parser.add_argument('--server-address',required=True,help='Validated local DNS ingress; preserve original TLS SNI')
    args=parser.parse_args()
    os.umask(0o077)
    path=Path('/opt/doxagent-egress-clash/config.yaml');before=path.read_bytes();c=yaml.safe_load(before)
    node=next(p for p in c['proxies'] if 'SSRDOG / ' in p['name'] and 'Singapore' in p['name'] and '01' in p['name'])
    candidate=copy.deepcopy(c)
    clone=copy.deepcopy(node);clone.update(name='doxagent-http-ssrdog-sg1',server=args.server_address)
    candidate['proxies'].append(clone)
    listener={'name':'sg-standard-1','type':'http','port':18086,'listen':'0.0.0.0','rule':'doxagent-egress-sg-standard-1'}
    if any(l.get('port')==18086 for l in c['listeners']):raise RuntimeError('port already configured')
    candidate['listeners'].append(listener)
    candidate['sub-rules']['doxagent-egress-sg-standard-1']=['MATCH,'+clone['name']]
    raw=yaml.safe_dump(candidate,allow_unicode=True,sort_keys=False).encode()
    subprocess.run(['docker','exec','-i','doxagent-egress-clash','/mihomo','-t','-f','/dev/stdin'],input=raw,check=True,capture_output=True)
    assert candidate['listeners'][:-1]==c['listeners'] and candidate['proxies'][:-1]==c['proxies']
    assert all(candidate['sub-rules'][k]==v for k,v in c['sub-rules'].items())
    if not args.apply:print(json.dumps({'new_port':18086,'node':node['name'],'existing_listeners_preserved':True}));return
    receipt=Path('/var/lib/doxagent/releases/sg-http-route-20261130');receipt.mkdir(mode=0o700,exist_ok=True)
    backup=receipt/'config.before.private.yaml'
    if backup.exists():raise RuntimeError('existing receipt; inspect instead of overwriting')
    backup.write_bytes(before)
    assert path.read_bytes()==before
    with path.open('r+b') as f:f.write(raw);f.truncate();f.flush();os.fsync(f.fileno())
    pid=json.loads(subprocess.check_output(['docker','inspect','doxagent-egress-clash']))[0]['State']['Pid']
    code="""import json,urllib.request,yaml
c=yaml.safe_load(open('/opt/doxagent-egress-clash/config.yaml'))
r=urllib.request.Request('http://127.0.0.1:9090/configs?force=true',data=json.dumps({'path':'/root/.config/mihomo/config.yaml'}).encode(),method='PUT',headers={'Authorization':'Bearer '+c.get('secret',''),'Content-Type':'application/json'})
with urllib.request.urlopen(r,timeout=15) as v:assert v.status==204
"""
    try:subprocess.run(['nsenter','-t',str(pid),'-n','python3','-c',code],check=True)
    except Exception:
        with path.open('r+b') as f:f.write(before);f.truncate();f.flush();os.fsync(f.fileno())
        subprocess.run(['nsenter','-t',str(pid),'-n','python3','-c',code],check=True);raise
    result={'new_port':18086,'existing_listeners_preserved':True,'no_container_restart':True}
    (receipt/'receipt.json').write_text(json.dumps(result));print(json.dumps(result))


if __name__=='__main__':main()
