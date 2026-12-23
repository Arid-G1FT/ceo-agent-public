"""Data-only synthetic diagnostic. No networking, installer launch, compatibility or authority."""
import hashlib,json,os,re,subprocess,sys,tempfile
from pathlib import Path
HERE=Path(__file__).resolve().parent
ROOT=HERE.parents[1]
OWNER='Arid-G1FT';OID='172525650';REPO=OWNER+'/ceo-agent-public';RID='1507214110'
FLOW='.github/workflows/msi-reader-diag.yml';PREFIX='ops/msi-reader-diag/'
PINS={'msi-reader-control.ps1':'a38d522090a6f0fb40ce0a6ae54f028c66c03647d84a3e2ca768a2468e43fd49',
      'msi-map.ps1':'135de84a2c2d2b3e2cfd8b03493236e06f6d2db0a230439d3deb036338ebed8e'}
STAGES=set('HOST_GUARD CONTROL_COM CONTROL_PATH MSI_CREATE IDT_TEXT IDT_WRITE IDT_IMPORT IMPORT_DIRECTORY IMPORT_COMPONENT IMPORT_FILE IMPORT_MEDIA MSI_COMMIT MSI_RELEASE MAP_CALL CONTROL_OTHER MAP_COM MSI_READ_ONLY SQL_OPEN SQL_EXECUTE SQL_FETCH RECORD_SHAPE RECORD_IS_NULL REQUIRED_NULL RECORD_INTEGER RECORD_STRING ROW_SAVE VIEW_CLOSE ROWS_FINISH TABLE_DIR TABLE_COMPONENT TABLE_FILE TABLE_MEDIA JSON_ENCODE MAP_OTHER UNKNOWN_FRAME DIAG_FAIL RESULT_SHAPE'.split())
KINDS={'COM','IO','ACCESS','POWERSHELL','MANAGED','CONTRACT'}
def require(ok):
    if not ok: raise ValueError('contract')
def context(env,event,checked):
    h=env.get('GITHUB_SHA','');s=env.get('CEO_DIAG_SOURCE','');r=env.get('GITHUB_RUN_ID','')
    ref='refs/heads/'+PREFIX+h
    fixed={'GITHUB_ACTIONS':'true','RUNNER_ENVIRONMENT':'github-hosted','RUNNER_ARCH':'X64','RUNNER_OS':'Windows',
        'GITHUB_REPOSITORY':REPO,'GITHUB_REPOSITORY_ID':RID,'GITHUB_REPOSITORY_OWNER_ID':OID,'GITHUB_ACTOR_ID':OID,
        'GITHUB_ACTOR':OWNER,'GITHUB_TRIGGERING_ACTOR':OWNER,'GITHUB_REF_TYPE':'branch','GITHUB_REF':ref,'GITHUB_EVENT_NAME':'push',
        'GITHUB_RUN_ATTEMPT':'1','GITHUB_WORKFLOW_SHA':h,'GITHUB_WORKFLOW_REF':REPO+'/'+FLOW+'@'+ref}
    require(all(env.get(k)==v for k,v in fixed.items()) and re.fullmatch('[0-9a-f]{40}',h)
            and re.fullmatch('[0-9a-f]{40}',s) and checked==s and re.fullmatch('[1-9][0-9]{0,18}',r))
    repo=event['repository'];sender=event['sender']
    require(repo['id']==int(RID) and repo['full_name']==REPO and repo['owner']['id']==int(OID) and repo['fork'] is False and repo['private'] is False
            and sender['id']==int(OID) and sender['login']==OWNER and sender['type']=='User' and event['created'] is True and event['deleted'] is False
            and event['forced'] is False and event['before']=='0'*40 and event['after']==h and event['ref']==ref)
    return h,s,r

def unique(pairs):
    d={}
    for k,v in pairs:require(k not in d);d[k]=v
    return d
def parse(x):return json.loads(x,object_pairs_hook=unique)
def canonical(x):return json.dumps(x,sort_keys=True,separators=(',',':'),allow_nan=False)
DIRS=[dict(id='TARGETDIR',parent=None,name='SourceDir'),dict(id='InstallDirectory',parent='TARGETDIR',name='.'),dict(id='Lib',parent='InstallDirectory',name='Lib')]
def tab(rows):return dict(count=len(rows),rows=rows)
WANT=dict(dirs=tab(DIRS),components=tab([dict(id='component1',dir='Lib')]),
          files=tab([dict(id='file1',component='component1',name='alpha.py',size=3,sequence=1,attributes=None)]),
          media=tab([dict(disk=1,last=0,cabinet=None),dict(disk=2,last=1,cabinet='#cab1')]))

def verdict(raw,code):
    require(len(raw)<=4096)
    v=parse(raw.decode('utf-8-sig'))
    if type(v) is dict and set(v)=={'status','stage','kind','hr'}:
        require(code==1 and v['status']=='BLOCK' and v['stage'] in STAGES and v['kind'] in KINDS and re.fullmatch('[0-9A-F]{8}',v['hr']))
        return 'BLOCK '+v['stage']+' '+v['kind']+' '+v['hr']
    require(code==0 and type(v) is dict and set(v)=={'status','text'} and v['status']=='DATA' and type(v['text']) is str and len(v['text'])<=2048)
    x=parse(v['text']);x['dirs']['rows']=sorted(x['dirs']['rows'],key=lambda a:a['id'])
    expected={**WANT,'dirs':tab(sorted(DIRS,key=lambda a:a['id']))}
    # JSON canonicalization distinguishes booleans, integers, floats and nulls.
    require(canonical(x)==canonical(expected))
    return 'PASS SYNTHETIC_READER_ONLY'

def main():
    stage='HOST_CONTEXT'
    try:
        require(os.name=='nt' and len(sys.argv)==1)
        checked=subprocess.check_output(['git','rev-parse','HEAD'],cwd=ROOT,text=True,stderr=subprocess.DEVNULL,timeout=8).strip()
        h,s,r=context(os.environ,parse(Path(os.environ['GITHUB_EVENT_PATH']).read_text(encoding='utf8')),checked)
        stage='SOURCE_PIN'
        for f,v in PINS.items():require(hashlib.sha256((HERE/f).read_bytes().replace(b'\r\n',b'\n')).hexdigest()==v)
        stage='SCRATCH_CREATE';top=Path(os.environ['RUNNER_TEMP']);require(top==top.resolve(strict=True) and not top.is_relative_to(ROOT))
        work=Path(tempfile.mkdtemp(dir=top,prefix='psf314-'));folder=work/'reader-control';folder.mkdir()
        exe=Path(os.environ['ProgramFiles'])/'PowerShell'/'7'/'pwsh.exe'
        require(exe.is_file() and not getattr(exe.stat(follow_symlinks=False),'st_file_attributes',0)&1024)
        stage='NATIVE_PROCESS'
        p=subprocess.run([str(exe),'-NoProfile','-NonInteractive','-File',str(HERE/'inspect.ps1'),str(folder)],cwd=work,
            stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,timeout=30)
        stage='NATIVE_ENVELOPE';result=verdict(p.stdout,p.returncode)
        print('MSI_READER_DIAG_V1',result,'run='+r,'head='+h,'source='+s,flush=True)
        return int(result!='PASS SYNTHETIC_READER_ONLY')
    except subprocess.TimeoutExpired:
        print('MSI_READER_DIAG_V1 BLOCK TIME_LIMIT',flush=True);return 1
    except Exception:
        print('MSI_READER_DIAG_V1 BLOCK '+stage,flush=True);return 1
if __name__=='__main__':raise SystemExit(main())
