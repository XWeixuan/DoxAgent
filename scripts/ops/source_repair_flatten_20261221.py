"""One-time, metadata-preserving flatten of a verified accepted role image."""
import hashlib,io,json,shutil,subprocess,tarfile,tempfile
from pathlib import Path

def flatten_accepted(image,live_container):
    old=json.loads(subprocess.check_output(['docker','image','inspect',image]))[0]
    assert json.loads(subprocess.check_output(['docker','inspect',live_container]))[0]['Image']==old['Id']
    tag='doxagent-v2:source-flat-20261221-'+old['Id'][7:19]
    root=Path('/var/lib/doxagent/releases');assert shutil.disk_usage(root).free>old['Size']*4+5*1024**3
    code="import pathlib,hashlib,json; p=pathlib.Path('/app/src'); h=hashlib.sha256(); fs=sorted(x for x in p.rglob('*')if x.is_file()and '__pycache__'not in x.parts and x.suffix!='.pyc'); [(h.update(str(x.relative_to(p)).encode()),h.update(x.read_bytes()))for x in fs]; print(json.dumps([len(fs),h.hexdigest()]))"
    baseline=subprocess.check_output(['docker','exec',live_container,'python','-c',code]).strip()
    directory=root/('source-flat-'+old['Id'][7:19])
    cached=subprocess.run(['docker','image','inspect',tag],capture_output=True,text=True)
    if cached.returncode==0 and (directory/'receipt.json').exists():
        receipt=json.loads((directory/'receipt.json').read_text());flat=json.loads(cached.stdout)[0]
        assert receipt['original']==old['Id'] and receipt['source_digest']==json.loads(baseline)
        assert flat['Config']==old['Config'] and flat['RootFS']['Layers']==[receipt['rootfs_diff_id']]
        return tag
    with tempfile.TemporaryDirectory(dir=root,prefix='source-flat-')as temporary:
        work=Path(temporary);layer=work/'layer.tar'
        cid=subprocess.check_output(['docker','create','--network','none','--entrypoint','/bin/true',old['Id']],text=True).strip()
        try:subprocess.run(['docker','export','-o',str(layer),cid],check=True)
        finally:subprocess.run(['docker','rm','-v',cid],check=True,stdout=subprocess.DEVNULL)
        digest=hashlib.file_digest(layer.open('rb'),'sha256').hexdigest()
        config={'created':old['Created'],'architecture':old['Architecture'],'os':old['Os'],'config':old['Config'],
                'rootfs':{'type':'layers','diff_ids':['sha256:'+digest]},
                'history':[{'created':old['Created'],'created_by':'flatten accepted role filesystem; unchanged image config'}]}
        raw=json.dumps(config,separators=(',',':')).encode();name=hashlib.sha256(raw).hexdigest()+'.json'
        manifest=json.dumps([{'Config':name,'RepoTags':[tag],'Layers':['layer.tar']}]).encode()
        archive=work/'image.tar'
        with tarfile.open(archive,'w')as tar:
            for filename,data in [(name,raw),('manifest.json',manifest)]:
                member=tarfile.TarInfo(filename);member.size=len(data);member.mode=0o644;tar.addfile(member,io.BytesIO(data))
            tar.add(layer,arcname='layer.tar')
        subprocess.run(['docker','load','-i',str(archive)],check=True)
    flat=json.loads(subprocess.check_output(['docker','image','inspect',tag]))[0]
    assert flat['Config']==old['Config'] and len(flat['RootFS']['Layers'])==1
    checked=subprocess.check_output(['docker','run','--rm','--network','none','--entrypoint','python',tag,'-c',code]).strip()
    assert checked==baseline,'accepted source differs from flattened image'
    receipt={'original':old['Id'],'flattened':flat['Id'],'original_layers':len(old['RootFS']['Layers']),
             'source_digest':json.loads(baseline),'config_identical':True,'rootfs_diff_id':'sha256:'+digest}
    directory=root/('source-flat-'+old['Id'][7:19]);directory.mkdir(mode=0o700,exist_ok=True)
    (directory/'receipt.json').write_text(json.dumps(receipt,indent=2)+'\n')
    return tag
