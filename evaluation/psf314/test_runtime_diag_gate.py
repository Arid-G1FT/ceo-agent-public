"""Dedicated R7 gate only. This exact diagnostic never publishes or qualifies a deployment."""
import ast,subprocess
from pathlib import Path
import yaml
from . import runtime_diag as d
root=d.ROOT;source='66e667a9bb4bc5a9801dc2ff06506b0f02a95475'
def git(*args):return subprocess.check_output(['git',*args],cwd=root,text=True).strip()
def y(name):return yaml.load((root/'.github/workflows'/name).read_text(),Loader=yaml.BaseLoader)
def test_exact_new_public_gate():
    n=y('psf314-runtime-diag.yml');old=y('psf314-probe.yml');j=n['jobs']['verify'];prev=old['jobs']['verify']
    assert n['on']=={'push':{'branches':[d.PREFIX+'*']}}
    assert old['on']['push']['branches']==['ops/psf-qualify-31411/*']
    assert n['permissions']=={'contents':'read'} and set(n['jobs'])=={'verify'}
    assert j['if']==prev['if'].replace('ops/psf-qualify-31411/',d.PREFIX)
    assert j['runs-on']=='windows-2025' and j['timeout-minutes']=='25'
    assert j['env']=={**prev['env'],'CEO_PSF_SOURCE':source}
    steps=j['steps'];assert len(steps)==3
    assert steps[0]['run']==prev['steps'][0]['run'].replace('psf314-probe.yml','psf314-runtime-diag.yml').replace('qualification run','diagnostic run')
    assert [x.get('uses') for x in steps if x.get('uses')]==['actions/checkout@11d5960a326750d5838078e36cf38b85af677262']
    assert steps[1]['with']=={'ref':source,'persist-credentials':'false','submodules':'false'}
    assert steps[2]['run'].strip()=='python -m evaluation.psf314.runtime_diag\nexit $LASTEXITCODE'
def test_two_fixed_commits_and_no_program_change_at_final_gate():
    assert git('rev-parse','HEAD^')==source
    assert git('rev-parse',source+'^')=='30b6fa757f735ea9c998be1de5459559471736f8'
    assert set(git('diff','--name-only',source,'HEAD').splitlines())=={d.FLOW,'evaluation/psf314/test_runtime_diag_gate.py'}
    assert set(git('diff','--name-only',source+'^',source).splitlines())=={
        'evaluation/psf314/'+x for x in ('README.md','runtime_diag.py','runtime_diag_witness.py','test_runtime_diag.py')}
def test_no_qualification_or_repeated_business_run():
    t=ast.parse((root/'evaluation/psf314/runtime_diag.py').read_text());fn=next(f for f in t.body if isinstance(f,ast.FunctionDef) and f.name=='main')
    calls=[c for c in ast.walk(fn) if isinstance(c,ast.Call)]
    assert len([c for c in calls if isinstance(c.func,ast.Name) and c.func.id=='bounded'])==2
    assert len([c for c in calls if isinstance(c.func,ast.Name) and c.func.id=='prepare'])==1
    assert not any(s in ast.unparse(fn) for s in ('GITHUB_OUTPUT','--check','run_probe','m.fetch(','pytest.main('))
