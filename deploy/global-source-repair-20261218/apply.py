"""Apply only hash-checked changes to the observed production collector image."""
import hashlib
import json
import sys
from pathlib import Path

root = Path(sys.argv[1] if len(sys.argv) > 1 else '/app/src/doxagent/message_bus_v2')
for patch in json.loads(Path(__file__).with_name('patches.json').read_text()):
    path = root / patch['file']
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != patch['before_sha256']:
        raise RuntimeError('Unexpected deployed source: ' + patch['file'])
    value = raw.decode().replace('\r\n', '\n')
    for change in patch['replacements']:
        if value.count(change['before']) != 1:
            raise RuntimeError('Patch context changed: ' + patch['file'])
        value = value.replace(change['before'], change['after'])
    compile(value, str(path), 'exec')
    path.write_text(value)
    print('Patched', patch['file'])
