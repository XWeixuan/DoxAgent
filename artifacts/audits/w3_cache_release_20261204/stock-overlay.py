import hashlib,io,subprocess,sys,tarfile
import dynamic_ownership_release as release
role='codex-worker';path='src/doxagent/codex_worker/w3_ready.py'
release.ROLES=[role];release.FILES_BY_ROLE={role:[path]}
if sys.argv[1]=='build':
 raw=subprocess.check_output(['docker','cp','doxagent-v2-codex-worker-1:/app/'+path,'-'])
 with tarfile.open(fileobj=io.BytesIO(raw)) as packet:actual=packet.extractfile(packet.getmembers()[0]).read()
 assert hashlib.sha256(actual).digest()==hashlib.sha256(release.git('41cc6d0d4598d984f1b1e2074397c6e77f59a00d',path)).digest(),'review Worker file drift'
release.main()
