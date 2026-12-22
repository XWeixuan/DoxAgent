"""Summarize frozen acceptance evidence without any production access."""
import hashlib
import json
from collections import Counter
from datetime import datetime
from pathlib import Path

root = Path(__file__).parent
def read(name):
    return json.loads((root / name).read_text(encoding='utf-8-sig'))
def peaks(times):
    times.sort()
    out = {}
    for width in (1,10,60):
        left = peak = 0
        for right, value in enumerate(times):
            while value - times[left] >= width:
                left += 1
            peak = max(peak, right-left+1)
        out[str(width)] = peak
    return out
front = read('peak-front-final.json')
by_id = {r['article_key']: r for r in front['rows']}
w4 = read('w4n-peak.json')
passed = [r for r in w4['results'] if r.get('result',{}).get('decision') == 'PASS']
universe = json.loads((root.parents[2]/'src/doxagent/nwd/securities.json').read_text(encoding='utf-8'))
symbols = {r['symbol'] for r in universe['securities']}
summary = dict(
    final_universe=dict(version=universe['version'], eligible=len(symbols), unclassified=164),
    windows=[{k:v for k,v in read(name).items() if k != 'rows'}
             for name in ('hour-front.json','peak-front-final.json')],
    hourly_front=dict(Counter(r['observed_at'][:13] for r in front['rows'] if r['outcome']=='PASS')),
    hourly_w4_pass=dict(Counter(by_id[r['article_key']]['observed_at'][:13] for r in passed)),
    w4_pass_peak=peaks([datetime.fromisoformat(by_id[r['article_key']]['observed_at']).timestamp() for r in passed]),
    w4=dict(evaluated=195, passed=len(passed), errors=sum('error' in r for r in w4['results']),
            invalid_final_targets=[r['result']['target_ticker'] for r in passed if r['result']['target_ticker'] not in symbols]),
    bus=[{k:v for k,v in read(name).items() if k not in {'diagnostic','storage'}}
         for name in ('bus-baseline.json','bus-installed.json','bus-enabled-final.json')],
    production_off={k:v for k,v in read('production-final.json').items() if k not in {'roles','stats'}},
    input_sha256={name:hashlib.sha256((root/name).read_bytes()).hexdigest()
                  for name in ('hour-articles.json','peak-articles.json')},
)
(root/'summary.json').write_text(json.dumps(summary,ensure_ascii=False,indent=2),encoding='utf-8')
print(json.dumps(summary,ensure_ascii=True))
