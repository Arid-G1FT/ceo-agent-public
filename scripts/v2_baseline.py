"""WP2-00: read-only inventory and credential-free backup before migration."""
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import shutil
import sqlite3

ROOT = Path(__file__).resolve().parents[1]
DEST = ROOT / "evidence/v2/kernel/baseline"
DEST.mkdir(parents=True, exist_ok=False)
digest = lambda path: hashlib.sha256(path.read_bytes()).hexdigest()
result = {"created_at": datetime.now(timezone.utc).isoformat(),
          "review_note": "未经人工抽验", "databases": {}, "ledgers": {}, "code": {}}
for path in sorted((ROOT / "data").glob("*.sqlite3")):
    source = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
    target = sqlite3.connect(DEST / path.name)
    # Existing database only stores device token hashes. Do not export those either.
    tables = source.execute("SELECT name,sql FROM sqlite_master WHERE type='table'").fetchall()
    counts = {}
    for name, ddl in tables:
        if name.startswith("sqlite_"):
            continue
        target.execute(ddl)
        counts[name] = source.execute(f'SELECT COUNT(*) FROM "{name}"').fetchone()[0]
        query = f'SELECT * FROM "{name}"'
        if name == "devices":
            query = "SELECT id,json_set(data,'$.token_hash','','$.status','REVOKED') FROM devices"
        for row in source.execute(query):
            target.execute(f'INSERT INTO "{name}" VALUES ({",".join("?" for _ in row)})', row)
    for (ddl,) in source.execute("SELECT sql FROM sqlite_master WHERE type='index' AND sql IS NOT NULL"):
        target.execute(ddl)
    target.commit()
    assert target.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    target.close()
    artifacts = []
    for (data,) in source.execute("SELECT data FROM artifacts"):
        artifact = json.loads(data)
        artifact_path = Path(artifact["storage_path"])
        if not artifact_path.is_absolute():
            artifact_path = ROOT / artifact_path
        artifact_path = artifact_path.resolve()
        if not artifact_path.is_relative_to(ROOT):
            raise RuntimeError("Artifact outside authorized project")
        actual = digest(artifact_path)
        assert actual == artifact["sha256"], artifact["artifact_id"]
        copy = DEST / "artifacts" / actual
        copy.parent.mkdir(exist_ok=True)
        if not copy.exists():
            shutil.copyfile(artifact_path, copy)
        artifacts.append({"id": artifact["artifact_id"], "sha256": actual})
    source.close()
    result["databases"][path.name] = {"source_sha256": digest(path), "counts": counts,
        "artifacts": artifacts, "backup_sha256": digest(DEST / path.name),
        "device_sessions": "revoked; token hashes excluded"}
for path in sorted((ROOT / "data").glob("*usage-ledger.json")):
    data = json.loads(path.read_text(encoding="utf-8"))
    result["ledgers"][path.name] = {"sha256": digest(path),
        **{key: data.get(key) for key in ("request_count", "total_tokens", "reserved_tokens")}}
    shutil.copyfile(path, DEST / path.name)
for folder in ("services", "packages", "adapters", "tests", "plugins", "dsh-plugin", "apps/web/src"):
    for path in (ROOT / folder).rglob("*"):
        if path.is_file() and path.suffix in (".py", ".js", ".ts", ".tsx", ".css", ".md", ".json"):
            if any(part in ("node_modules", "__pycache__") or part.startswith("home-") for part in path.parts):
                continue
            result["code"][str(path.relative_to(ROOT))] = digest(path)
(DEST / "manifest.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
print(json.dumps({"databases": {k: v["counts"] for k, v in result["databases"].items()},
                  "ledgers": result["ledgers"], "code_files": len(result["code"])}, ensure_ascii=False, indent=2))
