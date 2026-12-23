"""Contract-only injected MSI API. No DLL is loaded on this platform; not a Windows run."""
import copy,ctypes as C,json,re,sys,unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent))
import native_reader as n,run as d

class API:
    def __init__(self,mode='normal',table='dirs'):
        self.mode=mode;self.target=table;self.active=set();self.all=copy.deepcopy(d.WANT)
        self.released=[];self.t=None;self.i=0;self.last=None;self.seq=200;self.closed=0
    def handle(self,h,o):self.active.add(h);o._obj.value=h;return 0
    def MsiOpenDatabaseW(self,p,mode,o):
        assert str(p)=='fixture' and mode is None
        return self.handle(1,o)
    def MsiDatabaseOpenViewW(self,h,sql,o):
        self.t=next(t for t,tab,cols,keys,kinds in n.PROJECTIONS if f'FROM `{tab}`' in sql)
        tab=next(x for x in n.PROJECTIONS if x[0]==self.t)
        assert sql==('SELECT '+','.join('`'+k+'`' for k in tab[2])+' FROM `'+tab[1]+'`'+(' ORDER BY `DiskId`' if self.t=='media' else ''))
        self.keys=tab[3];self.i=0;return self.handle(2,o)
    def MsiViewExecute(self,h,params):assert h==2 and params==0;return 0
    def hit(self,m):return self.t==self.target and self.mode==m
    def MsiViewFetch(self,v,o):
        assert v==2;rows=self.all[self.t]['rows']
        if self.i>=len(rows):
            if self.hit('eof_new_handle'):
                self.seq+=1;self.handle(self.seq,o);return 259
            if self.hit('error_view_alias'):
                o._obj.value=v;return 1603
            if self.hit('fetch_error'):return 1603
            if self.hit('ok_no_rec'):return 0
            return 259
        self.last=rows[self.i];self.i+=1;self.seq+=1;return self.handle(self.seq,o)
    def MsiRecordGetFieldCount(self,rec):assert rec in self.active;return len(self.keys)+(1 if self.hit('width') else 0)
    def val(self,rec,c):assert rec in self.active and 1<=c<=len(self.keys);return self.last[self.keys[c-1]]
    def MsiRecordIsNull(self,h,c):return self.val(h,c) is None or self.hit('required_null')
    def MsiRecordGetInteger(self,h,c):return -2147483648 if self.hit('sentinel') else self.val(h,c)
    def MsiRecordGetStringW(self,h,c,b,s):
        if self.hit('more'):return 234
        val=self.val(h,c);assert s._obj.value==512
        b.value=val;s._obj.value=len(val)+(1 if self.hit('size') else 0);return 0
    def MsiViewClose(self,h):assert h==2;self.closed+=1;return 0
    def MsiCloseHandle(self,h):self.active.remove(h);self.released.append(h);return 0

class Native(unittest.TestCase):
    def test_typed_all_records_and_close(self):
        a=API()
        v=n.read(a,'fixture');self.assertEqual(d.canonical(v),d.canonical(d.WANT));self.assertEqual(a.active,set())
        self.assertEqual(a.closed,4);self.assertEqual(len(a.released),1+4+7)
    def test_fetch_and_type_fail_closed_and_release(self):
        for mode,t,msg in [('eof_new_handle','media','FETCH_CONTRADICTION'),('error_view_alias','files','FETCH_CONTRADICTION'),('fetch_error','dirs','FETCH'),('ok_no_rec','media','RECORD_HANDLE'),('width','files','WIDTH'),
                 ('more','dirs','STRING'),('size','components','STRING_SIZE'),('sentinel','media','INVALID_INT'),
                 ('required_null','dirs','REQUIRED_NULL')]:
            a=API(mode,t)
            with self.subTest(mode=mode):
                with self.assertRaises(n.Block) as b:n.read(a,'fixture')
                self.assertEqual(b.exception.args[:2],(msg,t));self.assertEqual(a.active,set())
    def test_bounded_fixture_not_production_default(self):
        a=API();a.all['components']['rows']*=9
        with self.assertRaises(n.Block) as b:n.read(a,'fixture')
        self.assertEqual(b.exception.args[:2],('SYNTHETIC_ROW_LIMIT','components'));self.assertEqual(a.active,set())
    def test_nonnative_does_not_touch_supplied_file(self):
        with self.assertRaises(n.Block):n.real_fixture(Path('not-an-msi'),Path('no-root'))
    def test_old_counts_public_finite_domain(self):
        raw=json.dumps(dict(status='BLOCK',stage='RECORD_SHAPE',kind='POWERSHELL',hr='80131501')).encode()
        safe=b'R4SHAPE WIDTH Directory COM NULL 3 3 3 0\r\n'
        self.assertEqual(d.legacy_result(raw,safe,1),'PROVEN '+safe.decode().strip()+' 80131501')
        for bad in (b'anything',b'',safe+b'private output',safe.replace(b'NULL',b'9'),safe.replace(b'COM',b'c:/private')):
            with self.subTest(bad=bad),self.assertRaises(ValueError):d.legacy_result(raw,bad,1)
        for sample in [
                'WIDTH Directory COM 3 3 3 3 0', # all nominal -- contradiction
                'WIDTH Directory COM ERR 3 3 3 0', # access error never inferred from re-read
                'GET Directory COM ERR 3 ERR 3 0','BIND Directory COM 3 3 3 3 0',
                'BIND Directory COM ERR 3 3 2 0','WIDTH Directory COM 2 3 3 ERR 0',
                'WIDTH Directory COM 2 3 3 3 4','LIMIT Directory COM 3 3 3 3 RANGE']:
            self.assertTrue(d.legacy_result(raw,('R4SHAPE '+sample).encode(),1).startswith('INCONCLUSIVE '))
        for sample in ['WIDTH Directory COM 2 3 3 3 0','WIDTH Directory OTHER NULL ERR 3 3 3',
                       'BIND Directory COM 3 3 3 2 0','GET Directory COM ERR ERR 3 3 0']:
            self.assertTrue(d.legacy_result(raw,('R4SHAPE '+sample).encode(),1).startswith('PROVEN '))
        wrong=raw.replace(b'RECORD_SHAPE',b'MSI_OPEN')
        with self.assertRaises(ValueError):d.legacy_result(wrong,safe,1)
    def test_legacy_predicate_precedent_unchanged(self):
        f=(d.HERE/'msi-map.ps1').read_text()
        self.assertIn('$width=$rec.FieldCount',f)
        self.assertIn("if($width -ne $kw){'WIDTH'}elseif($kw -ne $tw){'BIND'}elseif($nr -ge 12000){'LIMIT'}",f)
        self.assertIn("throw 'unexpected MSI projection'",f)
if __name__=='__main__':unittest.main()
