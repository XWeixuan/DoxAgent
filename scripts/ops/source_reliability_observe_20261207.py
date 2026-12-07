"""Host-side one-shot observation; no daemon, scheduler or browser changes."""
import json
import pathlib
import subprocess
import sys
from collections import Counter

directory=pathlib.Path('/var/lib/doxagent/releases/source-reliability-20261207')
label=sys.argv[1]
if not label.replace('-','').isalnum():raise ValueError('invalid snapshot label')
code=subprocess.check_output(['git','-C','/home/ubuntu/doxagent','show',
    'origin/main:scripts/ops/source_reliability_snapshot_20261207.py'])
raw=subprocess.check_output(['sudo','docker','exec','-i','doxagent-v2-v2-message-collector-1','python','-'],input=code)
subprocess.run(['sudo','mkdir','-p',str(directory)],check=True)
subprocess.run(['sudo','chmod','700',str(directory)],check=True)
subprocess.run(['sudo','tee',str(directory/(label+'.json'))],input=raw,stdout=subprocess.DEVNULL,check=True)
data=json.loads(raw)
bar=[h for h in data['heads'] if h['binding'].endswith(':barrons_ticker_news')]
print(json.dumps({'at':data['at'],'barrons':{'statuses':dict(Counter(h['status'] for h in bar)),
 'routes':dict(Counter((h.get('barrons_observation')or{}).get('route') for h in bar)),
 'channel_routes':dict(Counter(d.get('route',(h.get('barrons_observation')or{}).get('route'))
     for h in bar for d in (h.get('barrons_observation')or{}).get('channels',{}).values())),
 'details':[{'binding':h['binding'],'status':h['status'],'attempt':h['last_attempt_at'],
   'latency_ms':h['last_latency_ms'],'route':(h.get('barrons_observation')or{}).get('route'),
   'browser':(h.get('barrons_observation')or{}).get('browser_attempted')} for h in bar]},
 'failures':dict(Counter(h['binding'].split(':',1)[1] for h in data['heads'] if h['status'] in {'failed','partial'})),
 'totals':data['totals']}))
