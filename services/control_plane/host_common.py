"""Shared transaction, input and identity checks for the host and its owner commands."""
import hashlib
import json

from fastapi import HTTPException

from packages.contracts.schemas import new_id
from packages.contracts.secrets import contains_secret


def get(db, table, key):
    try:
        return db.get(table, key)
    except KeyError:
        raise HTTPException(404, f"{table} item not found")


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def reject_secret(value):
    if contains_secret(value):
        raise HTTPException(422, "secret-like content rejected; content not retained")


def emit(db, project_id, kind, payload):
    return db.event(project_id, kind, payload, new_id())


def locked(db):
    # SQLite serializes the local single-user command before reading the lease.
    if not db._local.db.in_transaction:
        db._local.db.execute("BEGIN IMMEDIATE")


def registered(db, identity):
    records = db.list("host_capabilities", "capability_id", fingerprint(identity))
    if not records:
        raise HTTPException(403, "host identity must declare capabilities first")
    return records[0]
