"""Worker-requested baseline snapshot. No arbitrary host paths, processes, or network access."""
import hashlib
import os
from pathlib import Path, PureWindowsPath
import re
import stat
import tempfile

from fastapi import HTTPException

from services.control_plane import governance
from services.control_plane.host_common import fingerprint, get, locked, reject_secret
from services.control_plane.planning import delivery, persist, require

SOURCE_TYPES = {".html", ".css", ".js", ".cjs", ".mjs", ".ts", ".tsx", ".jsx", ".json", ".py",
                ".md", ".vue", ".svg", ".txt", ".xml", ".scss", ".yaml", ".yml", ".sql"}
SKIP = {"dist", "build", "coverage", "target", "venv", "__pycache__", "data-local", "backups", "logs"}


def source_files(path):
    """A restricted text snapshot, deliberately excluding installations, hidden files and user data."""
    base = Path(path)
    require(base.is_absolute(), "invalid source", 403)
    if os.name == "nt":
        import ctypes
        require(ctypes.windll.kernel32.GetDriveTypeW(base.anchor) == 3, "local fixed drive required", 403)
    for parent in [*reversed(base.parents), base]:
        require(not parent.is_symlink() and not getattr(parent, "is_junction", lambda: False)()
                and not getattr(parent.stat(), "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT,
                "linked source denied", 403)
    require(base.resolve(strict=True) == base and base.is_dir(), "invalid source", 403)

    size = count = 0

    def walk(folder):
        nonlocal size, count
        for entry in sorted(folder.iterdir()):
            name = entry.name.casefold()
            if (name.startswith(".") or name in governance.PROTECTED | SKIP
                    or re.search(r"credential|password|private[-_]?key|secret|cookie|(^|[-_.])token([-_.]|$)", name)):
                continue
            rel = entry.relative_to(base).as_posix()
            governance.safe_parts(rel)
            info = entry.lstat()
            require(not entry.is_symlink() and not getattr(info, "st_file_attributes", 0)
                    & stat.FILE_ATTRIBUTE_REPARSE_POINT, "source link denied", 403)
            if stat.S_ISDIR(info.st_mode):
                yield from walk(entry)
            elif entry.suffix.casefold() in SOURCE_TYPES:
                count += 1
                size += info.st_size
                require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and entry.resolve(strict=True) == entry
                        and count <= 2000 and size <= 50_000_000 and info.st_size <= 800000,
                        "source file unsupported", 403)
                data = entry.read_bytes()
                reject_secret(data.decode("utf-8-sig"))
                yield rel, data
    yield from walk(base)


def assignment(db, state, tid):
    copy = state["engineering"]["receipt"].get("baseline")
    if not copy:
        return None
    definitions = delivery.checked(db, state)["plan"]["tasks"]
    pairs = zip(state["activation"]["tasks"], definitions, strict=True)
    return next((copy for row, info in pairs if row["task_id"] == tid and info["key"] == copy["task"]), None)


def materialize(db, task, aid, lease):
    pid, tid = task["project_id"], task["task_id"]
    with db.transaction():
        locked(db)
        current = lambda: governance.active(db, aid, governance.Lease(**lease))["order"]
        order = current()
        state = get(db, "planning_cases", pid)
        copy = assignment(db, state, tid)
        work = state["engineering"]
        require(copy and task["dependencies"] and aid in work["started"] and not work.get("snapshot")
                and order["task_id"] == tid and order["project_id"] == pid, "no outstanding approved copy", 403)
        for upstream in task["dependencies"]:
            dep = get(db, "tasks", upstream)
            require(dep["status"] == "DONE" and dep["project_id"] == pid, "unaccepted dependency")
            last = get(db, "attempts", dep["attempt_ids"][-1])
            require(last["artifact_ids"], "missing manager handoff")
            for key in last["artifact_ids"]:
                governance.reviewed(db, key, pid)
        rules = order["charter"]["rules"]
        prefix = copy["destination"]
        parts = governance.allowed_path(rules, "write", prefix)
        root = Path(os.environ.get("CEO_AGENT_WORKSPACES", "data/workspaces")).resolve()
        dest = root / pid
        for part in [*parts, None]:
            require(not dest.is_symlink() and not getattr(dest, "is_junction", lambda: False)()
                    and dest.resolve() == dest, "invalid destination", 403)
            if part:
                dest = dest / part
        require(not dest.exists() and not root.is_relative_to(Path(copy["source"])), "fresh destination required")
        dest.parent.mkdir(parents=True, exist_ok=True)
        files = {}
        with tempfile.TemporaryDirectory(dir=dest.parent) as temporary:
            staging = Path(temporary) / "tree"
            for name, data in source_files(copy["source"]):
                path = prefix + "/" + name
                governance.allowed_path(rules, "write", path)
                output = staging / name
                output.parent.mkdir(parents=True, exist_ok=True)
                with output.open("xb") as handle:
                    handle.write(data)
                files[path] = hashlib.sha256(data).hexdigest()
            require(files and not dest.exists() and current() == order, "empty or stale copy")
            staging.rename(dest)
        work["snapshot"] = {"attempt_id": aid, "files": files, "digest": fingerprint(files)}
        persist(db, state, "WORKBENCH_UPDATED", operation="baseline", attempt_id=aid, count=len(files))
        return {"copied": len(files), "digest": fingerprint(files)}

class IncompleteBatch(Exception):
    def __init__(self, written, pending):
        self.written, self.pending = written, pending


def check_request(answer):
    """Scan each text payload at file depth, then the full remaining protocol envelope."""
    envelope = dict(answer)
    for group, fields in (("write", ("content",)), ("edit", ("old", "new"))):
        if group not in answer:
            continue
        items = answer[group]
        require(type(items) is list and len(items) <= 32, "invalid file batch")
        envelope[group] = []
        for item in items:
            require(type(item) is dict, "invalid file item")
            header = dict(item)
            for field in fields:
                content = header.pop(field, None)
                require(type(content) is str, "file content must be text")
                reject_secret(content)
            envelope[group].append(header)
    reject_secret(envelope)


def exchange(order, act, answer, *, state=None):
    """Only the running private order can issue bounded reads and text updates."""
    groups = [answer.get(k, []) for k in ("read", "write", "edit")]
    require(all(type(g) is list for g in groups) and 0 < sum(map(len, groups)) <= 32, "invalid file batch")
    reads, writes, edits = groups
    updates = {}
    for item in writes:
        require(item.keys() == {"path", "content"} and item["path"] not in updates, "invalid file update")
        updates[item["path"]] = item["content"]
    for item in edits:
        require(item.keys() == {"path", "old", "new"} and item["old"], "unique replacement required")
        path = item["path"]
        text = updates[path] if path in updates else act("read", path=path)["content"]
        require(text.count(item["old"]) == 1, "match missing or ambiguous")
        updates[path] = text.replace(item["old"], item["new"], 1)
    chunks = []
    for item in reads:
        require(item.keys() <= {"path", "offset", "length"}, "invalid excerpt")
        start, length = item.get("offset", 0), item.get("length", 1500)
        require(type(start) is int and start >= 0 and type(length) is int and 1 <= length <= 12000,
                "invalid excerpt size")
        path = item["path"]
        source = act("read", path=path)["content"]
        reject_secret(source)
        chunks.append({"path": path, "size": len(source), "text": source[start:start + length]})
    handoff = order.get("task_input", {}).get("planning") or {}
    if handoff.get("delegation"):
        require(set(updates) <= set(order["charter"]["rules"]["write"]), "only assigned filenames may change", 403)
    written, targets = {}, []
    for path, content in updates.items():
        require(isinstance(path, str) and len(path) <= 500 and type(content) is str and len(content) <= 200000,
                "invalid workspace update")
        reject_secret(content)
        name = PureWindowsPath(path)
        require(not any(name.is_relative_to(item) or item.is_relative_to(name) for item in targets),
                "ambiguous Windows path batch", 403)
        targets.append(name)
        dest = governance.workspace_destination(order, "write", path)
        if handoff.get("delegation"):
            governance.iteration_stamp(state, order, "write", path, dest)
    for path, content in updates.items():
        try:
            written[path] = act("write", path=path, content=content)["sha256"]
        except (OSError, ValueError, HTTPException) as error:
            raise IncompleteBatch(written, path) from error
    return {"written": written, "read": chunks}


def manifest(state, tid, aid):
    work = state["engineering"]
    baseline = {PureWindowsPath(k): v for k, v in work.get("snapshot", {}).get("files", {}).items()}
    inherited, current = {}, {}
    for entry in work.get("execution", []):
        if entry["task"] == tid and entry["status"] == "APPLIED":
            dest = current if entry["attempt"] == aid else inherited
            for path, digest in entry["result"].get("written", {}).items():
                dest[PureWindowsPath(path)] = (path, digest)
    previous = baseline | {k: digest for k, (_, digest) in inherited.items()}
    require(any(previous.get(k) != digest for k, (_, digest) in current.items()), "no new changes in this attempt")
    return dict((inherited | current).values())


def verified_text(order, name, expected):
    path = governance.workspace_destination(order, "write", name)
    require(path.is_file() and path.stat().st_size <= 800000, "delivery unavailable")
    data = path.read_bytes()
    require(hashlib.sha256(data).hexdigest() == expected, "delivery changed after worker write")
    text = data.decode()
    reject_secret(text)
    return text


def verify_files(db, state, tid, aid):
    """Compare the live delivery with the Worker's write receipts. No reviewer filesystem tools."""
    order = get(db, "host_work_orders", aid)["order"]
    files = manifest(state, tid, aid)
    require(files and order["task_id"] == tid and order["project_id"] == state["project_id"],
            "missing work order changes")
    excerpts = {}
    work = state["engineering"]
    start = 0
    link = work.get("execution_link", {})
    if (ticket := link.get("interrupted_review")) and ticket["attempt"] == aid:
        start = link["turns"]
    from .native_reconnect import roles
    reviewer = roles(state).get("reviewer")
    page, reader = 1, None
    for entry in work["execution"][start:]:
        # A compaction on the reader's thread can happen while answering a different question.
        if (reader and entry.get("actor") == reader and entry["status"] == "REJECTED"
                and (entry.get("compacted") is True or entry.get("failure") == "CONTEXT_COMPACTED")):
            page, reader = 1, None
        elif (reviewer and entry.get("actor") == reviewer and entry.get("task") == tid
              and entry["attempt"] == aid and entry["status"] == "APPLIED"):
            if entry.get("action") == "more":
                reader = reviewer
                page += 1
            elif entry.get("action") == "reread":
                page, reader = 1, None
    offset, remaining, more = (page - 1) * 8000, 8000, False
    for name, expected in files.items():
        text = verified_text(order, name, expected)
        if offset >= len(text):
            offset -= len(text)
            continue
        if remaining:
            excerpts[name] = text[offset:offset + remaining]
        more |= len(text) - offset > remaining
        remaining = max(0, remaining - (len(text) - offset))
        offset = 0
    return files, {"excerpts": excerpts, "page": page, "more": more}
