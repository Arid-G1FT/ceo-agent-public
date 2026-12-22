"""Offline verification of the December 12 handoff. No database access or content storage."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import re

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, Response

ROOT = Path(__file__).resolve().parent
LIMIT = 1024 * 1024
BASELINE = {
    "record": {"name": "实测记录.json", "bytes": 12881,
               "sha256": "ec9d5a4dab3e5da58c215414fdcd104a15855f818176e0bfe1381ad209ab6674"},
    "index": {"name": "工程证据索引.md", "bytes": 5525,
              "sha256": "f5908c2446b1f83f00d9842f48f97d096f93f0a427e2e49eb0c5720aba561303"},
    "review": {"name": "跨分支协作验收说明.md", "bytes": 12363,
               "sha256": "0536ed6a9e4ae2c2c8ba97a319e1ee56f22c4ea3b47f52854c98f310ad862580"},
}


def verify(data, reference):
    actual = None if data is None else sha256(data).hexdigest()
    length = None if data is None else len(data)
    matches = actual == reference["sha256"] and length == reference["bytes"]
    return {"name": reference["name"], "expected": reference["sha256"], "expected_bytes": reference["bytes"],
            "actual": actual, "actual_bytes": length,
            "status": "MISSING" if data is None else ("MATCH" if matches else "MISMATCH")}


def inspect_directory(directory, baseline=BASELINE):
    results = {}
    for key, reference in baseline.items():
        path = directory / reference["name"] if directory else None
        data = None
        if path and path.is_file() and not path.is_symlink() and path.stat().st_size <= LIMIT:
            data = path.read_bytes()
        results[key] = verify(data, reference)
    return results


def create_app(directory=None):
    app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)

    @app.middleware("http")
    async def private(request, next_handler):
        host = request.headers.get("host", "")
        origin = request.headers.get("origin", "http://" + host)
        if (not re.fullmatch(r"127\.0\.0\.1(:\d{1,5})?", host) or origin != "http://" + host
                or request.headers.get("sec-fetch-site", "none") not in ("same-origin", "none")):
            return Response(status_code=403)
        if request.query_params:
            return Response(status_code=400)
        result = await next_handler(request)
        result.headers.update({"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "default-src 'none'; style-src 'self'; script-src 'self'; "
                                       "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"})
        return result

    @app.get("/")
    def home():
        return FileResponse(ROOT / "index.html")

    @app.get("/checks")
    def checks():
        return inspect_directory(directory)

    @app.get("/assets/{asset}")
    def static(asset: str):
        if asset not in ("verify.js", "verify.css"):
            raise HTTPException(404)
        return FileResponse(ROOT / asset, media_type="text/javascript" if asset.endswith(".js") else "text/css")

    @app.post("/verify/{key}")
    async def check(key: str, request: Request):
        if key not in BASELINE:
            raise HTTPException(404)
        data = bytearray()
        async for chunk in request.stream():
            if len(data) + len(chunk) > LIMIT:
                raise HTTPException(413)
            data.extend(chunk)
        return verify(data, BASELINE[key])

    return app


if __name__ == "__main__":
    import uvicorn
    parser = argparse.ArgumentParser()
    parser.add_argument("--directory", type=Path, help="Approved source directory. Reads three fixed filenames only.")
    parser.add_argument("--check", action="store_true", help="Print verification receipts and exit.")
    parser.add_argument("--port", type=int, default=8768)
    args = parser.parse_args()
    if args.check:
        receipts = inspect_directory(args.directory)
        print(json.dumps(receipts, ensure_ascii=False))
        raise SystemExit(0 if all(row["status"] == "MATCH" for row in receipts.values()) else 1)
    uvicorn.run(create_app(args.directory), host="127.0.0.1", port=args.port, access_log=False)
