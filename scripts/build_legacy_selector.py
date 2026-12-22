"""Offline, one-release bridge for an explicitly identified legacy Windows supervisor.

Build only. Never install, edit a live environment or change the approved Kernel.
The original PyPI 0.54.0 wheel is the rollback package. Do not publish this wheel.
"""
import argparse
from base64 import urlsafe_b64encode
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import re
from zipfile import ZipFile, ZipInfo

ORIGINAL = "505bdb0f318731d45f1f712071fc781a8981f6847a31c902c9f5e652d4f67faf"
VERSION = "0.54.0+ceo.selector2"
OUTPUT = f"uvicorn-{VERSION}-py3-none-any.whl"
INFO = "uvicorn-0.54.0.dist-info"
MARK = b'    if sys.platform == "win32" and not use_subprocess:'
MANAGED = br'''    if (sys.platform == "win32" and sys.argv[1:2] == ["serve"] and "--supervised" in sys.argv
            and sys.argv[0].replace("\\", "/").endswith("/releases/kernel-__BUILD_PREFIX__/scripts/local_kernel.py")):
        builds = [arg[8:] if "=" in arg else next(iter(sys.argv[i + 1:i + 2]), "")
                  for i, arg in enumerate(sys.argv) if arg == "--build" or arg.startswith("--build=")]
        if builds == ["__BUILD_ID__"]:
            use_subprocess = True
'''


def convert(name, data, build_id):
    if not re.fullmatch(r"[0-9a-f]{40}", build_id):
        raise ValueError("explicit 40-character legacy release build required")
    if name == "uvicorn/loops/asyncio.py":
        if data.count(MARK) != 1:
            raise ValueError("unexpected loop factory")
        return data.replace(MARK, MANAGED.replace(b"__BUILD_PREFIX__", build_id[:12].encode()).replace(b"__BUILD_ID__", build_id.encode()) + MARK, 1)
    if name in ("uvicorn/__init__.py", f"{INFO}/METADATA"):
        return data.replace(b"0.54.0", VERSION.encode(), 1)
    return data


def build(source, destination, build_id):
    if not re.fullmatch(r"[0-9a-f]{40}", build_id):
        raise ValueError("explicit 40-character legacy release build required")
    raw = source.read_bytes()
    if sha256(raw).hexdigest() != ORIGINAL:
        raise ValueError("unexpected Uvicorn wheel digest")
    records = []
    target = destination / OUTPUT
    with ZipFile(BytesIO(raw)) as package, target.open("xb") as file, ZipFile(file, "w") as wheel:
        for name in package.namelist():
            if name == f"{INFO}/RECORD":
                continue
            data = convert(name, package.read(name), build_id)
            path = name.replace(INFO, f"uvicorn-{VERSION}.dist-info")
            wheel.writestr(ZipInfo(path), data)
            digest = urlsafe_b64encode(sha256(data).digest()).rstrip(b"=").decode()
            records.append(f"{path},sha256={digest},{len(data)}\n")
        record = f"uvicorn-{VERSION}.dist-info/RECORD"
        wheel.writestr(ZipInfo(record), "".join(records) + f"{record},,\n")
    return target


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("wheel", type=Path)
    parser.add_argument("destination", type=Path)
    parser.add_argument("--build", required=True, help="exact legacy supervisor release SHA")
    args = parser.parse_args()
    result = build(args.wheel, args.destination, args.build)
    print(result.name, sha256(result.read_bytes()).hexdigest())
