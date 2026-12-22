"""Host-side isolated evaluation launcher; credentials only enter ephemeral stdin."""
import json
import subprocess
import sys

container = 'doxagent-v2-v2-scheduler-1'
inspect = json.loads(subprocess.check_output(['docker', 'inspect', container]))[0]
environment = dict(s.split('=', 1) for s in inspect['Config']['Env'])
key = environment.get('OPENAI_API_KEY')
if not key:
    print(json.dumps({'error': 'production OpenAI API credential not configured'}))
    sys.exit(1)
window = sys.argv[1] if len(sys.argv) > 1 else 'hour'
bootstrap = ('import os,runpy\nos.environ["OPENAI_API_KEY"]=' + repr(key) +
             '\nos.environ["NWD_EVALUATION_WINDOW"]=' + repr(window) +
             '\nrunpy.run_path("/opt/nwd/scripts/nwd/evaluate_w4n.py",run_name="__main__")\n')
args = ['docker','run','--rm','-i','--name','nwd-isolated-w4n','--memory','512m','--cpus','0.5',
        '--read-only','--tmpfs','/tmp:rw,size=128m',
        '-v','/tmp/nwd-development-20261222:/opt/nwd:ro',
        '-v','/tmp/nwd-development-20261222/src/doxagent/nwd:/app/src/doxagent/nwd:ro',
        '-v','/tmp/nwd-development-20261222/src/doxagent/codex_worker/schema.py:/app/src/doxagent/codex_worker/schema.py:ro',
        '-e','PYTHONPATH=/app/src','--entrypoint','python',
        'sha256:c716e003fd0430052031d904bd7ede70dbc99bfc49a5406544d044394db73315','-']
result = subprocess.run(args, input=bootstrap, text=True, capture_output=True)
print(result.stdout, end='')
if result.returncode:
    print(result.stderr, file=sys.stderr)
sys.exit(result.returncode)
