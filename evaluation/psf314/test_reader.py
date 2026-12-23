"""Portable controls, not evidence of native Windows, vendor integrity or install."""
import copy,ctypes as C,json
from pathlib import Path
import pytest
from . import native_reader as n,material as m

DIRS=[dict(id='TARGETDIR',parent=None,name='SourceDir'),dict(id='InstallDirectory',parent='TARGETDIR',name='.'),dict(id='Lib',parent='InstallDirectory',name='Lib')]
def tab(rows):return dict(count=len(rows),rows=rows)
WANT=dict(dirs=tab(DIRS),components=tab([dict(id='component1',dir='Lib')]),
          files=tab([dict(id='file1',component='component1',name='alpha.py',size=3,sequence=1,attributes=None)]),
          media=tab([dict(disk=1,last=0,cabinet=None),dict(disk=2,last=1,cabinet='#cab1')]))

def fixture():return copy.deepcopy(WANT)

class API:
    def __init__(self,mode='normal',table='dirs'):
        self.mode=mode;self.target=table;self.active=set();self.all=fixture()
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


def test_original_seven_typed_rows_and_release():
    a=API(); x=n.read(a,'fixture');m.control_matches(x)
    assert m.packed(x)==m.packed(fixture()) and a.active==set() and a.closed==4 and len(a.released)==12

@pytest.mark.parametrize('mode,t,why',[
    ('error_view_alias','files','FETCH_CONTRADICTION'),('eof_new_handle','media','FETCH_CONTRADICTION'),
    ('fetch_error','dirs','FETCH'),('ok_no_rec','media','RECORD_HANDLE'),('width','files','WIDTH'),
    ('more','dirs','STRING'),('size','components','STRING_SIZE'),('sentinel','media','INVALID_INT'),
    ('required_null','dirs','REQUIRED_NULL')])
def test_abi_errors_and_cleanup_in_both_profiles(mode,t,why):
    for package in (False,True):
        a=API(mode,t)
        with pytest.raises(n.Block) as exc:n.read(a,'fixture',package=package)
        assert exc.value.args[:2]==(why,t) and not a.active

def test_separate_profile_bounds():
    a=API();a.all['components']['rows']*=9
    with pytest.raises(n.Block,match='ROW_LIMIT'):n.read(a,'fixture')
    a=API();a.all['components']['rows']*=9
    assert n.read(a,'fixture',package=True)['components']['count']==9 and not a.active
    assert n.PACKAGE_ROWS=={'dirs':12000,'components':12000,'files':10000,'media':1024}
    a=API();a.all['media']['rows']*=513
    with pytest.raises(n.Block,match='ROW_LIMIT'):n.read(a,'fixture',package=True)
    assert not a.active

def test_exact_control_wrong_typed_rows_rejected():
    x=fixture();x['dirs']['rows'].reverse();m.control_matches(x)
    for table in x:
        for row in range(len(x[table]['rows'])):
            for k in x[table]['rows'][row]:
                bad=copy.deepcopy(x);bad[table]['rows'][row][k]='WRONG'
                with pytest.raises(ValueError):m.control_matches(bad)
    for i,k in [(0,'last'),(1,'disk')]:
        bad=fixture();bad['media']['rows'][i][k]=True
        with pytest.raises(ValueError):m.control_matches(bad)

def test_package_without_selection_and_mutation_fail(tmp_path,monkeypatch):
    burn=tmp_path/'burn';burn.mkdir()
    keep=burn/'core.msi';keep.write_bytes(b'fixture');wrong=burn/'foreign.msi';wrong.write_bytes(b'fixture')
    outside=tmp_path/'core.msi';outside.write_bytes(b'fixture');calls=[]
    monkeypatch.setattr(n,'abi',lambda:None)
    def read(api,p,*,package):
        calls.append((p,package));return fixture()
    monkeypatch.setattr(n,'read',read)
    for f in [outside,wrong]:
        with pytest.raises(ValueError):m.package_map(f,burn)
    assert calls==[] and m.package_map(keep,burn)=={'file1':('Lib/alpha.py',3)} and calls==[(keep,True)]
    def mutable(api,p,*,package):
        p.write_bytes(b'changed');return fixture()
    monkeypatch.setattr(n,'read',mutable)
    with pytest.raises(ValueError,match='changed feature'):m.package_map(keep,burn)

def test_synthetic_precedes_every_vendor_fetch_and_no_com_reader_remains():
    s=(m.HERE/'hosted.py').read_text()
    assert 'm.reader_control(work);result=run_probe(work,origin)' in s
    assert not (m.HERE/'msi-map.ps1').exists()
    assert 'msi-map.ps1' not in (m.HERE/'msi-reader-control.ps1').read_text()
    assert 'mapping=package_map(msi,burn)' in (m.HERE/'material.py').read_text()
