"""Export a private business snapshot and restore it into a new read-only drill database.

Run in the release environment or install the project's control-plane dependencies plus
tests/requirements-postgres.txt for local drills. Use PostgreSQL clients matching the
source server major (pgserver supplies test binaries), and age/age-keygen from the age
release. Debian/Ubuntu package: age. macOS Homebrew formula: age. The Windows test can
download the project's SHA-256-pinned public release when the local tool cache is empty.

The source PostgreSQL data, source artifact files and the drill's restored data remain
plaintext on their respective volumes. Use private, appropriately encrypted storage.
Export streams through age. Restore temporarily decrypts on the chosen workspace's
filesystem and removes the staging files on normal exit. Keep that volume private and
encrypted; an interrupted process or disk snapshot can retain temporary data.
Use an independently trusted ciphertext digest, a separately held age identity, and an
isolated local PostgreSQL cluster without application workers, provider or push bindings.
Restore creates a fresh database and revokes public connections. Keep the restored
database offline until a separate operational decision reconciles host leases, budgets,
pending delivery, scheduling, external artifacts and Secret bindings.
"""
import argparse
from contextlib import contextmanager
from datetime import UTC, datetime
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
from uuid import UUID, uuid4
from zipfile import ZIP_STORED, ZipFile, is_zipfile

import psycopg
from psycopg import sql


# The deployment places this file beside packages/ and services/. The checkout keeps both at its root.
BASE = Path(__file__).resolve().parent
if not (BASE / "services").is_dir():
    BASE = BASE.parents[1]
sys.path.insert(0, str(BASE))
from services.control_plane.store import Store, TABLES
from services.control_plane.system_ops import verify_references
from services.control_plane.v2_migration import V2_TABLES


SCHEMA = "ceo_agent_kernel"
DOCUMENTS = sorted(set(TABLES) | set(V2_TABLES))
DATABASE_TABLES = sorted([*DOCUMENTS, "events", "schema_v1"])
PUBLIC_KEY = re.compile(r"age1[023456789acdefghjklmnpqrstuvwxyz]{58}")
FORM = "ceo-pg-backup/v1"
RELEASE = "ceo-release.zip"
BUF = 256 * 1024
SANITIZED = {
    "devices": """SELECT id, ((data::jsonb - 'token_hash') ||
        '{"status":"REVOKED","token_hash":""}'::jsonb)::text, row_order FROM ceo_agent_kernel.devices""",
    "settings": """SELECT id, CASE WHEN id LIKE 'mobile-device/%' THEN
        ((data::jsonb - 'secret_hash') || '{"revoked":true}'::jsonb)::text ELSE data END, row_order
        FROM ceo_agent_kernel.settings WHERE id NOT LIKE 'mobile-invite/%'""",
}


def tool(directory, name):
    return str(Path(directory) / (name + (".exe" if os.name == "nt" else ""))) if directory else name


def copy_hash(source, target=None):
    digest = hashlib.sha256()
    for block in iter(lambda: source.read(BUF), b""):
        digest.update(block)
        if target:
            target.write(block)
    return digest.hexdigest()


def source_cutoff(connection, captured_at):
    last = connection.execute("SELECT cursor,data FROM ceo_agent_kernel.events ORDER BY cursor DESC LIMIT 1").fetchone()
    return {"snapshot_at":captured_at, "event_cursor":last[0] if last else 0,
            "event_sha256":hashlib.sha256(last[1].encode("utf-8")).hexdigest() if last else None}


def check_process(proc, name):
    if proc.wait() != 0:
        raise ValueError(f"{name} did not complete successfully")


def child_environment(*, database=False):
    names = ["PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "LANG", "LC_ALL",
             "TMP", "TEMP", "TMPDIR", "LD_LIBRARY_PATH"]
    if database:
        # Project-scoped libpq bindings only. No model, push, hosting or cloud login is passed through.
        names += ["PGHOST", "PGHOSTADDR", "PGPORT", "PGDATABASE", "PGUSER", "PGPASSWORD", "PGPASSFILE",
                  "PGSSLMODE", "PGSSLROOTCERT", "PGSSLCERT", "PGSSLKEY", "PGCHANNELBINDING", "PGCONNECT_TIMEOUT"]
    return {name: os.environ[name] for name in names if name in os.environ}


class ZipStream:
    """A strictly forward-only sink; Windows pipes expose unusable seek/tell offsets."""
    def __init__(self, pipe):
        self.write = pipe.write
        self.flush = pipe.flush


@contextmanager
def process(command, **kwargs):
    proc = subprocess.Popen(command, stderr=subprocess.DEVNULL, **kwargs)
    try:
        yield proc
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.wait()
        if proc.stdout:
            proc.stdout.close()
        if proc.stdin:
            proc.stdin.close()


def artifact_file(root, item):
    path = Path(item["storage_path"])
    if not path.is_absolute():
        path = Path.cwd() / path
    if not path.is_relative_to(root) or path.resolve(strict=True) != path or not path.is_file():
        raise ValueError("artifact outside its registered volume")
    aid = str(UUID(item["artifact_id"]))
    if aid != item["artifact_id"] or not re.fullmatch(r"\.[A-Za-z0-9]{1,12}", path.suffix):
        raise ValueError("invalid artifact ID or extension")
    return path, aid + path.suffix


def export_backup(output, recipient, artifacts, *, age="age", pg_bin=None, release_path=None, release_sha256=None):
    output = Path(output).absolute()
    if output.exists():
        raise FileExistsError("backup output already exists")
    if not PUBLIC_KEY.fullmatch(recipient):
        raise ValueError("expected an age X25519 public recipient")
    if (release_path is None) != (release_sha256 is None):
        raise ValueError("release path and pinned digest must be supplied together")
    if release_path is not None:
        release_path = Path(release_path).absolute()
        if (release_path.name != RELEASE or release_path.resolve(strict=True) != release_path
                or not release_path.is_file() or not re.fullmatch("[a-f0-9]{64}", release_sha256)):
            raise ValueError("invalid release path or pinned digest")
    root = Path(artifacts).resolve()
    with TemporaryDirectory(dir=output.parent) as temp, psycopg.connect(connect_timeout=5) as db:
        ciphertext = Path(temp) / "snapshot.age"
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        snapshot, captured, version = db.execute(
            "SELECT pg_export_snapshot(), transaction_timestamp(), current_setting('server_version_num')").fetchone()
        tables = db.execute("SELECT tablename FROM pg_tables WHERE schemaname=%s", (SCHEMA,)).fetchall()
        if sorted(row[0] for row in tables) != DATABASE_TABLES:
            raise ValueError("unrecognized Kernel PostgreSQL tables")
        counts = {}
        for table in [*DOCUMENTS, "events"]:
            eligible = " WHERE id NOT LIKE 'mobile-invite/%'" if table == "settings" else ""
            counts[table] = db.execute(f"SELECT count(*) FROM ceo_agent_kernel.{table}" + eligible).fetchone()[0]
        manifest = {"format": FORM, "snapshot_at": captured.astimezone(UTC).isoformat(), "server_version_num": version,
                    "snapshot_counts": counts, "artifact_files": {}, "digests": {}, "review_note": "未经人工抽验"}
        # This transaction exports the same MVCC snapshot imported by pg_dump.
        manifest["source_cutoff"] = source_cutoff(db, manifest["snapshot_at"])
        with process([age, "-r", recipient, "-o", ciphertext], env=child_environment(), stdin=subprocess.PIPE,
                     stdout=subprocess.DEVNULL) as encoder:
            with ZipFile(ZipStream(encoder.stdin), "w", compression=ZIP_STORED, allowZip64=True) as bundle:
                # pg_dump never receives unredacted device/invite rows. Its transaction imports this exact snapshot.
                args = [tool(pg_bin, "pg_dump"), "-w", "--format=custom", "--data-only", "--no-owner",
                        "--no-acl", "--schema=" + SCHEMA, "--snapshot=" + snapshot,
                        *["--exclude-table-data=" + SCHEMA + "." + t for t in (*SANITIZED, "schema_v1")]]
                with process(args, env=child_environment(database=True), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE) as dump, \
                        bundle.open("business.dump", "w", force_zip64=True) as dest:
                    manifest["digests"]["business.dump"] = copy_hash(dump.stdout, dest)
                    check_process(dump, "pg_dump")
                for name, query in SANITIZED.items():
                    entry = name + ".copy"
                    digest = hashlib.sha256()
                    with db.cursor().copy("COPY (" + query + ") TO STDOUT (FORMAT BINARY)") as copy, \
                            bundle.open(entry, "w", force_zip64=True) as dest:
                        for block in copy:
                            digest.update(block)
                            dest.write(block)
                    manifest["digests"][entry] = digest.hexdigest()
                for (raw,) in db.execute("SELECT data FROM ceo_agent_kernel.artifacts ORDER BY row_order"):
                    item = json.loads(raw)
                    path, name = artifact_file(root, item)
                    entry = "artifacts/" + name
                    with path.open("rb") as source, bundle.open(entry, "w", force_zip64=True) as dest:
                        digest = copy_hash(source, dest)
                    if digest != item["sha256"]:
                        raise ValueError("artifact hash differs from the snapshot")
                    manifest["digests"][entry] = digest
                    manifest["artifact_files"][item["artifact_id"]] = name
                if release_path is not None:
                    with release_path.open("rb") as src, bundle.open(RELEASE, "w", force_zip64=True) as dest:
                        if not is_zipfile(src):
                            raise ValueError("invalid private release ZIP")
                        src.seek(0)
                        if copy_hash(src, dest) != release_sha256:
                            raise ValueError("private release digest mismatch")
                    manifest["digests"][RELEASE] = release_sha256
                    manifest["release_sha256"] = release_sha256
                bundle.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False))
            encoder.stdin.close()
            check_process(encoder, "age encryption")
        with ciphertext.open("rb") as encrypted:
            digest = copy_hash(encrypted)
        # Publish only completed ciphertext, without overwriting a concurrent winner.
        os.link(ciphertext, output)
    return {"format": FORM, "snapshot_at": manifest["snapshot_at"], "sha256": digest, "bytes": output.stat().st_size,
            "snapshot_counts": counts, "source_cutoff":manifest["source_cutoff"], "artifact_count": len(manifest["artifact_files"]),
            "release_sha256": release_sha256, "review_note": "未经人工抽验"}


def verify_package(bundle):
    names = bundle.namelist()
    if (names.count("manifest.json") != 1 or len(names) != len(set(names))
            or bundle.getinfo("manifest.json").file_size > 32 * 1024 * 1024
            or any(info.compress_type != ZIP_STORED for info in bundle.infolist())):
        raise ValueError("invalid snapshot entries")
    manifest = json.loads(bundle.read("manifest.json"))
    if manifest.get("format") != FORM:
        raise ValueError("unsupported backup format")
    files = {"business.dump", "devices.copy", "settings.copy"}
    if "release_sha256" in manifest:
        digest = manifest["release_sha256"]
        if not isinstance(digest, str) or not re.fullmatch("[a-f0-9]{64}", digest) or manifest["digests"].get(RELEASE) != digest:
            raise ValueError("invalid private release digest")
        files.add(RELEASE)
    for aid, name in manifest["artifact_files"].items():
        if str(UUID(aid)) != aid or not re.fullmatch(re.escape(aid) + r"\.[a-zA-Z0-9]{1,12}", name):
            raise ValueError("invalid artifact filename")
        files.add("artifacts/" + name)
    if set(names) != files | {"manifest.json"} or set(manifest["digests"]) != files:
        raise ValueError("snapshot file inventory mismatch")
    for name, expected in manifest["digests"].items():
        with bundle.open(name) as entry:
            if copy_hash(entry) != expected:
                raise ValueError("snapshot entry digest mismatch")
    return manifest


def populate(target, bundle, manifest, temporary, workspace, pg_bin):
    # Generate tables, indexes and constraints from the installed Kernel migration.
    # Only data is imported from the trusted, hash-pinned archive.
    env = dict(child_environment(database=True), PGDATABASE=target, CEO_AGENT_DB_BACKEND="postgres")
    subprocess.run([sys.executable, "-B", "-c", "from services.control_plane.store import Store; Store()"], cwd=BASE,
                   env=env, check=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    # Some Windows pg_restore builds misread their binary stdin even when the archive is valid.
    dump = temporary / "business.dump"
    with bundle.open("business.dump") as src, dump.open("xb") as dest:
        shutil.copyfileobj(src, dest, BUF)
    with process([tool(pg_bin, "pg_restore"), "-w", "--data-only", "--exit-on-error", "--single-transaction",
                  "--no-owner", "--no-acl", "--dbname", target, dump], env=env, stdin=subprocess.DEVNULL,
                 stdout=subprocess.DEVNULL) as load:
        check_process(load, "pg_restore")
    with psycopg.connect(dbname=target, options="-c search_path=pg_catalog,ceo_agent_kernel") as db:
        for table in SANITIZED:
            with db.cursor().copy(f"COPY ceo_agent_kernel.{table}(id,data,row_order) FROM STDIN (FORMAT BINARY)") as copy, \
                    bundle.open(table + ".copy") as src:
                for block in iter(lambda: src.read(BUF), b""):
                    copy.write(block)
        records = {}
        for table in DOCUMENTS:
            records[table] = {}
            for key, raw in db.execute(f"SELECT id,data FROM ceo_agent_kernel.{table}"):
                item = json.loads(raw)
                if item.get(Store._key(table)) != key:
                    raise ValueError("restored record identity mismatch")
                records[table][key] = item
        counts = {table: len(rows) for table, rows in records.items()}
        counts["events"] = db.execute("SELECT count(*) FROM ceo_agent_kernel.events").fetchone()[0]
        if "snapshot_counts" in manifest and counts != manifest["snapshot_counts"]:
            raise ValueError("restored table counts differ from the read-only source snapshot")
        if "source_cutoff" in manifest:
            expected = manifest["source_cutoff"]
            if (not isinstance(expected, dict) or type(expected.get("event_cursor")) is not int or
                    source_cutoff(db, manifest["snapshot_at"]) != expected):
                raise ValueError("restored maximum event cursor and event digest differ from the source snapshot")
        verify_references(records)
        if set(records["artifacts"]) != set(manifest["artifact_files"]):
            raise ValueError("artifact metadata and files disagree")
        volume = temporary / "artifacts"
        volume.mkdir()
        for aid, name in manifest["artifact_files"].items():
            path = volume / name
            with bundle.open("artifacts/" + name) as src, path.open("xb") as dest:
                if copy_hash(src, dest) != records["artifacts"][aid]["sha256"]:
                    raise ValueError("restored artifact digest mismatch")
            db.execute("UPDATE artifacts SET data=(data::jsonb || jsonb_build_object('storage_path',%s::text))::text "
                       "WHERE id=%s", (str(workspace / "artifacts" / name), aid))
        db.execute("""INSERT INTO settings(id,data) VALUES ('execution','{"setting_id":"execution","enabled":false}')
            ON CONFLICT(id) DO UPDATE SET data=(settings.data::jsonb || '{"enabled":false}'::jsonb)::text""")
        for table in ("schedules", "routines", "coordinator_schedules"):
            db.execute(f"""UPDATE {table} SET data=(data::jsonb || '{{"enabled":false,"next_run_at":null}}')::text
                WHERE (data::jsonb->>'enabled')::boolean IS TRUE""")
        for table in ("outbox", "notifications"):
            db.execute(f"""UPDATE {table} SET data=(data::jsonb || '{{"status":"SUPPRESSED"}}')::text
                WHERE data::jsonb->>'status' IN ('PENDING','SENDING')""")
        if (any(item.get("token_hash") or item.get("status") != "REVOKED" for item in records["devices"].values())
                or any(key.startswith("mobile-invite/") or (key.startswith("mobile-device/") and
                       (item.get("revoked") is not True or "secret_hash" in item)) for key, item in records["settings"].items())):
            raise ValueError("restored device authority still active")


def restore_drill(encrypted, expected_sha256, identity, workspace, *, age="age", pg_bin=None, identity_text=None):
    if (identity is None) == (identity_text is None):
        raise ValueError("select exactly one recovery identity source")
    if identity_text is not None:
        identity_text = identity_text.strip()
        if not re.fullmatch(r"AGE-SECRET-KEY-1[023456789ACDEFGHJKLMNPQRSTUVWXYZ]{58}", identity_text):
            raise ValueError("expected one native age recovery identity")
    started = time.monotonic()
    workspace = Path(workspace).absolute()
    target = "ceo_drill_" + uuid4().hex
    with Path(encrypted).open("rb") as ciphertext:
        if copy_hash(ciphertext) != expected_sha256:
            raise ValueError("ciphertext digest mismatch")
        ciphertext.seek(0)
        if workspace.exists():
            raise FileExistsError("restore workspace already exists")
        with TemporaryDirectory(dir=workspace.parent) as tmp:
            temporary = Path(tmp)
            package = temporary / "snapshot.zip"
            command = [age, "-d", "-i", identity]
            if identity_text is not None:
                verified = temporary / "verified.age"
                with verified.open("xb") as copy:
                    if copy_hash(ciphertext, copy) != expected_sha256:
                        raise ValueError("staged ciphertext digest mismatch")
                command = [age, "-d", "-i", "-", str(verified)]
            with package.open("xb") as dest, process(command, env=child_environment(),
                    stdin=subprocess.PIPE if identity_text is not None else ciphertext, stdout=dest) as decoder:
                if identity_text is not None:
                    decoder.communicate((identity_text + "\n").encode("ascii"))
                    identity_text = None
                check_process(decoder, "age decryption")
            with ZipFile(package) as bundle, psycopg.connect(connect_timeout=5, autocommit=True) as admin:
                manifest = verify_package(bundle)
                address, listeners = admin.execute("SELECT host(inet_server_addr()), current_setting('listen_addresses')").fetchone()
                if (address not in ("127.0.0.1", "::1", None)
                        or any(x.strip() not in ("", "localhost", "127.0.0.1", "::1") for x in listeners.split(","))):
                    raise ValueError("restore requires a private local PostgreSQL drill cluster")
                name = sql.Identifier(target)
                admin.execute(sql.SQL("CREATE DATABASE {} TEMPLATE template0 ALLOW_CONNECTIONS false").format(name))
                try:
                    admin.execute(sql.SQL("REVOKE CONNECT ON DATABASE {} FROM PUBLIC").format(name))
                    admin.execute(sql.SQL("ALTER DATABASE {} ALLOW_CONNECTIONS true").format(name))
                    populate(target, bundle, manifest, temporary, workspace, pg_bin)
                    admin.execute(sql.SQL("ALTER DATABASE {} SET default_transaction_read_only=on").format(name))
                    if "release_sha256" in manifest:
                        with bundle.open(RELEASE) as src, (temporary / RELEASE).open("xb") as dest:
                            if copy_hash(src, dest) != manifest["release_sha256"]:
                                raise ValueError("restored private release digest mismatch")
                    workspace.mkdir(mode=0o700, exist_ok=False)
                    try:
                        (temporary / "artifacts").rename(workspace / "artifacts")
                        if "release_sha256" in manifest:
                            (temporary / RELEASE).rename(workspace / RELEASE)
                    except OSError:
                        if (workspace / "artifacts").exists() and not (temporary / "artifacts").exists():
                            (workspace / "artifacts").rename(temporary / "artifacts")
                        workspace.rmdir()
                        raise
                except BaseException:
                    admin.execute(sql.SQL("ALTER DATABASE {} ALLOW_CONNECTIONS false").format(name))
                    raise
    return {"database": target, "snapshot_at": manifest["snapshot_at"], "artifact_count": len(manifest["artifact_files"]),
            "reference_integrity_verified": True, "snapshot_counts": manifest.get("snapshot_counts"),
            "source_counts_verified": "snapshot_counts" in manifest, "source_cutoff":manifest.get("source_cutoff"),
            "source_cutoff_verified":"source_cutoff" in manifest, "release_sha256": manifest.get("release_sha256"),
            "restore_seconds": round(time.monotonic() - started, 3),
            "sha256": expected_sha256, "review_note": "未经人工抽验"}


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--pg-bin", type=Path)
    cli.add_argument("--age", default="age")
    modes = cli.add_subparsers(dest="mode", required=True)
    capture = modes.add_parser("export")
    capture.add_argument("--recipient-file", type=Path, required=True)
    capture.add_argument("--artifacts", type=Path, required=True)
    capture.add_argument("--output", type=Path, required=True)
    capture.add_argument("--release-path", type=Path, help="launcher-verified ceo-release.zip")
    capture.add_argument("--release-sha256", help="trusted launcher digest of the private release")
    drill = modes.add_parser("restore")
    drill.add_argument("--archive", type=Path, required=True)
    drill.add_argument("--sha256", required=True)
    drill.add_argument("--identity", type=Path, required=True)
    drill.add_argument("--workspace", type=Path, required=True)
    args = cli.parse_args()
    try:
        if args.mode == "export":
            result = export_backup(args.output, args.recipient_file.read_text("ascii").strip(),
                                   args.artifacts, pg_bin=args.pg_bin, age=args.age,
                                   release_path=args.release_path, release_sha256=args.release_sha256)
        else:
            result = restore_drill(args.archive, args.sha256, args.identity, args.workspace,
                                   pg_bin=args.pg_bin, age=args.age)
    except Exception as exc:
        cli.exit(1, f"{args.mode} failed ({type(exc).__name__}); snapshot or restore was not accepted.\n")
    print(json.dumps(result, ensure_ascii=False))
