"""Select one original private engineering binding; never infer a roster or a grant."""
from fastapi import HTTPException


def original_binding(work):
    binding_keys = [k for k in ("succession", "initial_roster") if k in work]
    if not binding_keys:
        return None
    if len(binding_keys) != 1 or not isinstance(work[binding_keys[0]], dict):
        raise HTTPException(403, "ambiguous or malformed original native roster")
    value = work[binding_keys[0]]
    if binding_keys[0] == "initial_roster" and (not value.get("digest") or value.get("seat_source_v1") != "dsh"
            or value.get("kind") != "INITIAL" or value.get("method") != "WINDOWS_HELLO_INITIAL"):
        raise HTTPException(403, "invalid initial private DSH roster")
    return value


def require_original(work):
    value = original_binding(work)
    if value is None:
        raise HTTPException(403, "original private engineering roster required")
    return value
