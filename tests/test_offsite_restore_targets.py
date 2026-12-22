from datetime import datetime, timedelta, timezone

from scripts import offsite_restore_operator as op
from hashlib import sha256
from pathlib import Path
import pytest
from types import SimpleNamespace
import json


def test_timed_cross_region_exercise_requires_fresh_acquisition_and_verifiable_business_cutoff():
    incident = datetime(2026,11,18,12,0,tzinfo=timezone.utc)
    capture = (incident-timedelta(hours=24)).isoformat()
    cutoff = dict(snapshot_at=capture, event_cursor=42, event_sha256="f"*64)
    restored = dict(snapshot_at=capture, source_cutoff=cutoff, source_cutoff_verified=True,
                    http_routes_verified=4, database_read_only=True, fresh_runtime=True)
    receipt = dict(snapshot_at=capture, source_cutoff=cutoff)
    data = op.recovery_targets(incident, 4*3600, "owner_downloaded_from_california_during_drill", receipt, restored)
    assert data["drill_rpo_seconds"] == 24*3600 and data["drill_rpo_target"] == "met"
    assert data["drill_rto_seconds"] == 4*3600 and data["drill_rto_target"] == "met"
    slow = op.recovery_targets(incident+timedelta(seconds=1), 4*3600+1, "owner_downloaded_from_california_during_drill", receipt, restored)
    assert slow["drill_rto_target"] == slow["drill_rpo_target"] == "exceeded"
    partial = op.recovery_targets(incident, 30, "prepositioned_ciphertext", receipt, restored)
    assert partial["drill_rto_seconds"] is None and partial["drill_rto_target"] == "unverified"
    for empty in ({}, {"source_cutoff":None}, {"source_cutoff":dict(cutoff, event_cursor=0)}):
        result = op.recovery_targets(incident, 30, "owner_downloaded_from_california_during_drill", {**receipt, **empty} if empty else {}, restored)
        assert result["drill_rpo_target"] == "unverified" and result["drill_rpo_seconds"] is None
    assert data["production_cutover_verified"] is False and data["actual_lost_business_records"] is None


def test_formal_acquisition_requires_new_file_in_this_attempt_and_owner_confirmation(tmp_path):
    incident = datetime.now(timezone.utc) - timedelta(seconds=3)
    data = b"age-encryption.org/v1\ndummy"
    digest = sha256(data).hexdigest()
    retrieval = tmp_path/"retrieval"
    retrieval.mkdir()
    file = retrieval/(digest+".age")
    file.write_bytes(data)
    assert op.acquisition_proof(file, retrieval, digest, incident, True) == op.FRESH_FETCH
    assert op.acquisition_proof(file, retrieval, digest, incident, False) != op.FRESH_FETCH
    assert op.acquisition_proof(file, retrieval, digest, incident+timedelta(hours=1), True) != op.FRESH_FETCH
    assert op.acquisition_proof(file, tmp_path, digest, incident, True) != op.FRESH_FETCH


def test_prepared_wheels_rebuild_two_independent_runtime_directories_without_network(tmp_path, monkeypatch):
    source = tmp_path/"release"
    source.mkdir()
    (source/"requirements.txt").write_text("example==1", "utf-8")
    monkeypatch.setattr(op, "ROOT", tmp_path)
    downloads, installs = [], []
    def pip(args, **kwargs):
        if "download" in args:
            destination = Path(args[args.index("--dest")+1])
            (destination/"example-1-py3-none-any.whl").write_bytes(b"example")
            downloads.append(destination)
        else:
            assert "--no-index" in args
            installs.append(Path(args[args.index("--target")+1]))
    monkeypatch.setattr(op.subprocess, "run", pip)
    first = op.rebuild_runtime(source, tmp_path/"runtime1")
    assert op.rebuild_runtime(source, tmp_path/"runtime2") == first
    assert len(first) == 64 and len(downloads) == 1 and len(set(installs)) == 2
    wheel, = (tmp_path/".tools").rglob("*.whl")
    wheel.write_bytes(b"damaged")
    with pytest.raises(ValueError):
        op.rebuild_runtime(source, tmp_path/"runtime3")


def test_operator_failure_is_visible_to_launcher(monkeypatch):
    import tkinter
    from tkinter import messagebox
    errors = []
    monkeypatch.setattr(tkinter, "Tk", lambda:SimpleNamespace(withdraw=lambda:None, destroy=lambda:None))
    monkeypatch.setattr(messagebox, "showerror", lambda *args:errors.append(args))
    def unavailable():
        raise ValueError("missing receipt")
    monkeypatch.setattr(op, "project_receipt", unavailable)
    assert op.main() == 1 and errors


@pytest.mark.parametrize("note", [False, True])
def test_operator_gui_records_simulated_incident_before_retrieval_and_counts_owner_steps(tmp_path, monkeypatch, note):
    import tkinter
    from tkinter import messagebox, filedialog, simpledialog
    monkeypatch.setattr(op, "ROOT", tmp_path)
    payload = b"age-encryption.org/v1\nexample"
    digest = sha256(payload).hexdigest()
    captured = (datetime.now(timezone.utc)-timedelta(hours=1)).isoformat()
    cutoff = dict(snapshot_at=captured, event_cursor=3, event_sha256="c"*64)
    meta = dict(key="demo", snapshot_at=captured, source_cutoff=cutoff, remote_sha256=digest,
                deployment_id="example", bytes=len(payload))
    monkeypatch.setattr(op, "project_receipt", lambda:(meta, "previously_verified_railway_log"))
    folder = []
    monkeypatch.setattr(tkinter, "Tk", lambda:SimpleNamespace(withdraw=lambda:None, destroy=lambda:None,
                        clipboard_clear=lambda:None, clipboard_append=lambda path:folder.append(Path(path))))
    monkeypatch.setattr(messagebox, "askyesnocancel", lambda title, *args: note if title == "选择恢复私钥来源" else True)
    private = "AGE-SECRET-KEY-1"+"Q"*58
    def entered(*args, **kwargs):
        assert kwargs["show"] == "*"
        return private
    monkeypatch.setattr(simpledialog, "askstring", entered)
    monkeypatch.setattr(messagebox, "askyesno", lambda *args:True)
    monkeypatch.setattr(messagebox, "showinfo", lambda *args:None)
    monkeypatch.setattr(messagebox, "showerror", lambda *args:pytest.fail(str(args)))
    monkeypatch.setattr(op.webbrowser, "open", lambda url:True)
    def selected(**kwargs):
        if "filetypes" in kwargs:
            new, = folder
            assert json.loads((new.parent/"receipt.json").read_text("utf-8"))["state"] == "started"
            file = new/(digest+".age")
            file.write_bytes(payload)
            return str(file)
        return str(tmp_path.parent/"offline-test-identity")
    monkeypatch.setattr(filedialog, "askopenfilename", selected)
    monkeypatch.setattr(op, "age_binary", lambda path:path)
    monkeypatch.setattr(op, "postgres_tools", lambda:None)
    def finished(archive, identity, chosen, expected, dest, **opts):
        assert (identity is None and opts["identity_text"] == private) if note else (identity is not None and opts["identity_text"] is None)
        assert opts["fresh_runtime"] and opts["incident_clock"] > 0
        assert archive.name == digest+".age" and expected == op.EXPECTED
        return dict(fresh_runtime=True, database_read_only=True, http_routes_verified=4,
                    snapshot_at=captured, source_cutoff=cutoff, source_cutoff_verified=True,
                    elapsed_to_core_http_seconds=50)
    monkeypatch.setattr(op, "drill", finished)
    assert op.main() == 0
    evidence = json.loads((folder[0].parent/"receipt.json").read_text("utf-8"))
    assert evidence["state"] == "core_api_verified" and evidence["acquisition"] == op.FRESH_FETCH
    assert evidence["drill_rto_target"] == evidence["drill_rpo_target"] == "met"
    assert evidence["owner_identity_selection_seconds"] >= 0 and evidence["input_and_digest_seconds"] >= 0
    assert private not in json.dumps(evidence)
