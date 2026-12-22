"""Publish an age-encrypted PostgreSQL export to a separately bound private bucket."""
import argparse
import base64
from datetime import datetime, timedelta
import hashlib
import json
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit


# California storage confirmed by the independent Files view of the private validation bucket.
APPROVED_BUCKET_SHA256 = "510e062a8535247affc36841541f30eb9cb361477fe8029fa52009737422a853"


def object_identity(receipt):
    digest = receipt["sha256"]
    captured = datetime.fromisoformat(receipt["snapshot_at"])
    prefixes = {"ceo-pg-backup/v1": "ceo-pg/v1", "ceo-transport-probe/v1": "preflight/v1"}
    if (receipt["format"] not in prefixes or not re.fullmatch(r"[a-f0-9]{64}", digest)
            or captured.utcoffset() != timedelta(0) or type(receipt["bytes"]) is not int):
        raise ValueError("invalid PostgreSQL export receipt")
    if "source_cutoff" in receipt:
        cutoff = receipt["source_cutoff"]
        if (not isinstance(cutoff, dict) or set(cutoff) != {"snapshot_at", "event_cursor", "event_sha256"}
                or cutoff["snapshot_at"] != receipt["snapshot_at"]
                or type(cutoff["event_cursor"]) is not int or cutoff["event_cursor"] < 0
                or (cutoff["event_cursor"] == 0 and cutoff["event_sha256"] is not None)
                or (cutoff["event_cursor"] > 0 and not re.fullmatch("[a-f0-9]{64}", str(cutoff["event_sha256"])))):
            raise ValueError("invalid snapshot event cutoff")
    key = f"{prefixes[receipt['format']]}/{captured:%Y/%m/%d}/{digest}.age"
    metadata = {"sha256": digest, "snapshot-at": captured.isoformat(), "format": receipt["format"]}
    return key, metadata


def publish(client, bucket, ciphertext, receipt):
    key, metadata = object_identity(receipt)
    created = True
    with ciphertext.open("rb") as source:
        if source.readline(32) != b"age-encryption.org/v1\n" or os.fstat(source.fileno()).st_size != receipt["bytes"]:
            raise ValueError("expected complete age ciphertext")
        source.seek(0)
        if hashlib.file_digest(source, "sha256").hexdigest() != receipt["sha256"]:
            raise ValueError("local ciphertext digest differs")
        source.seek(0)
        try:
            client.put_object(Bucket=bucket, Key=key, Body=source, IfNoneMatch="*", ContentLength=receipt["bytes"],
                              ContentType="application/octet-stream", Metadata=metadata)
        except Exception as exc:
            if getattr(exc, "response", {}).get("ResponseMetadata", {}).get("HTTPStatusCode") != 412:
                raise
            created = False
    return {**verify_stored(client, bucket, receipt), "created": created}


def verify_stored(client, bucket, receipt):
    key, metadata = object_identity(receipt)
    remote = client.get_object(Bucket=bucket, Key=key)
    body = remote["Body"]
    try:
        if remote.get("ContentLength") != receipt["bytes"] or remote.get("Metadata") != metadata:
            raise ValueError("remote ciphertext metadata differs")
        observed = hashlib.sha256()
        for block in iter(lambda: body.read(256 * 1024), b""):
            observed.update(block)
        if observed.hexdigest() != receipt["sha256"]:
            raise ValueError("remote ciphertext digest differs")
    finally:
        body.close()
    result = {"key": key, "remote_sha256": receipt["sha256"], "bytes": receipt["bytes"],
              "snapshot_at": metadata["snapshot-at"], "bucket_name_sha256": hashlib.sha256(bucket.encode()).hexdigest(),
              "review_note": "未经人工抽验"}
    if receipt.get("release_sha256"):
        result["release_sha256"] = receipt["release_sha256"]
    if "source_cutoff" in receipt:
        result["source_cutoff"] = receipt["source_cutoff"]
    return result


def destination(*, preflight=False):
    import boto3
    url = urlsplit(os.environ["CEO_OFFSITE_ENDPOINT"])
    if (url.scheme != "https" or not (url.hostname or "").endswith(".storageapi.dev") or url.port not in (None, 443)
            or url.username or url.password or url.path not in ("", "/") or url.query or url.fragment):
        raise ValueError("unexpected Railway backup endpoint")
    if not all(os.environ.get(k) for k in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_DEFAULT_REGION",
                                         "CEO_OFFSITE_BUCKET")):
        raise RuntimeError("dedicated backup bucket references are required")
    bucket = os.environ["CEO_OFFSITE_BUCKET"]
    if not preflight and hashlib.sha256(bucket.encode()).hexdigest() != APPROVED_BUCKET_SHA256:
        raise ValueError("unverified backup bucket identity")
    return boto3.client("s3", endpoint_url=url.geturl()), bucket


def transport_probe(client, bucket, directory):
    # Official age 1.3.2 encrypted the fixed public marker below to its README example recipient.
    # Plaintext: CEO Agent cross-region transport test. Synthetic public marker only. (with trailing LF)
    path = directory / "transport-probe.age"
    path.write_bytes(base64.b64decode(
        "YWdlLWVuY3J5cHRpb24ub3JnL3YxCi0+IFgyNTUxOSBrS1FjbldnakhpYUNKU0ZuVGxScDJkWUV5L0dyaHJVMmtt"
        "ZFRWSFNkSkdNCi9oaXlEcGU5MHBHR3FQVlk1N1N2bnJ4dTRGdDlHQjFCTUQ0YkhOdGhCdmsKLS0tIGlNN1FRQU94"
        "dHhUdGpGT3ZEZG1BMnEwNFo0ZkU4RU9TbG5oQ2pDOEZKVFUK/W4npSHo7a1PXo6hWRyP/pbGXTTKbC/kfoEfCV92"
        "uXhwt+PP1zpcsoxVG93x5GKzYSPM0SxbET4w/Hfe5nhfkhmgH5f8CR2aeSiyuwexqejjlOlXzIEK1UxKvQyaVfhv7"
        "BOzJXI="))
    meta = {"format": "ceo-transport-probe/v1", "snapshot_at": "2026-11-18T11:41:33.982706+00:00",
            "sha256": "4f07e2181526e87a5af56e76dc49ba2ce7f1b6d55b965cadfce256827e30b597", "bytes": 269}
    first = publish(client, bucket, path, meta)
    replay = publish(client, bucket, path, meta)
    if replay["created"]:
        raise ValueError("conditional object creation unsupported")
    return {**first, "replay_created": False, "business_backup": False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--verify-transfer", action="store_true")
    parser.add_argument("ciphertext", type=Path, nargs="?")
    parser.add_argument("export_receipt", type=Path, nargs="?")
    args = parser.parse_args()
    if args.verify_transfer:
        try:
            with TemporaryDirectory() as tmp:
                client, bucket = destination(preflight=True)
                report = transport_probe(client, bucket, Path(tmp))
            print("CEO_OFFSITE_PROBE " + json.dumps({**report, "state": "verified",
                  "deployment_id": os.environ.get("RAILWAY_DEPLOYMENT_ID")}, ensure_ascii=False), flush=True)
        except Exception as exc:
            response = getattr(exc, "response", {})
            print("CEO_OFFSITE_PROBE " + json.dumps({"state": "failed", "error_type": type(exc).__name__,
                  "http_status": response.get("ResponseMetadata", {}).get("HTTPStatusCode"),
                  "deployment_id": os.environ.get("RAILWAY_DEPLOYMENT_ID"), "review_note": "未经人工抽验"},
                  ensure_ascii=False), flush=True)
            raise SystemExit(1)
        return
    if not args.ciphertext or not args.export_receipt:
        parser.error("ciphertext and export_receipt are required")
    client, bucket = destination()
    receipt = json.loads(args.export_receipt.read_text(encoding="utf-8"))
    print(json.dumps(publish(client, bucket, args.ciphertext, receipt), ensure_ascii=False))


if __name__ == "__main__":
    main()
