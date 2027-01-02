"""Narrow cohort delta over each installed role; preserve unrelated production work."""
import hashlib
import json
import subprocess
import sys

import dynamic_ownership_release as release
import index_changes_release_20261230 as delta

BASE='2c48cf0839de76f5146da37da1680bd4e840897b'
COMMON=['biopharma_sixth.py','biopharma_sources.py','biopharma_parsers.py','public_listing.py',
        'corporate_ir/catalog.py','corporate_ir/biopharma.py','corporate_ir/parsers.py','source_catalog.json']


def transform(role,path,desired):
    if path.endswith('/biopharma_sixth.py'):return desired
    if not path.endswith('/source_catalog.json'):return delta.transform(role,path,desired)
    current=subprocess.check_output(['docker','exec','doxagent-v2-'+role+'-1','cat','/app/'+path])
    before=json.loads(release.git(BASE,path))['sources']
    after=json.loads(desired)['sources'];live=json.loads(current)
    for sid,definition in after.items():
        if definition==before.get(sid):continue
        if sid not in before:
            assert sid not in live['sources'] or live['sources'][sid]==definition
            live['sources'][sid]=definition;continue
        for field,value in definition.items():
            old=before[sid].get(field)
            if value==old:continue
            actual=live['sources'][sid].get(field)
            if actual in (old,value):live['sources'][sid][field]=value
            elif field=='entry_points':live['sources'][sid][field]=list(dict.fromkeys([*actual,*value]))
            elif field=='description' and value.startswith(old):
                addition=value[len(old):]
                if addition not in actual:live['sources'][sid][field]=actual+addition
            else:raise ValueError('Unreviewed source metadata difference: '+role+':'+sid+':'+field)
    return (json.dumps(live,ensure_ascii=False,indent=2)+'\n').encode()


if __name__=='__main__':
    assert hashlib.sha256(delta.OWNER.read_bytes()).hexdigest()==delta.OWNER_SHA
    delta.BASE=BASE;delta.COMMIT=sys.argv[sys.argv.index('--commit')+1]
    original=release.git
    release.git=lambda commit,path:delta.OWNER.read_bytes() if path=='scripts/ops/storage_release.py' else original(commit,path)
    release.ROLES=['v2-api','v2-message-collector','v2-message-bus','v2-content-enrichment','v2-initialization','v2-o4']
    release.FILES_BY_ROLE={role:['src/doxagent/message_bus_v2/'+n for n in COMMON+(['corporate_ir/body.py'] if role=='v2-content-enrichment' else [])] for role in release.ROLES}
    release.COPY_ROOTS=('src/doxagent/message_bus_v2',)
    release.SOURCE_TRANSFORM=transform
    release.main()
    assert hashlib.sha256(delta.OWNER.read_bytes()).hexdigest()==delta.OWNER_SHA
