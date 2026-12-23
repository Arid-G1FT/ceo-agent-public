"""Offline validators only; these tests do not start the native runner."""
import copy,hashlib,json,sys,unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent))
import run as d

class Gate(unittest.TestCase):
    def setUp(self):
        self.h='a'*40;self.s='b'*40;self.ref='refs/heads/'+d.PREFIX+self.h
        self.env=dict(GITHUB_SHA=self.h,CEO_DIAG_SOURCE=self.s,GITHUB_RUN_ID='42',GITHUB_ACTIONS='true',RUNNER_ENVIRONMENT='github-hosted',RUNNER_ARCH='X64',RUNNER_OS='Windows',GITHUB_REPOSITORY=d.REPO,GITHUB_REPOSITORY_ID=d.RID,GITHUB_REPOSITORY_OWNER_ID=d.OID,GITHUB_ACTOR_ID=d.OID,GITHUB_ACTOR=d.OWNER,GITHUB_TRIGGERING_ACTOR=d.OWNER,GITHUB_REF_TYPE='branch',GITHUB_REF=self.ref,GITHUB_EVENT_NAME='push',GITHUB_RUN_ATTEMPT='1',GITHUB_WORKFLOW_SHA=self.h,GITHUB_WORKFLOW_REF=d.REPO+'/'+d.FLOW+'@'+self.ref)
        self.event=dict(repository=dict(id=int(d.RID),full_name=d.REPO,owner=dict(id=int(d.OID)),fork=False,private=False),sender=dict(id=int(d.OID),login=d.OWNER,type='User'),created=True,deleted=False,forced=False,before='0'*40,after=self.h,ref=self.ref)
    def test_origin(self):
        self.assertEqual(d.context(self.env,self.event,self.s),(self.h,self.s,'42'))
        for k in self.env:
            with self.subTest(k=k),self.assertRaises(ValueError):d.context(dict(self.env,**{k:'no'}),self.event,self.s)
        for k in ['created','deleted','forced','before','after','ref']:
            with self.subTest(k=k),self.assertRaises(ValueError):d.context(self.env,dict(self.event,**{k:'no'}),self.s)
        for k,t,val in [('repository','fork',True),('repository','private',True),('repository','id',0),('repository','full_name','foreign'),('sender','type','Bot'),('sender','id',0),('sender','login','foreign')]:
            e=copy.deepcopy(self.event);e[k][t]=val
            with self.subTest(k=k,t=t),self.assertRaises(ValueError):d.context(self.env,e,self.s)
        with self.assertRaises(ValueError):d.context(self.env,self.event,self.h)
    def test_exact_synthetic_accept_and_order(self):
        for rows in [d.DIRS,list(reversed(d.DIRS))]:
            x={**d.WANT,'dirs':d.tab(rows)}
            self.assertEqual(d.verdict(json.dumps(dict(status='DATA',text=json.dumps(x))).encode(),0),'PASS SYNTHETIC_READER_ONLY')
    def test_bad_data(self):
        for table in d.WANT:
            for idx,row in enumerate(d.WANT[table]['rows']):
                for key in row:
                    x=copy.deepcopy(d.WANT)
                    x[table]['rows'][idx][key]=False if row[key]==0 else 'WRONG'
                    with self.subTest(table=table,key=key),self.assertRaises(ValueError):d.verdict(json.dumps(dict(status='DATA',text=json.dumps(x))).encode(),0)
        x=copy.deepcopy(d.WANT);x['media']['rows'].reverse()
        with self.assertRaises(ValueError):d.verdict(json.dumps(dict(status='DATA',text=json.dumps(x))).encode(),0)
    def test_sanitized_block_only(self):
        b=dict(status='BLOCK',stage='IMPORT_MEDIA',kind='COM',hr='80020009')
        self.assertEqual(d.verdict(json.dumps(b).encode(),1),'BLOCK IMPORT_MEDIA COM 80020009')
        for k,v in [('status','PASS'),('stage','raw\\file'),('kind','long exception'),('hr','80020009 path'),('extra','raw')]:
            with self.subTest(k=k),self.assertRaises(ValueError):d.verdict(json.dumps(dict(b,**{k:v})).encode(),1)
        for raw,rc in [(b'',1),(b'{}',1),(b'x'*4097,1),(json.dumps(b).encode(),0),(b'{"status":"DATA","status":"BLOCK"}',1),
                   (json.dumps(dict(status='DATA',text=json.dumps(d.WANT))).encode(),1)]:
            with self.subTest(rc=rc),self.assertRaises(ValueError):d.verdict(raw,rc)

    def test_unchanged_reader_inputs(self):
        for f,sha in d.PINS.items():self.assertEqual(hashlib.sha256((d.HERE/f).read_bytes().replace(b'\r\n',b'\n')).hexdigest(),sha)
    def test_no_vendor_in_diag(self):
        full=(d.HERE/'run.py').read_text()+(d.HERE/'inspect.ps1').read_text()
        for needle in ('Invoke-WebRequest','Invoke-RestMethod','urllib','msiexec','run_probe','powershell.exe','GITHUB_TOKEN','upload-artifact','Write-Error','Write-Host'):
            self.assertNotIn(needle,full)

if __name__=='__main__':unittest.main()
