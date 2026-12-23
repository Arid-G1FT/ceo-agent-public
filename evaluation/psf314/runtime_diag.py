"""One guarded Windows diagnostic. No signup, installation, public artifact, qualification or promotion."""
import json,os,re,subprocess,sys,tempfile,threading
from pathlib import Path
from . import material as m
from .hosted import layer
ROOT=m.HERE.parents[1]
OWNER="Arid-G1FT";REPO=OWNER+"/ceo-agent-public";OWNERID="172525650";REPOID="1507214110"
FLOW=".github/workflows/psf314-runtime-diag.yml";PREFIX="ops/psf-runtime-diag-31411/"
def context(env,event,checked):
    head=env.get("GITHUB_SHA","");run=env.get("GITHUB_RUN_ID","");source=env.get("CEO_PSF_SOURCE","");ref="refs/heads/"+PREFIX+head
    fixed={"RUNNER_OS":"Windows","RUNNER_ENVIRONMENT":"github-hosted","RUNNER_ARCH":"X64","GITHUB_ACTIONS":"true",
        "GITHUB_REPOSITORY":REPO,"GITHUB_REPOSITORY_ID":REPOID,"GITHUB_REPOSITORY_OWNER_ID":OWNERID,"GITHUB_ACTOR_ID":OWNERID,
        "GITHUB_ACTOR":OWNER,"GITHUB_TRIGGERING_ACTOR":OWNER,"GITHUB_REF_TYPE":"branch","GITHUB_REF":ref,"GITHUB_EVENT_NAME":"push",
        "GITHUB_RUN_ATTEMPT":"1","GITHUB_WORKFLOW_SHA":head,"GITHUB_WORKFLOW_REF":REPO+"/"+FLOW+"@"+ref}
    m.need(all(env.get(k)==v for k,v in fixed.items()) and re.fullmatch("[0-9a-f]{40}",head) and
           re.fullmatch("[0-9a-f]{40}",source) and source==checked and re.fullmatch("[1-9][0-9]{0,18}",run),"untrusted runner/source")
    repo=event["repository"];actor=event["sender"]
    m.need(repo["id"]==int(REPOID) and repo["full_name"]==REPO and repo["owner"]["id"]==int(OWNERID) and repo["fork"] is False and repo["private"] is False and
        actor["id"]==int(OWNERID) and actor["login"]==OWNER and actor["type"]=="User" and event["created"] is True and event["deleted"] is False and event["forced"] is False and
        event["before"]=="0"*40 and event["after"]==head and event["ref"]==ref,"not new owner branch")
    return run,head,source

def prepare(work):
    exe=work/"python-3.14.11-amd64.exe";sig=work/"release.sigstore";cos=work/"cosign.exe";wz=work/"wix.zip"
    m.fetch(m.EXE,m.EXE_SIZE,m.EXE_SHA,exe);m.fetch(m.EXE+".sigstore",6942,None,sig)
    m.fetch(m.COS_URL,193268736,m.COS_SHA,cos,github=True)
    m.command([cos,"verify-blob","--bundle",sig,"--certificate-identity","hugo@python.org",
               "--certificate-oidc-issuer","https://github.com/login/oauth",exe],cwd=work,timeout=150)
    pwsh=Path(os.environ["ProgramFiles"])/"PowerShell"/"7"/"pwsh.exe";m.plain(pwsh)
    trust=m.command([pwsh,"-NoProfile","-NonInteractive","-File",m.HERE/"trust.ps1",exe],output=True)
    m.need(type(trust) is dict and set(trust)=={"signer","tsa","root","tsa_root","utc"},"native proof absent")
    m.fetch(m.WIX_URL,41297555,m.WIX_SHA,wz,github=True);dark=m.unpack_wix(wz,work/"wix")
    a,am=m.reconstruct(exe,dark,pwsh,work/"one");_,bm=m.reconstruct(exe,dark,pwsh,work/"two")
    m.need(am==bm,"complete extraction disagreement")
    wheels=m.HERE/"wheels.json";count,added=layer(a,wheels,work,am);py=a/"python.exe"
    return py,am,added

# Tiny no-business launch. The markers identify entries, not an interpretation of a Windows status.
BOOT="""import sys
def ping(x): print('PSFBOOT '+x,flush=True)
ping('ENTER')
import encodings,os,struct
ping('CORE')
from pathlib import Path
import ctypes,sqlite3,ssl
ping('NATIVE_STDLIB')
assert sys.implementation.name=='cpython' and sys.version_info[:3]==(3,14,11) and sys.flags.isolated and sys.dont_write_bytecode and os.name=='nt' and struct.calcsize('P')==8 and sys._is_gil_enabled()
base=Path(sys.executable).resolve(strict=True).parent
assert Path(sys.prefix).resolve(strict=True)==Path(sys.base_prefix).resolve(strict=True)==base and Path(sys._base_executable).samefile(base/'python.exe')
ping('PROFILE_OK')
"""
BOOTS=('ENTER','CORE','NATIVE_STDLIB','PROFILE_OK')
PHASES={'P':'ENTER FIXTURE_IMPORT FIXTURE_CREATE DEP_IMPORT DEP_METADATA RUNTIME_PROFILE NATIVE_MODULES PRODUCT_IMPORT DIR_LAYOUT PHYSICAL_OWNER PIN_SOURCE CHILD_LAUNCH CHILD_HANDSHAKE DISCOVERY VERIFY_CHILD NEGATIVE_PORT FINAL_AUTHORITY DONE'.split(),
        'C':'ENTER RX_IMPORT RX_REQUEST RX_PHYSICAL_DB RX_LISTENERS RX_RECEIPT RX_ACK DONE'.split()}
MODULES=set('OTHER pytest fastapi httpx2 psutil pydantic_core ssl sqlite3 venv packaging encodings ctypes _sqlite3 _ssl _ctypes _socket tests tests.addendum tests.addendum._greenfield_fixture_owner'.split())
KINDS={'IMPORT','DLL_IMPORT','OS','CHECK','TYPE','OTHER'}
REASONS=set('OTHER ENUM MODULE_PATH FOREIGN_NATIVE REQUIRED_NATIVE PINNED_DEP DEP_CLOSURE PROFILE DIRECT_PREFIX FOREIGN_IMPORT DATABASE WRONG_OWNER PORT_PAIR INTERACTIVE_DISCOVERY PROCESS_WITNESS NEGATIVE_PORT WORKLOAD'.split())
SITES={'WITNESS','FIXTURE','FIRST_RUN','SOURCE','LAUNCH','LAYOUT','OWNER_RUNTIME','OWNER_RETURN'}
class Stop(Exception):pass
def log(*v):print('PSF_RUNTIME_DIAG_V1',*v,flush=True)
def exitcode(rc):
    m.need(type(rc) is int and -(1<<31)<=rc<(1<<32),'invalid return code')
    return f'{rc & 0xffffffff:08X}'
def bounded(argv,cwd,timeout):
    # Drain both anonymous pipes. Keep at most 4096 bytes each, never publish raw data.
    sinks=[bytearray(),bytearray()];over=[False,False];fault=[False,False]
    def drain(i,f):
        try:
            with f:
                while chunk:=f.read(1024):
                    room=4096-len(sinks[i]);sinks[i].extend(chunk[:room])
                    if len(chunk)>room:over[i]=True
        except Exception:fault[i]=True
    try:p=subprocess.Popen(argv,cwd=cwd,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.PIPE)
    except OSError as e:raise Stop('CREATE_PROCESS',exitcode(e.winerror) if type(getattr(e,'winerror',None)) is int else 'NA') from None
    ts=[threading.Thread(target=drain,args=(i,f),daemon=True) for i,f in enumerate((p.stdout,p.stderr))]
    for t in ts:t.start()
    try:rc=p.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        p.kill()
        try:p.wait(timeout=5)
        except subprocess.TimeoutExpired:pass
        raise Stop('PROCESS_TIMEOUT') from None
    for t in ts:t.join(timeout=3)
    if any(t.is_alive() for t in ts) or any(fault+over):raise Stop('BOUNDED_PIPE',exitcode(rc))
    return rc,bytes(sinks[0]),bytes(sinks[1])
def bootstrap(rc,out):
    # Only fixed stdout markers are meaningful; ignore stderr, even on loader failure.
    rows=out.splitlines()
    valid=[('PSFBOOT '+v).encode() for v in BOOTS]
    if rows!=valid[:len(rows)]:raise Stop('BOOT_PROTOCOL',exitcode(rc))
    if rc or rows!=valid:raise Stop('BOOT_STOP','last='+('NO_MARKER' if not rows else BOOTS[len(rows)-1]),'rc='+exitcode(rc))
def observed(rc,out,err):
    seq={'P':[],'C':[]};fail={}
    for raw in err.splitlines():
        if not raw.startswith(b'PSFR7 '):continue # never display an incidental diagnostic or traceback
        try:parts=raw.decode('ascii').split(' ')
        except UnicodeDecodeError:raise Stop('WITNESS_PROTOCOL',exitcode(rc)) from None
        role=parts[1]
        if role not in seq or role in fail:raise Stop('WITNESS_PROTOCOL',exitcode(rc))
        if len(parts)==3:
            i=len(seq[role])
            if i>=len(PHASES[role]) or parts[2]!=PHASES[role][i]:raise Stop('WITNESS_ORDER',exitcode(rc))
            # C exists only after the actual parent pinned and started it.
            if role=='C' and not seq['C'] and 'CHILD_LAUNCH' not in seq['P']:raise Stop('CHILD_EARLY',exitcode(rc))
            if role=='P' and parts[2] in ('DISCOVERY','VERIFY_CHILD','NEGATIVE_PORT') and 'RX_ACK' not in seq['C']:raise Stop('PARENT_EARLY',exitcode(rc))
            if role=='P' and parts[2] in ('FINAL_AUTHORITY','DONE') and 'DONE' not in seq['C']:raise Stop('PARENT_EARLY',exitcode(rc))
            seq[role].append(parts[2])
        elif len(parts)==10 and parts[2]=='FAIL':
            ph,kind,ident,num,why,site,at=parts[3:]
            if not ((site=='OTHER' and at=='0') or (site in SITES and re.fullmatch(r'[1-9][0-9]{0,3}',at) and int(at)<=8191)):
                raise Stop('WITNESS_PROTOCOL',exitcode(rc))
            if not seq[role] or ph!=seq[role][-1] or kind not in KINDS or ident not in MODULES or why not in REASONS or not re.fullmatch(r'NA|[0-9A-F]{8}',num):
                raise Stop('WITNESS_PROTOCOL',exitcode(rc))
            fail[role]=(ph,kind,ident,num,why,site,at)
        else:raise Stop('WITNESS_PROTOCOL',exitcode(rc))
    if rc or fail or any(seq[k]!=PHASES[k] for k in seq):
        v=['WITNESS_STOP','rc='+exitcode(rc)]
        for role in ('P','C'):
            v.extend([role,seq[role][-1] if seq[role] else 'NO_MARKER'])
            if role in fail:v.extend(fail[role][1:])
        raise Stop(*v)
    def unique(pairs):
        m.need(len(pairs)==len(dict(pairs)),'duplicate fact key')
        return dict(pairs)
    try:facts=json.loads(out.decode('utf-8-sig'),object_pairs_hook=unique)
    except (ValueError,UnicodeError):raise Stop('WITNESS_RESULT') from None
    m.need(type(facts) is dict and type(facts.get('native_modules')) is int and 0<facts['native_modules']<=1600
           and type(facts.get('paired_listeners')) is int and type(facts.get('direct')) is bool and type(facts.get('human_consent')) is bool and
           facts=={'native_modules':facts['native_modules'],'paired_listeners':2,'authority':'NONE','direct':True,'human_consent':False},'witness data')
def main():
    stage='CONTEXT'
    try:
        m.need(not sys.argv[1:] and os.name=='nt','native trusted runner only')
        checked=subprocess.check_output(['git','rev-parse','HEAD'],cwd=ROOT,text=True,stderr=subprocess.DEVNULL).strip()
        run,head,source=context(os.environ,json.loads(Path(os.environ['GITHUB_EVENT_PATH']).read_text(encoding='utf-8')),checked)
        top=Path(os.environ['RUNNER_TEMP']);m.need(top.resolve(strict=True)==top and not top.is_relative_to(ROOT),'isolated root')
        m.need('CEO_PSF_FIXTURE_REG' not in os.environ,'no parent role override')
        log('ORIGIN','run='+run,'head='+head,'source='+source)
        stage='SYNTHETIC_MSI';work=Path(tempfile.mkdtemp(prefix='psf314-',dir=top));m.reader_control(work)
        stage='PREPARE_SIGNED_PROFILE';py,am,added=prepare(work)
        stage='BOOTSTRAP';fixture=work/'private';fixture.mkdir()
        code,out,_=bounded([str(py),'-I','-B','-c',BOOT],fixture,20);bootstrap(code,out);log('BOOTSTRAP_OK')
        stage='WITNESS';code,out,err=bounded([str(py),'-I','-B',str(m.HERE/'runtime_diag_witness.py'),str(fixture)],fixture,90)
        observed(code,out,err)
        stage='NON_MUTATION';m.need(m.inventory(py.parent)=={**am,**added},'runtime changed')
        log('PASS','HOSTED_RUNTIME_DIAGNOSTIC_ONLY','NO_QUALIFICATION_RECEIPT');return 0
    except Stop as e:
        # Every argument originates in a finite parser or fixed-width numeric formatting.
        log('BLOCK',stage,*e.args);return 1
    except Exception:
        log('BLOCK',stage,'UNCLASSIFIED');return 1
if __name__=='__main__':raise SystemExit(main())
