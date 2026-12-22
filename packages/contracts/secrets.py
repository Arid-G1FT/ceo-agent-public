"""Reject recognizable credentials without retaining or echoing their value."""
import json
import re

SECRET = re.compile(r'(?i)(bearer\s+\S+|(?:api[_-]?key|access[_-]?token|refresh[_-]?token|token|password|secret|cookie|authorization|密码|密钥)[\"\x27]?\s*[:=：]\s*\S+|-----BEGIN (?:\w+ )?PRIVATE KEY-----|\bsk-[A-Za-z0-9_-]{16,})')
KEYS = {'apikey', 'token', 'accesstoken', 'refreshtoken', 'oauth', 'cookie', 'authorization', 'password', 'secret', '密码', '密钥'}


def contains_secret(value, depth=0):
    if depth > 12:
        return True
    if isinstance(value, dict):
        return any(str(key).lower().replace('_', '').replace('-', '') in KEYS or contains_secret(item, depth+1) for key, item in value.items())
    if isinstance(value, (list, tuple)):
        return any(contains_secret(item, depth+1) for item in value)
    if not isinstance(value, str):
        return False
    if SECRET.search(value):
        return True
    if value.lstrip().startswith(('{', '[', '"')):
        try:
            return contains_secret(json.loads(value), depth+1)
        except (ValueError, RecursionError):
            pass
    return False
