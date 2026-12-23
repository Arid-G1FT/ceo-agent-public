"""Test the exact two-commit hosted gate without involving a native Windows runner."""
import subprocess
from pathlib import Path
import yaml,pytest
ROOT=Path(__file__).resolve().parents[2];WF=".github/workflows/psf314-probe.yml"
probe="15c88a209b011010c484a2c9cf985cca8a2f3a5b"
def workflow():return yaml.load((ROOT/WF).read_text(),Loader=yaml.BaseLoader)
def test_one_public_standard_runner_only():
    w=workflow();assert w["on"]=={"push":{"branches":["ops/psf-qualify-31411/*"]}}
    assert w["permissions"]=={"contents":"read"}
    j=w["jobs"]["verify"];assert j["runs-on"]=="windows-2025" and j["timeout-minutes"]=="25"
    for marker in ["github.repository_id == '1507214110'","github.actor_id == '172525650'","github.run_attempt == '1'",
                   "github.event.repository.fork == false","github.event.repository.private == false","github.event.created == true",
                   "github.event.forced == false","github.event.deleted == false","github.event.before == '0000000000000000000000000000000000000000'",
                   "format('ops/psf-qualify-31411/{0}', github.sha)","github.event.after == github.sha"]:
        assert marker in j["if"]
def test_exact_source_and_actions():
    j=workflow()["jobs"]["verify"];steps=j["steps"]
    assert j["env"]["CEO_PSF_SOURCE"]==steps[1]["with"]["ref"]==probe
    assert subprocess.check_output(["git","rev-parse","HEAD^"],cwd=ROOT,text=True).strip()==probe
    assert subprocess.check_output(["git","diff","--name-only",probe,"HEAD","--","evaluation/psf314","scripts","services","tests","deploy"],cwd=ROOT,text=True).splitlines()==["evaluation/psf314/test_gate.py"]
    assert "head_sha=$env:GITHUB_SHA" in steps[0]["run"] and "Previous qualification run" in steps[0]["run"]
    assert [s["uses"] for s in steps if "uses" in s]==["actions/checkout@11d5960a326750d5838078e36cf38b85af677262","actions/upload-artifact@ea165f8d65b6e75b540449e92b4886f43607fa02"]
    assert steps[1]["with"]["persist-credentials"]=="false"
def test_no_failed_or_stale_publish():
    steps=workflow()["jobs"]["verify"]["steps"]
    assert [s["id"] for s in steps if "id" in s]==["inspection","sealed","artifact"]
    assert steps[3]["env"]["CEO_EXPECTED_DIGEST"]=="${{ steps.inspection.outputs.digest }}"
    up=steps[4]
    assert "success()" in up["if"] and "steps.sealed.outputs.run == github.run_id" in up["if"] and "steps.sealed.outputs.head == github.sha" in up["if"]
    assert "steps.sealed.outputs.digest == steps.inspection.outputs.digest" in up["if"]
    assert up["with"]["path"]=="${{ runner.temp }}/ceo-psf314-qualification.json" and up["with"]["retention-days"]=="7"
    assert "always()" not in up["if"] and "!cancelled()" in steps[5]["if"] and "exit 1" in steps[5]["run"]
