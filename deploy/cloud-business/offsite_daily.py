"""One encrypted daily snapshot of the private validation service, using its dedicated backup binding."""
from datetime import date, datetime, timedelta, timezone
import hashlib
import io
import json
import os
from pathlib import Path
import platform
import tarfile
from tempfile import TemporaryDirectory
import time
from urllib.request import urlopen
from urllib.parse import urlsplit


AGE_VERSION = "1.3.2"
AGE = {
    "x86_64": ("amd64", "cbe24006683f8eb669266162894b9a522a1af52f2665fbc63a4bb032ed26ac10"),
    "aarch64": ("arm64", "6b8dc4333c53a5a57c9e5834e3a48f92605d7154014cd07269ff3327db5d37f4"),
}


def install_age(directory):
    architecture, digest = AGE[platform.machine()]
    name = f"age-v{AGE_VERSION}-linux-{architecture}.tar.gz"
    url = f"https://github.com/FiloSottile/age/releases/download/v{AGE_VERSION}/{name}"
    with urlopen(url, timeout=45) as response:
        data = response.read(24 * 1024 * 1024)
    if hashlib.sha256(data).hexdigest() != digest:
        raise ValueError("age release integrity check failed")
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
        member = archive.getmember("age/age")
        if not member.isfile() or member.size > 32 * 1024 * 1024:
            raise ValueError("unexpected age release member")
        target = directory / "age"
        with archive.extractfile(member) as binary:
            target.write_bytes(binary.read())
    target.chmod(0o700)
    return target


def backup_binding(bucket, endpoint, recipient):
    parsed = urlsplit(endpoint)
    if (parsed.scheme != "https" or not parsed.hostname or parsed.port not in (None, 443)
            or parsed.username or parsed.password or parsed.query or parsed.fragment or parsed.path not in ("", "/")):
        raise ValueError("invalid backup endpoint")
    destination = json.dumps([bucket, "https://" + parsed.hostname.lower()], separators=(",", ":"))
    return {"destination_sha256": hashlib.sha256(destination.encode()).hexdigest(),
            "recipient_sha256": hashlib.sha256(recipient.encode("ascii")).hexdigest()}


def bound_queue(spool, binding):
    scope = hashlib.sha256(json.dumps(binding, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    queue = spool / ("target-" + scope)
    queue.mkdir(mode=0o700, exist_ok=True)
    if queue.resolve() != queue or not queue.is_dir():
        raise ValueError("unexpected backup queue path")
    return queue


def snapshot_date(receipt):
    captured = datetime.fromisoformat(receipt["snapshot_at"])
    if captured.utcoffset() != timedelta(0):
        raise ValueError("expected a UTC snapshot timestamp")
    return captured.date()


def write_receipt(path, receipt):
    with path.open("w", encoding="utf-8") as output:
        json.dump(receipt, output)
        output.flush()
        os.fsync(output.fileno())


def sync_directory(path):
    if os.name == "posix":
        fd = os.open(path, os.O_DIRECTORY | os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def back_up_day(spool, day, capture, upload, *, binding=None):
    # Called under the dedicated process lock. Keep the captured bytes for a retry until GET verification.
    slot = spool / day.isoformat()
    if slot.resolve() != slot:
        raise ValueError("unexpected date slot path")
    if not slot.exists():
        with TemporaryDirectory(dir=spool) as stage:
            prepared = Path(stage) / "ready"
            prepared.mkdir(mode=0o700)
            candidate = prepared / "snapshot.age"
            receipt = capture(candidate)
            actual_day = snapshot_date(receipt)
            if actual_day < day:
                raise ValueError("snapshot preceded the requested UTC day")
            slot = spool / actual_day.isoformat()
            if slot.resolve() != slot:
                raise ValueError("unexpected snapshot slot path")
            if not slot.exists():
                if binding is not None:
                    receipt = {**receipt, "binding": binding}
                with candidate.open("r+b") as completed:
                    os.fsync(completed.fileno())
                write_receipt(prepared / "capture.json", receipt)
                sync_directory(prepared)
                prepared.rename(slot)
                sync_directory(spool)
    ciphertext = slot / "snapshot.age"
    receipt = json.loads((slot / "capture.json").read_text("utf-8"))
    if receipt.get("binding") != binding:
        raise ValueError("capture binding differs from the configured destination and recipient")
    if binding is not None and snapshot_date(receipt).isoformat() != slot.name:
        raise ValueError("capture stored under the wrong UTC day")
    confirmed = slot / "remote.json"
    cached = confirmed.exists()
    if cached:
        remote = json.loads(confirmed.read_text("utf-8"))
        if remote.get("binding") != binding:
            raise ValueError("remote receipt binding differs from the configured destination and recipient")
    else:
        remote = upload(ciphertext, receipt)
        if binding is not None:
            remote = {**remote, "binding": binding}
    if binding is not None and (remote.get("remote_sha256") != receipt["sha256"] or snapshot_date(remote) != snapshot_date(receipt) or
            datetime.fromisoformat(remote["snapshot_at"]) != datetime.fromisoformat(receipt["snapshot_at"])):
        raise ValueError("remote receipt differs from its capture")
    if not cached:
        pending = slot / "remote.pending"
        write_receipt(pending, remote)
        pending.replace(confirmed)
        sync_directory(slot)
    if ciphertext.exists():
        ciphertext.unlink()
        sync_directory(slot)
    return remote


def staged_days(queue):
    for slot in sorted(queue.glob("????-??-??")):
        try:
            day = date.fromisoformat(slot.name)
        except ValueError:
            continue
        if (slot.resolve() == slot and (slot / "capture.json").is_file() and not (slot / "remote.json").exists()):
            yield day


def pending_days(spool, today):
    return [today, *(day for day in staged_days(spool) if day < today)]


def held_previous_days(spool, active_queue):
    held = []
    for queue in sorted(spool.glob("target-*")):
        if queue != active_queue and queue.resolve() == queue and queue.is_dir():
            held.extend(staged_days(queue))
    return sorted(held)


def attempt_days(spool, today, capture, upload, *, binding=None):
    results, errors = [], []
    for day in pending_days(spool, today):
        try:
            receipt = back_up_day(spool, day, capture, upload, binding=binding)
            actual = snapshot_date(receipt) if "snapshot_at" in receipt else day
            results.append((actual, receipt))
            if actual != day:
                errors.append((day, "SnapshotDayMissed"))
        except Exception as exc:
            errors.append((day, type(exc).__name__))
    return results, errors


def weekly_sample(queue, today, binding, verify):
    monday = today - timedelta(days=today.weekday())
    checked = queue / f"week-{monday.isoformat()}.json"
    if checked.is_file():
        return None
    selection = checked.with_suffix(".selected")
    pending = checked.with_suffix(".pending")
    if selection.exists():
        selected_day = date.fromisoformat(json.loads(selection.read_text("utf-8"))["day"])
        sample = queue / selected_day.isoformat()
    else:
        archived = sorted(p.parent for p in queue.glob("????-??-??/remote.json")
                          if p.parent.name < today.isoformat() and p.resolve() == p)
        if not archived:
            return None
        previous = [slot for slot in archived if slot.name < monday.isoformat()]
        sample = previous[(monday.toordinal() // 7) % len(previous)] if previous else archived[0]
        write_receipt(pending, {"day": sample.name})
        pending.replace(selection)
        sync_directory(queue)
    if sample.resolve() != sample:
        raise ValueError("unexpected weekly sample path")
    capture = json.loads((sample / "capture.json").read_text("utf-8"))
    if (capture.get("binding") != binding or capture.get("format") != "ceo-pg-backup/v1"
            or snapshot_date(capture).isoformat() != sample.name):
        raise ValueError("weekly sample has unexpected capture identity")
    receipt = {**verify(capture), "binding": binding, "week_start_utc": monday.isoformat()}
    write_receipt(pending, receipt)
    pending.replace(checked)
    sync_directory(queue)
    return receipt


def main():
    import psycopg
    from pgserver._commands import POSTGRES_BIN_PATH
    from offsite_object import destination, publish, verify_stored
    from pg_recovery import export_backup
    from volume_server import APP_DIR, APP_USER, DATABASE, check_target, private_workspace, writer

    deployment = check_target(os.environ, Path("/proc/self/mountinfo").read_text())
    os.umask(0o077)
    root = private_workspace()
    spool = root / "offsite"
    spool.mkdir(mode=0o700, exist_ok=True)
    if spool.resolve() != spool or spool.stat().st_mode & 0o077:
        raise ValueError("unexpected offsite spool")
    recipient = os.environ["CEO_OFFSITE_RECIPIENT"]
    release = os.environ["CEO_OFFSITE_RELEASE_SHA256"]
    client, bucket = destination()
    binding = backup_binding(bucket, client.meta.endpoint_url, recipient)
    os.environ.update(PGHOST=str(root / "socket"), PGPORT="5432", PGDATABASE=DATABASE, PGUSER=APP_USER,
                      PGPASSFILE=str(root / "no-pgpass"))

    def capture(path):
        if not (root / "business-receipt.json").is_file():
            raise RuntimeError("business initialization pending")
        with psycopg.connect(connect_timeout=5) as db:
            db.execute("SELECT 1 FROM ceo_agent_kernel.schema_v1")
        with TemporaryDirectory(dir=spool) as tools:
            return export_backup(path, recipient, root / "reports", age=install_age(Path(tools)),
                                 pg_bin=POSTGRES_BIN_PATH, release_path=APP_DIR / "ceo-release.zip",
                                 release_sha256=release)

    last_logged = None
    delay = 60
    with writer(spool):
        queue = bound_queue(spool, binding)
        if any(spool.glob("????-??-??/capture.json")) or any(spool.glob("????-??-??/remote.json")):
            print("CEO_BACKUP " + json.dumps({"state": "legacy_binding_unverified", "deployment_id": deployment,
                  "review_note": "未经人工抽验"}, ensure_ascii=False), flush=True)
        held = held_previous_days(spool, queue)
        if held:
            print("CEO_BACKUP " + json.dumps({"state": "held_previous_binding", "count": len(held),
                  "oldest_day": held[0].isoformat(), "deployment_id": deployment, "review_note": "未经人工抽验"},
                  ensure_ascii=False), flush=True)
        while True:
            day = datetime.now(timezone.utc).date()
            try:
                verified, errors = attempt_days(queue, day, capture, lambda path, meta: publish(client, bucket, path, meta),
                                                binding=binding)
                for pending, receipt in verified:
                    if pending < day or last_logged != pending:
                        print("CEO_BACKUP " + json.dumps({**receipt, "state": "verified", "deployment_id": deployment},
                                                         ensure_ascii=False), flush=True)
                        if pending >= day:
                            last_logged = pending
            except Exception as exc:
                errors = [(day, type(exc).__name__)]
            try:
                sample = weekly_sample(queue, day, binding, lambda meta: verify_stored(client, bucket, meta))
                if sample:
                    print("CEO_BACKUP " + json.dumps({**sample, "state": "weekly_verified",
                          "deployment_id": deployment}, ensure_ascii=False), flush=True)
            except Exception as exc:
                errors.append((day, "WeeklyCheck" + type(exc).__name__))
            for failed_day, error in errors:
                print("CEO_BACKUP " + json.dumps({"state": "retry_pending", "deployment_id": deployment,
                      "day": failed_day.isoformat(), "error_type": error, "review_note": "未经人工抽验"}, ensure_ascii=False),
                      flush=True)
            if errors:
                time.sleep(delay)
                delay = min(3600, delay * 2)
                continue
            delay = 60
            time.sleep(30)


if __name__ == "__main__":
    main()
