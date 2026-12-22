"""Wire bounds shared by the authenticated SSH client and cloud operator."""
from base64 import b64decode, b64encode
import json
import math
import re


MAX_FRAME = 3 * 1024 * 1024
PROTOCOL = "ceo-deerflow-stdio/v1"


def _unique(pairs):
    value = dict(pairs)
    if len(value) != len(pairs):
        raise ValueError("Duplicate operator JSON key")
    return value


def _finite(value):
    result = float(value)
    if not math.isfinite(result):
        raise ValueError("Nonfinite operator number")
    return result


def decode_frame(raw):
    if type(raw) is not bytes or not raw or len(raw) > MAX_FRAME:
        raise ValueError("Invalid operator frame size")
    try:
        result = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique,
                            parse_float=_finite, parse_constant=_finite)
    except (ValueError, RecursionError):
        raise ValueError("Invalid operator frame JSON") from None
    if not isinstance(result, dict):
        raise ValueError("Expected an operator frame object")
    return result


def encode_line(frame):
    raw = json.dumps(frame, allow_nan=False, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if not raw or len(raw) > MAX_FRAME:
        raise ValueError("Invalid operator frame size")
    return raw + b"\n"


def decode_line(raw):
    if type(raw) is not bytes or not raw.endswith(b"\n"):
        raise ValueError("Incomplete operator frame")
    return decode_frame(raw[:-1])


def handshake(nonce, release_sha256, scope_sha256):
    for value, size in ((nonce, 32), (release_sha256, 64), (scope_sha256, 64)):
        if type(value) is not str or re.fullmatch("[0-9a-f]{" + str(size) + "}", value) is None:
            raise ValueError("Invalid operator handshake binding")
    return {"protocol": PROTOCOL, "nonce": nonce,
            "release_sha256": release_sha256, "scope_sha256": scope_sha256}


def validate_request(frame, sequence):
    if (not isinstance(frame, dict) or set(frame) != {"seq", "method", "path", "body_base64"}
            or type(frame["seq"]) is not int or frame["seq"] != sequence
            or frame["method"] not in ("GET", "POST") or type(frame["path"]) is not str
            or re.fullmatch(r"/[a-z0-9/-]{1,191}", frame["path"]) is None
            or (frame["body_base64"] is not None and
                (type(frame["body_base64"]) is not str or len(frame["body_base64"]) > 1400000))):
        raise ValueError("Invalid operator request frame")


def response_body(frame, sequence):
    if (not isinstance(frame, dict) or set(frame) != {"seq", "status", "content_type", "body_base64"}
            or type(frame["seq"]) is not int or frame["seq"] != sequence
            or type(frame["status"]) is not int or not 100 <= frame["status"] <= 599
            or type(frame["content_type"]) is not str or len(frame["content_type"]) > 128
            or re.fullmatch(r"[A-Za-z0-9/;= ._-]+", frame["content_type"]) is None
            or type(frame["body_base64"]) is not str or len(frame["body_base64"]) > 2796204):
        raise ValueError("Invalid operator response frame")
    raw = b64decode(frame["body_base64"], validate=True)
    if len(raw) > 2 * 1024 * 1024 or b64encode(raw).decode("ascii") != frame["body_base64"]:
        raise ValueError("Invalid operator response body")
    return raw
