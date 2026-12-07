"""Run finite O2 cleanup with the canonical release lock and stopped Scheduler.

Dry-run reads the running container; apply uses its exact image/volume without
network access. The existing release owner performs stop/start, not this tool.
"""
import argparse
import json
import subprocess
from datetime import UTC,datetime
from pathlib import Path
import storage_release as release


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root',type=Path,default=release.DEFAULT_ROOT)
    parser.add_argument('--container',default='doxagent-v2-v2-scheduler-1')
    parser.add_argument('--at',required=True)
    parser.add_argument('--highwater',type=int)
    parser.add_argument('--apply',action='store_true')
    parser.add_argument('--receipt',type=Path,required=True)
    args=parser.parse_args()
    if args.apply and args.highwater is None:parser.error('--apply requires the fixed dry-run highwater')
    datetime.fromisoformat(args.at)  # Reject a malformed boundary before acquiring the lock.
    with release.lock(args.root):
        info=json.loads(subprocess.check_output(['docker','inspect',args.container]))[0]
        if args.apply and info['State']['Running']:
            raise ValueError('Use the release owner to drain/stop Scheduler before applying cleanup')
        command=['docker','exec',args.container] if info['State']['Running'] else [
            'docker','run','--rm','--network','none','--volumes-from',args.container,
            '--entrypoint','python',info['Image']]
        if info['State']['Running']:command+=['python']
        command+=['-m','doxagent.persistent_runtime_v2.o2_cleanup','--at',args.at]
        if args.highwater is not None:command+=['--highwater',str(args.highwater)]
        if args.apply:command+=['--apply']
        report=json.loads(subprocess.check_output(command,text=True))
        release.atomic(args.receipt,report)
        print(json.dumps(report,ensure_ascii=False))


if __name__=='__main__':main()
