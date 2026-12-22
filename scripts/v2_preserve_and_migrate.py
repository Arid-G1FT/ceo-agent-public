"""WP2-01/07: backup a named project DB, preserve rows, optionally migrate additively."""
import argparse
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sqlite3
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from services.control_plane.store import Store


def digest(content):
    return hashlib.sha256(content).hexdigest()


def query_rows(db, table):
    if table == 'devices':
        return db.execute("SELECT id,json_set(data,'$.token_hash','','$.status','REVOKED') FROM devices ORDER BY id").fetchall()
    return db.execute(f'SELECT * FROM "{table}" ORDER BY 1').fetchall()


def inventory(db):
    result = {}
    for (name,) in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"):
        rows = query_rows(db, name)
        result[name] = {'count': len(rows), 'sanitized_rows_sha256': digest(json.dumps(rows, ensure_ascii=False).encode())}
    return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--database', required=True)
    parser.add_argument('--label', required=True)
    parser.add_argument('--migrate', action='store_true')
    args = parser.parse_args()
    source_path = (ROOT / args.database).resolve(strict=True)
    if not source_path.is_relative_to(ROOT) or not args.label.replace('-', '').replace('_', '').isalnum():
        raise ValueError('database and evidence label must stay within project')
    destination = ROOT / 'evidence/v2/kernel' / args.label
    destination.mkdir(exist_ok=False)
    backup_path = destination / 'database.sqlite3'
    before_ledger = {}
    for path in (ROOT / 'data').glob('*usage-ledger.json'):
        content = path.read_bytes()
        (destination / path.name).write_bytes(content)
        before_ledger[path.name] = digest(content)
    with closing(sqlite3.connect(source_path.as_uri()+'?mode=ro', uri=True)) as source:
        source.execute('BEGIN')
        before = inventory(source)
        with closing(sqlite3.connect(backup_path)) as backup:
            for name, sql in source.execute("SELECT name,sql FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"):
                backup.execute(sql)
                rows = query_rows(source, name)
                if rows:
                    backup.executemany(f'INSERT INTO "{name}" VALUES ({",".join("?" for _ in rows[0])})', rows)
            for (sql,) in source.execute("SELECT sql FROM sqlite_master WHERE type='index' AND sql IS NOT NULL"):
                backup.execute(sql)
            artifacts = []
            for key, raw in backup.execute('SELECT id,data FROM artifacts').fetchall():
                artifact = json.loads(raw)
                path = Path(artifact['storage_path'])
                path = (path if path.is_absolute() else ROOT / path).resolve(strict=True)
                if not path.is_relative_to(ROOT):
                    raise ValueError('artifact outside authorized project')
                content = path.read_bytes()
                if digest(content) != artifact['sha256']:
                    raise ValueError('registered artifact digest mismatch: '+key)
                copy = destination / 'artifacts' / artifact['sha256']
                copy.parent.mkdir(exist_ok=True)
                if not copy.exists():copy.write_bytes(content)
                artifact['storage_path'] = str(copy)
                backup.execute('UPDATE artifacts SET data=? WHERE id=?', (json.dumps(artifact, ensure_ascii=False), key))
                artifacts.append({'artifact_id': key, 'sha256': artifact['sha256'], 'source_path': str(path), 'backup_path': str(copy)})
            backup.commit()
            assert backup.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'
    record = {'source': str(source_path), 'backup': str(backup_path), 'before': before,
              'artifacts': artifacts, 'ledgers': before_ledger, 'created_at': datetime.now(timezone.utc).isoformat(),
              'device_sessions': 'revoked; token hashes not exported', 'review_note': '未经人工抽验', 'migration': 'NOT_REQUESTED'}
    manifest = destination / 'manifest.json'
    manifest.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding='utf-8')
    if args.migrate:
        Store(source_path)
        with closing(sqlite3.connect(source_path)) as current:
            after = inventory(current)
            assert all(after[name] == value for name, value in before.items()), 'legacy rows changed'
        Store(source_path)
        with closing(sqlite3.connect(source_path)) as current:
            assert inventory(current) == after, 'migration is not idempotent'
            assert current.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'
        record.update(after=after, added_tables=sorted(set(after)-set(before)), migration='PASSED_ADDITIVE_IDEMPOTENT')
    assert {name: digest((ROOT/'data'/name).read_bytes()) for name in before_ledger} == before_ledger, 'budget ledger changed'
    record['backup_sha256'] = digest(backup_path.read_bytes())
    manifest.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps({'manifest': str(manifest), 'migration': record['migration'], 'counts': {key: value['count'] for key,value in before.items()},
                      'added_tables': record.get('added_tables', []), 'artifact_count': len(artifacts), 'ledgers_unchanged': True,
                      'review_note': '未经人工抽验'}, ensure_ascii=False))


if __name__ == '__main__':
    main()
