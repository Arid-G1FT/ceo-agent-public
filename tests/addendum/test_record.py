from hashlib import sha256

from fastapi.testclient import TestClient
import pytest


def test_original_and_one_byte_copy_hash_raw_bytes_only(tmp_path):
    from apps.record_verifier.server import verify, inspect_directory
    data = "原件\r\n".encode()
    baseline = {"record": {"name": "record.json", "bytes": len(data), "sha256": sha256(data).hexdigest()}}
    path = tmp_path / "record.json"
    path.write_bytes(data)
    assert verify(data, baseline["record"])["status"] == "MATCH"
    assert inspect_directory(tmp_path, baseline)["record"]["status"] == "MATCH"
    path.write_bytes(data[:-1] + b"!")
    result = inspect_directory(tmp_path, baseline)["record"]
    assert result["status"] == "MISMATCH" and result["actual_bytes"] == len(data)
    assert result["expected"] != result["actual"]
    assert "原件" not in str(result)
    path.unlink()
    assert inspect_directory(tmp_path, baseline)["record"]["status"] == "MISSING"


def test_bundled_baseline_and_no_user_controlled_file_paths(tmp_path):
    from apps.record_verifier.server import create_app
    c = TestClient(create_app(tmp_path), base_url="http://127.0.0.1:8768")
    page = c.get("/")
    assert page.status_code == 200 and "核验" in page.text
    assert "default-src 'none'" in page.headers["content-security-policy"]
    listing = c.get("/checks").json()
    assert set(listing) == {"record", "index", "review"}
    assert listing["record"]["expected"] == "ec9d5a4dab3e5da58c215414fdcd104a15855f818176e0bfe1381ad209ab6674"
    assert c.post("/verify/unlisted", content=b"x").status_code == 404
    assert c.post("/verify/record", headers={"origin": "https://somewhere.invalid"}, content=b"x").status_code == 403
    assert c.get("/checks", headers={"host": "evil.invalid"}).status_code == 403
    assert c.get("/checks?path=C:/private").status_code == 400
    assert c.post("/verify/record", content=b"x" * (1024*1024+1)).status_code == 413
    result = c.post("/verify/record", content=b"copy").json()
    assert result["actual"] == sha256(b"copy").hexdigest() and result["status"] == "MISMATCH"
    assert not list(tmp_path.iterdir())
