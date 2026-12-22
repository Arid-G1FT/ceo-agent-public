"""Opt-in lab only. Self-hosted inference, append-only request identities, no remote provider."""
import json
import os
import sqlite3
import subprocess
import time
from contextlib import closing, contextmanager
from dataclasses import dataclass
from hashlib import file_digest
from http.client import HTTPConnection
from pathlib import Path
from zipfile import ZipFile

from services.control_plane.host_common import fingerprint
from services.evaluation.local import HOST

CONTEXT = 8192
MODEL = "qwen3-4b-instruct-2507-q5_k_m"
WEIGHTS = "5bde5e9d883622acb02bf77fe7dcbc56a8b9a9ad4be78a72ca23a532658b4ecb"
BUNDLE = "71436f810fce3195ce5f90603184cc14da31f5401c60d1624ef8c723ff74a0cd"
PORT = 16542


def validate_assets(assets):
    archive = assets / "vulkan-b13171.zip"
    binary = assets / "bin"
    weights = assets / "qwen3-4b-q5.gguf"
    for path, digest in ((archive, BUNDLE), (weights, WEIGHTS)):
        with path.open("rb") as stream:
            if file_digest(stream, "sha256").hexdigest() != digest:
                raise ValueError("unexpected local runtime or model")
    with ZipFile(archive) as files:
        entries = {Path(k).name: k for k in files.namelist() if not k.endswith("/")}
        if set(entries) != {p.name for p in binary.iterdir()}:
            raise ValueError("unexpected runtime contents")
        for name, src in entries.items():
            if (binary / name).read_bytes() != files.read(src):
                raise ValueError("unverified runtime binary")
    return binary / "llama-server.exe", weights


def _http(body=None):
    conn = HTTPConnection(HOST, PORT, timeout=180)
    try:
        if body is None:
            conn.request("GET", "/health")
        else:
            conn.request("POST", "/v1/chat/completions", json.dumps(body).encode(),
                         headers={"Content-Type": "application/json"})
        reply = conn.getresponse()
        data = reply.read()
        if body is None and reply.status == 503:
            return {}
        if reply.status != 200:
            raise RuntimeError(f"local inference HTTP {reply.status}")
        return json.loads(data)
    finally:
        conn.close()


@contextmanager
def local_model(assets, directory):
    import psutil

    exe, model = validate_assets(assets.resolve())
    root = str(directory.resolve())
    env = {k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR", "COMSPEC") if k in os.environ}
    env.update(HOME=root, USERPROFILE=root, TEMP=root, TMP=root, APPDATA=root, LOCALAPPDATA=root)
    args = [str(exe), "--model", str(model), "--alias", MODEL, "--host", HOST, "--port", str(PORT),
            "--offline", "--no-ui", "--no-agent", "--cors-origins", f"http://{HOST}:{PORT}",
            "--no-slots", "--no-warmup", "--no-cache-prompt",
            "--no-cache-idle-slots", "--cache-ram", "0", "--parallel", "1", "--no-context-shift",
            "--ctx-size", str(CONTEXT), "-ngl", "99"]
    with (directory / f"llama-{time.time_ns()}.log").open("xb") as log:
        child = subprocess.Popen(args, cwd=root, env=env, stdin=subprocess.DEVNULL, stdout=log,
                                 stderr=log, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        try:
            proc = psutil.Process(child.pid)

            def listening():
                if child.poll() is not None:
                    raise RuntimeError(f"local model exited {child.returncode}")
                return [(c.laddr.ip, c.laddr.port) for c in proc.net_connections(kind="tcp")
                        if c.status == psutil.CONN_LISTEN] == [(HOST, PORT)]

            def infer(body):
                if not listening():
                    raise RuntimeError("lost local model listener")
                return _http(body)

            deadline = time.monotonic() + 180
            while not (listening() and _http().get("status") == "ok"):
                if time.monotonic() >= deadline:
                    raise TimeoutError("model not ready")
                time.sleep(0.4)
            yield infer
        finally:
            if child.poll() is None:
                child.terminate()
            child.wait(timeout=20)


def request_body(prompt, schema, seed):
    return {"model": MODEL, "seed": seed, "temperature": 0.35, "top_p": 0.9, "max_tokens": 768,
            "cache_prompt": False, "stream": False, "messages": [{"role": "user", "content": prompt}],
            "response_format": {"type": "json_schema",
                                "json_schema": {"name": "reply", "strict": True, "schema": schema}}}


@dataclass(frozen=True)
class Receipt:
    ref: str
    input_tokens: int
    output_tokens: int
    start_us: int
    end_us: int
    reply: dict | None

    @property
    def usage(self):
        return {"ref": self.ref, "input_tokens": self.input_tokens, "output_tokens": self.output_tokens,
                "cash_micros": 0}


def _usage(data):
    amounts = data.get("usage", {})
    i, o, total = (amounts.get(k) for k in ("prompt_tokens", "completion_tokens", "total_tokens"))
    if (not all(type(n) is int and n >= 0 for n in (i, o, total))
            or not 0 < total == i + o <= CONTEXT or not data.get("id")):
        raise ValueError("invalid usage receipt, reservation retained")
    return i, o


def _receipt(row):
    data = json.loads(row["response"])
    i, o = _usage(data)
    ref = fingerprint([row["stamp"], row["start"], row["end"], data])
    if (ref != row["ref"] or data["id"] != row["remote"] or i + o != row["tokens"]
            or row["end"] < row["start"]):
        raise ValueError("receipt conflict")
    try:
        choice, = data["choices"]
        result = json.loads(choice["message"]["content"]) if choice["finish_reason"] == "stop" else None
    except (KeyError, TypeError, ValueError):
        result = None
    return Receipt(ref, i, o, row["start"], row["end"], result if isinstance(result, dict) else None)


class Journal:
    """One durable reservation at a time. Unknown transport outcomes require reconciliation."""
    def __init__(self, path, limits, *, history):
        if (set(history) != {"tokens", "requests", "cash_micros", "reserved"} or history["cash_micros"]
                or history["reserved"] or any(type(v) is not int or v < 0 for v in history.values())):
            raise ValueError("history must be reconciled and zero cash")
        self.path, self.limits, self.history = path, limits, history
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS bounds (id INTEGER PRIMARY KEY, data TEXT)")
            db.execute("""CREATE TABLE IF NOT EXISTS calls (
                bucket TEXT, op TEXT, stamp TEXT, start INTEGER, reserved INTEGER,
                request TEXT, response TEXT, remote TEXT UNIQUE, tokens INTEGER, end INTEGER, ref TEXT,
                PRIMARY KEY(bucket, op))""")
            config = json.dumps([history, limits, WEIGHTS, BUNDLE], sort_keys=True)
            db.execute("INSERT OR IGNORE INTO bounds VALUES(1, ?)", (config,))
            if db.execute("SELECT data FROM bounds WHERE id=1").fetchone()[0] != config:
                raise ValueError("journal configuration conflict")

    def totals(self):
        with closing(sqlite3.connect(self.path)) as db:
            n, used, reserved = db.execute(
                "SELECT count(*), coalesce(sum(tokens),0), coalesce(sum(reserved),0) FROM calls").fetchone()
        return {"requests": self.history["requests"] + n, "tokens": self.history["tokens"] + used,
                "reserved": reserved, "cash_micros": 0}

    def call(self, bucket, op, body, send):
        stamp = fingerprint([bucket, op, body])
        start = time.time_ns() // 1000
        with closing(sqlite3.connect(self.path)) as db:
            db.row_factory = sqlite3.Row
            with db:
                db.execute("BEGIN IMMEDIATE")
                if db.execute("SELECT 1 FROM calls WHERE reserved > 0").fetchone():
                    raise ValueError("outstanding model reservation")
                row = db.execute("SELECT * FROM calls WHERE bucket=? AND op=?", (bucket, op)).fetchone()
                if row:
                    if row["stamp"] != stamp or json.loads(row["request"]) != body:
                        raise ValueError("request conflict")
                    return _receipt(row)
                if send is None:
                    raise ValueError("missing model receipt")
                n, used = db.execute("SELECT count(*), coalesce(sum(tokens),0) FROM calls WHERE bucket=?",
                                     (bucket,)).fetchone()
                if n >= self.limits["requests"] or used + CONTEXT > self.limits["tokens"]:
                    raise ValueError("trial limit")
                db.execute("INSERT INTO calls(bucket,op,stamp,start,reserved,request) VALUES(?,?,?,?,?,?)",
                           (bucket, op, stamp, start, CONTEXT, json.dumps(body, ensure_ascii=False)))
            data = send(body)
            end = time.time_ns() // 1000
            raw = json.dumps(data, ensure_ascii=False)
            with db:
                db.execute("UPDATE calls SET response=?, end=? WHERE bucket=? AND op=?", (raw, end, bucket, op))
            i, o = _usage(data)
            with db:
                if db.execute("SELECT 1 FROM calls WHERE remote=?", (data["id"],)).fetchone():
                    raise ValueError("duplicate receipt")
                db.execute("UPDATE calls SET reserved=0,tokens=?,remote=?,ref=? WHERE bucket=? AND op=?",
                           (i + o, data["id"], fingerprint([stamp, start, end, data]), bucket, op))
            return _receipt(db.execute("SELECT * FROM calls WHERE bucket=? AND op=?", (bucket, op)).fetchone())
