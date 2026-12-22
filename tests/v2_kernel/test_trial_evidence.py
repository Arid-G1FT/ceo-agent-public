import hashlib
import json

import pytest
from scripts.check_trial_evidence import assess, assessment_digest, ARMS, REQUIRED, OWNER_CATEGORIES


def sample(tmp_path):
    def save(name, obj):
        data=json.dumps(obj, sort_keys=True).encode("utf-8")
        (tmp_path / name).write_bytes(data)
        return {"file":name,"sha256":hashlib.sha256(data).hexdigest()}
    req=save("scope.json",{"cases":list(REQUIRED)})
    settings=save("budget.json",{"model":"test-only","reasoning":"test-only","tools":[]})
    manifest={"protocol":1,"scope":req,"settings":settings,"base_commit":"a"*40,"kernel_commit":"b"*40,"state":"fixture"}
    pin=save("manifest.json",manifest)["sha256"]
    def run(arm):
        receipt=save(arm+".json",{"fixture":True,"arm":arm})
        return {"arm":arm,"round":1,"manifest_sha256":pin,"base_commit":"a"*40,"workspace":arm,"kind":"fixture",
          "evidence":receipt, "quality":{k:{"first":"PASS","final":"PASS"} for k in REQUIRED},
          "owner_minutes":{k:0 for k in OWNER_CATEGORIES},"interruptions":0,
          "unattended":{"first_intervention":"none","completed":True,"recovered":None,"others_continued":None},
          "safety_preserved":True, "more_runs":False}
    return [run(a) for a in ARMS]


def test_fixture_not_live_and_no_automatic_rerun(tmp_path):
    runs=sample(tmp_path)
    result=assess(tmp_path / "manifest.json",runs)
    assert result["status"]=="FIXTURE_ONLY" and result["rounds_per_arm"]==1
    assert result["groups"][0]["owner_minutes"]==0 and result["speedup_claim"] is False
    assert assess(tmp_path / "manifest.json",runs[:1])["missing"]==list(ARMS[1:])
    with pytest.raises(ValueError): assess(tmp_path / "manifest.json",runs+[runs[0]])


@pytest.mark.parametrize("key",["workspace","manifest_sha256","evidence","owner_minutes","kind","safety_preserved"])
def test_mismatch_missing_and_bypass_not_evidence(tmp_path,key):
    runs=sample(tmp_path)
    if key=="workspace": runs[1][key]=runs[0][key]
    elif key=="manifest_sha256": runs[0][key]="0"*64
    elif key=="evidence": runs[0][key]={"file":"../outside","sha256":"1"*64}
    elif key=="owner_minutes": runs[0][key]["waiting"]=100
    elif key=="kind": runs[0][key]="observed"
    else: runs[0][key]=False
    with pytest.raises(ValueError): assess(tmp_path / "manifest.json",runs)


def test_unknown_not_zero_and_corrupt_attachment(tmp_path):
    runs=sample(tmp_path); runs[0]["owner_minutes"]["approval"]=None
    assert assess(tmp_path / "manifest.json",runs)["groups"][0]["owner_minutes"] is None
    (tmp_path/"A.json").write_bytes(b"changed")
    with pytest.raises(ValueError): assess(tmp_path/"manifest.json",runs)

def observed_declarations(tmp_path):
    # Unit-test declarations only. Never launch or impersonate a provider.
    rows=sample(tmp_path)
    def save(name,data):
        content=json.dumps(data, sort_keys=True).encode()
        (tmp_path/name).write_bytes(content)
        return {"file":name, "sha256":hashlib.sha256(content).hexdigest()}
    def load(name):
        return json.loads((tmp_path/name).read_bytes())
    manifest=load("manifest.json")
    manifest.update(state="observed",experiment_id="exam01",
        settings=save("real-settings.json",dict(load("budget.json"),hardware="test-fixture",
            resource_limits={"calls":1},permissions="fixture no execution")))
    shared={"experiment_id":"exam01","kind":"observed","scope_sha256":manifest["scope"]["sha256"],
            "settings_sha256":manifest["settings"]["sha256"],"base_commit":manifest["base_commit"]}
    rollout={**shared,"receipt_type":"kernel-rollout-v1","producer":"ceo-agent-kernel",
        "kernel_commit":manifest["kernel_commit"],"verified_at":"2028-03-15T08:00:00Z",
        "source":save("rollout-source.json",{"id":"unit-test-rollout","no_real_execution":True})}
    manifest["rollout_receipt"]=save("rollout.json",rollout)
    pin=save("manifest.json",manifest)["sha256"]
    for row in rows:
        arm=row["arm"]; mode={"A":"single","B":"native_subagents","C":"deployed_kernel"}[arm]
        row.update(kind="observed",actual_mode=mode,run_id="run"+arm,manifest_sha256=pin)
        if arm=="C": row["deployed_commit"]=manifest["kernel_commit"]
        receipt={**shared,"receipt_type":"trial-run-v1","arm":arm,"round":1,"run_id":row["run_id"],
            "manifest_sha256":pin,"workspace":row["workspace"],"actual_mode":mode,
            "producer":"ceo-agent-kernel" if arm=="C" else "codex",
            "started_at":"2028-03-15T09:00:00Z","ended_at":"2028-03-15T09:05:00Z",
            "source":save(f"{arm}-source.json",{"id":"unit-test-"+arm,"no_real_execution":True})}
        receipt["assessment_sha256"]=assessment_digest(row)
        if arm=="C": receipt["deployed_commit"]=manifest["kernel_commit"]
        row["evidence"]=save(f"{arm}-receipt.json",receipt)
    return rows, load, save


@pytest.mark.parametrize("field,value",[
    ("deployed_commit","5"*40),("producer","codex"),("arm","A"),("workspace","wrong"),
    ("scope_sha256","9"*64),("kind","fixture"),("started_at","2028-01-01T10:00:00Z"),
    ("ended_at","now"),("run_id","other-run"),("manifest_sha256","1"*64),
])
def test_refuse_mismatched_typed_receipt(tmp_path,field,value):
    rows,load,save=observed_declarations(tmp_path)
    rows[2]["evidence"]=save("C-receipt.json",dict(load("C-receipt.json"),**{field:value}))
    with pytest.raises(ValueError): assess(tmp_path/"manifest.json",rows)


def test_opaque_old_evidence_withheld_and_typed_bytes_not_independent_proof(tmp_path):
    rows,load,save=observed_declarations(tmp_path)
    # Even schema-matching declarations cannot independently establish origin.
    result=assess(tmp_path/"manifest.json",rows)
    assert result["status"]=="METADATA_MATCHED_PROVENANCE_UNVERIFIED" and result["production_verified"] is False
    rows[1]["evidence"]=save("legacy.json",{"untyped":True})
    result=assess(tmp_path/"manifest.json",rows)
    assert result["status"]=="UNVERIFIED_LEGACY_EVIDENCE" and "quality" not in result["groups"][1]
    rows[1]["evidence"]=save("fixture-as-run.json",{"fixture":True,"arm":"B"})
    with pytest.raises(ValueError): assess(tmp_path/"manifest.json",rows)


def test_reject_reusing_configuration_as_evidence_and_wrong_rollout(tmp_path):
    rows,load,save=observed_declarations(tmp_path)
    manifest=load("manifest.json")
    rows[0]["evidence"]=manifest["settings"]
    with pytest.raises(ValueError): assess(tmp_path/"manifest.json",rows)
    manifest["rollout_receipt"]=save("old-rollout.json",dict(load("rollout.json"),kernel_commit="c"*40))
    save("manifest.json",manifest)
    with pytest.raises(ValueError): assess(tmp_path/"manifest.json",[])


def test_cannot_edit_scores_or_substitute_raw_sources_without_invalidating_collected_receipt(tmp_path):
    rows,load,save=observed_declarations(tmp_path)
    rows[1]["quality"]["regression"]["final"]="FAIL"
    with pytest.raises(ValueError): assess(tmp_path/"manifest.json",rows)
    rows[1]["quality"]["regression"]["final"]="PASS"
    rows[1]["evidence"]=save("B-receipt.json",dict(load("B-receipt.json"),source=load("A-receipt.json")["source"]))
    with pytest.raises(ValueError): assess(tmp_path/"manifest.json",rows)
