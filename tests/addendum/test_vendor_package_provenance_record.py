"""The public, independently inspected report is documentary and not installation authority."""
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import pytest
from scripts import dsh_enroll_release as enroll

ID="dsh-0.3.0-rc.5-win-x64"
DOC=Path("deploy/dsh/vendor-evidence")/(ID+".json")
ROOT=Path(__file__).resolve().parents[2]
SHA="070decacfaf10dfcb8d4d9ae86b8f2e85f0e5a98fda99f48d9744b1d072f70d9"


def test_candidate_matches_public_source_but_is_not_a_runtime_profile():
    row=json.loads((ROOT/DOC).read_bytes());raw=json.dumps(row["report"],sort_keys=True).encode("ascii")
    assert len(raw)==row["github"]["canonical_report_size"]==1272 and sha256(raw).hexdigest()==row["github"]["canonical_report_sha256"]==SHA
    assert row["authority"]=="NONE" and row["decision"]=="PASS_VERSION_BOUND_VENDOR_PACKAGE_EVIDENCE_ONLY"
    g=row["github"]
    assert (g["repository"],g["run"],g["job"],g["artifact"])==("Arid-G1FT/ceo-agent-public",51352304498,158650818941,17671131112)
    assert g["archive_size"]==957 and g["archive_sha256"]=="c578e8878ee09b5891b1d2a1033976d1e42b876f982a358c8a75208a4766b576"
    data=row["report"]["result"];assert data["status"]=="REVIEW_REQUIRED" and data["new_grant"] is False
    assert "python_sha" not in row and "credential_home" not in row and "profiles" not in row


def test_adding_only_a_vendor_receipt_does_not_create_a_runtime_profile(tmp_path):
    catalog=tmp_path/enroll.CATALOG;catalog.parent.mkdir(parents=True)
    catalog.write_text('{"schema": 1, "profiles": {}}')
    doc=tmp_path/DOC;doc.parent.mkdir();doc.write_bytes((ROOT/DOC).read_bytes())
    def git(*args):return subprocess.check_output(["git","-C",str(tmp_path),*args],stderr=subprocess.STDOUT)
    git("init","-q");git("add",enroll.CATALOG,DOC.as_posix())
    # No commit needed, _catalog reads only its fixed tracked object. Evidence elsewhere is not enumerated.
    tree=git("write-tree").decode("ascii").strip()
    assert enroll._catalog(tmp_path,tree)=={}
