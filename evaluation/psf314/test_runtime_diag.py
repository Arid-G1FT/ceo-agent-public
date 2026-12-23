"""Offline diagnostic interface tests; no real executable, package or Windows qualification."""
import ast,json
from pathlib import Path
import pytest
from . import runtime_diag as d,material as m,hosted as h

def good_facts():
    return json.dumps(dict(native_modules=25,paired_listeners=2,authority='NONE',direct=True,human_consent=False)).encode()

def tracks():
    def line(role,phase):return f'PSFR7 {role} {phase}\n'.encode()
    p=d.PHASES['P'];idx=p.index('CHILD_HANDSHAKE')+1
    return b''.join(line('P',v) for v in p[:idx])+b''.join(line('C',v) for v in d.PHASES['C'][:-1])+b''.join(line('P',v) for v in p[idx:-2])+line('C','DONE')+b''.join(line('P',v) for v in p[-2:])

def test_positive_all_obs_and_types():
    assert d.observed(0,good_facts(),tracks()) is None
    assert d.bootstrap(0,b''.join(('PSFBOOT '+v+'\n').encode() for v in d.BOOTS)) is None
@pytest.mark.parametrize('rc,out,last',[(0xc0000135,b'','NO_MARKER'),(1,b'PSFBOOT ENTER\n','ENTER'),(1,b'PSFBOOT ENTER\nPSFBOOT CORE\n','CORE')])
def test_loader_and_progress_are_not_inferred(rc,out,last):
    with pytest.raises(d.Stop) as e:d.bootstrap(rc,out)
    assert e.value.args==('BOOT_STOP','last='+last,'rc='+d.exitcode(rc))
@pytest.mark.parametrize('rc',[True,2**32,-2**31-1,'1',None])
def test_no_unbounded_status(rc):
    with pytest.raises(ValueError):d.exitcode(rc)
def test_witness_both_failure_origins():
    raw=tracks().split(b'PSFR7 C RX_LISTENERS')[0]+b'PSFR7 C FAIL RX_PHYSICAL_DB OS OTHER 00000005 OTHER FIXTURE 44\nPSFR7 P FAIL CHILD_HANDSHAKE CHECK OTHER NA OTHER WITNESS 12\n'
    with pytest.raises(d.Stop) as e:d.observed(1,b'arbitrary raw private output',raw)
    assert e.value.args==('WITNESS_STOP','rc=00000001','P','CHILD_HANDSHAKE','CHECK','OTHER','NA','OTHER','WITNESS','12','C','RX_PHYSICAL_DB','OS','OTHER','00000005','OTHER','FIXTURE','44')
@pytest.mark.parametrize('extra',[b'PSFR7 P FAIL ENTER OS C:/sensitive NA OTHER\n',b'PSFR7 C ENTER\n',b'PSFR7 P WRONG\n',b'PSFR7 P FAIL ENTER OOPS OTHER 01234567 OTHER\n',b'PSFR7 P FAIL ENTER OS OTHER ffffffff OTHER\n',b'PSFR7 P FAIL ENTER OS OTHER NA /private\n',b'PSFR7 P ENTER\n'])
def test_never_pass_bad_marker_or_relay_raw(extra):
    with pytest.raises(d.Stop) as e:d.observed(1,b'secret',b'PSFR7 P ENTER\n'+extra)
    assert all('/private' not in p and 'sensitive' not in p and 'secret' not in p for p in e.value.args)
def test_no_forged_green():
    for rc,raw in [(1,tracks()),(0,b''),(0,tracks().replace(b'PSFR7 C DONE\n',b''))]:
        with pytest.raises(d.Stop):d.observed(rc,good_facts(),raw)
    for k,v in [('paired_listeners',True),('native_modules',True),('authority','OWNER'),('direct',1),('human_consent',0)]:
        bad=json.loads(good_facts());bad[k]=v
        with pytest.raises(ValueError):d.observed(0,json.dumps(bad).encode(),tracks())
def test_provenance_and_preparation_identical():
    src=(m.HERE/'hosted.py').read_text();diag=(m.HERE/'runtime_diag.py').read_text()
    assert src[src.index('    exe=work/'):src.index('    fixture=work/')] in diag
    assert src[src.index('def context('):src.index('def layer(')].strip() in diag
    assert 'm.reader_control(work)' in diag
def test_witness_unchanged_except_metering():
    original=(m.HERE/'runtime.py').read_text();new=(m.HERE/'runtime_diag_witness.py').read_text()
    # Every original function carries only additive fixed phase markers, no permission or control change.
    a={v.name:v for v in ast.parse(original).body if isinstance(v,ast.FunctionDef)}
    b={v.name:v for v in ast.parse(new).body if isinstance(v,ast.FunctionDef)}
    class Strip(ast.NodeTransformer):
        def visit_Expr(self,v):
            if isinstance(v.value,ast.Call) and isinstance(v.value.func,ast.Name) and v.value.func.id=='_mark':return None
            return self.generic_visit(v)
    for k in a:assert ast.dump(a[k])==ast.dump(Strip().visit(b[k])),k
    assert set(b)-set(a)=={'_mark','_fault'}

def test_no_impossible_cross_process_order():
    seq=tracks().splitlines(keepends=True)
    discovery=b'PSFR7 P DISCOVERY\n';seq.remove(discovery);seq.insert(seq.index(b'PSFR7 C RX_RECEIPT\n'),discovery)
    with pytest.raises(d.Stop,match='PARENT_EARLY'):d.observed(0,good_facts(),b''.join(seq))

def test_no_duplicate_witness_facts():
    bad=good_facts().replace(b'{',b'{"authority":"OK",')
    with pytest.raises(d.Stop,match='WITNESS_RESULT'):d.observed(0,bad,tracks())

@pytest.mark.parametrize('tag,at',[('OTHER','9'),('PRIVATE','42'),('WITNESS','8192'),('FIXTURE','-1'),('SOURCE','009'),('LAYOUT','/path')])
def test_location_only_fixed_public_site_and_bounded_line(tag,at):
    row=f'PSFR7 P ENTER\nPSFR7 P FAIL ENTER CHECK OTHER NA OTHER {tag} {at}\n'.encode()
    with pytest.raises(d.Stop) as e:d.observed(1,b'',row)
    assert e.value.args==('WITNESS_PROTOCOL','00000001')

def test_fault_formatter_shows_only_allowlisted_source_and_location():
    import io,types
    witness=m.HERE/'runtime_diag_witness.py'
    node=next(x for x in ast.parse(witness.read_text()).body if isinstance(x,ast.FunctionDef) and x.name=='_fault')
    out=io.StringIO();ns={'_sys':types.SimpleNamespace(stderr=out),'_phase':'FIXTURE_CREATE','_role':'P','__file__':str(witness)}
    exec(compile(ast.Module([node],type_ignores=[]),str(witness),'exec'),ns)
    for filename,tail in [(str(d.ROOT/'tests/addendum/_greenfield_fixture_owner.py'),'FIXTURE 1'),('/private/person/raw','OTHER 0')]:
        try:exec(compile("raise RuntimeError('secret message')",filename,'exec'),{})
        except RuntimeError as e:ns['_fault'](type(e),e,e.__traceback__)
        assert out.getvalue().strip()=='PSFR7 P FAIL FIXTURE_CREATE CHECK OTHER NA OTHER '+tail
        out.seek(0);out.truncate()

def test_pipe_bounded_no_disclosure(monkeypatch):
    import io
    class Fake:
        def __init__(self,large):
            self.stdout=io.BytesIO(b'x'*(4097 if large else 4096));self.stderr=io.BytesIO(b'')
        def wait(self,timeout):return 1
    monkeypatch.setattr(d.subprocess,'Popen',lambda *a,**kw:Fake(False))
    assert d.bounded([],None,1)==(1,b'x'*4096,b'')
    monkeypatch.setattr(d.subprocess,'Popen',lambda *a,**kw:Fake(True))
    with pytest.raises(d.Stop) as e:d.bounded([],None,1)
    assert e.value.args==('BOUNDED_PIPE','00000001')
    error=OSError('private/path');error.winerror=193
    def refused(*a,**kw):raise error
    monkeypatch.setattr(d.subprocess,'Popen',refused)
    with pytest.raises(d.Stop) as e:d.bounded([],None,1)
    assert e.value.args==('CREATE_PROCESS','000000C1')
